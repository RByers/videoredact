"""WS-DETECT: tracking, draft plan and follow-object (CONTRACTS.md §5.1-5.2, §8)."""
from __future__ import annotations

import time
from fractions import Fraction

from ..common import presets
from ..common.jsonio import atomic_write_json, read_json, read_jsonl_gz, read_model, sha256_file, sha256_json
from ..common.log import stage_logger
from ..common.paths import JobPaths
from ..common.plan import empty_plan, motion_context
from ..common.progress import CancelToken, ProgressFn, StageError, StageResult, check_cancel, null_progress
from ..contracts.models import (AudioPlan, Box, DetectMeta, IndexDoc, Key, PlanDoc, PlanObject, ReviewDoc, Settings,
                                TrackObject, TracksDoc, VideoRef)
from ..detect.boxes import iou_matrix, ios_matrix, scale_box
from .review import build_review, object_risk
from .tracker import DEFAULTS, Camera, absorb_heads, dedup_overlapping, drop_flickers, shots, track_class

LOW_SCORE = {"face": 0.5, "head": 0.45, "plate": 0.4, "text": 0.5}


def _apply_threshold(cls: str, det_meta, settings: Settings) -> float:
    if cls == "face":
        return settings.threshold
    return det_meta.apply_threshold


def _buffer(cls: str, settings: Settings) -> dict | None:
    """The render buffer a class's boxes get (presets.GEOMETRY x margin_scale): keyframe compaction tolerance."""
    g = presets.GEOMETRY.get(cls)
    return None if g is None else {**g, "scale": settings.margin_scale}


def load_detections(job: JobPaths, meta: DetectMeta) -> dict[str, dict[int, list]]:
    """{cls: {n: [(box, score), ...]}} over every detector in meta (frames it ran on, incl. empty lists)."""
    out: dict[str, dict[int, list]] = {}
    for d in meta.detectors:
        p = job.detections(d.id)
        if not p.exists():
            continue
        for c in d.classes:
            out.setdefault(c, {})
        for row in read_jsonl_gz(p):
            n = int(row["n"])
            for c in d.classes:
                out[c].setdefault(n, [])
            for x0, y0, x1, y1, s, c in row["d"]:
                out.setdefault(c, {}).setdefault(n, []).append(((x0, y0, x1, y1), float(s)))
    return out


def _candidates(face_frames: dict[int, list], lo: float, hi: float, objects: list[dict], n_frames: int,
                fps: float, cap: int = 100) -> list[dict]:
    """Sub-threshold face detections not covered by any object, clustered over time -> candidate review items."""
    from ..common.plan import box_at
    active: dict[int, list[int]] = {}
    for i, o in enumerate(objects):
        if o["cls"] not in ("face", "head"):
            continue
        for n in range(o["keys"][0][0], o["keys"][-1][0] + 1):
            active.setdefault(n, []).append(i)
    clusters: list[dict] = []
    open_: list[dict] = []
    gap = max(2, int(round(0.2 * fps)))
    for n in sorted(face_frames):
        cand = [(b, s) for b, s in face_frames[n] if lo <= s < hi]
        if not cand:
            continue
        cover = [box_at(objects[i], n) for i in active.get(n, [])]
        cover = [c[:4] for c in cover if c is not None]
        if cover:
            m = ios_matrix([b for b, _ in cand], cover)
            cand = [c for c, row in zip(cand, m) if row.max() < 0.5]
        open_ = [c for c in open_ if n - c["n1"] <= gap]
        if not cand:
            continue
        m = iou_matrix([scale_box(b, 1.5) for b, _ in cand], [scale_box(c["last"], 1.5) for c in open_]) \
            if open_ else None
        taken = set()
        for ci, (b, s) in enumerate(cand):
            best, bi = 0.0, None
            if m is not None:
                row = m[ci].copy()
                for t in taken:
                    row[t] = 0.0
                j = int(row.argmax())
                best, bi = float(row[j]), j
            if bi is not None and best > 0.2:
                taken.add(bi)
                bi = open_[bi]
                bi["n1"], bi["last"], bi["k"] = n, b, bi["k"] + 1
                if s > bi["score"]:
                    bi["score"], bi["box"] = s, b
            else:
                c = {"n0": n, "n1": n, "last": b, "box": b, "score": s, "k": 1}
                open_.append(c)
                clusters.append(c)
    good = [c for c in clusters if c["k"] >= 3 or c["score"] >= 0.2]
    good.sort(key=lambda c: -(c["score"] * min(c["k"], 30)))
    return [{"n0": c["n0"], "n1": c["n1"], "box": [round(float(v), 1) for v in c["box"]],
             "score": round(float(c["score"]), 3), "dets": c["k"]} for c in good[:cap]]


def _flag_heads(objects: list[dict], face_frames: dict[int, list], thr: float) -> None:
    for o in objects:
        if o["cls"] != "head":
            continue
        hits = tot = 0
        for k in o.get("raw") or o["keys"]:
            if k[5] != "det":
                continue
            n, box = k[0], k[1:5]
            tot += 1
            faces = [b for b, s in face_frames.get(n, []) if s >= thr]
            if faces and ios_matrix([box], faces).max() >= 0.3:
                hits += 1
        if tot >= 3 and hits < 0.2 * tot:
            o["flags"].append("no_face_head")


def _head_continuity(objects: list[dict], pad: int) -> None:
    """A face that is lost mid-frame while a head object keeps covering that person for >= pad frames beyond
    the loss is not a leak risk (the head box is redacted): flag it `head_covered_end` / `head_covered_start` so the
    review queue skips the track_lost item."""
    from ..common.plan import box_at
    heads = [o for o in objects if o["cls"] == "head"]
    if not heads:
        return
    for o in objects:
        if o["cls"] != "face":
            continue
        for flag, n, other in (("lost_end", o["last"], o["last"] + pad), ("lost_start", o["first"],
                                                                           o["first"] - pad)):
            if flag not in o["flags"]:
                continue
            fb = next(k for k in (o["keys"] if flag == "lost_start" else reversed(o["keys"])) if k[5] == "det")
            for h in heads:
                if not (h["keys"][0][0] <= min(n, other) and h["keys"][-1][0] >= max(n, other)):
                    continue
                hb, hb2 = box_at(h, n), box_at(h, other)
                if hb and hb2 and ios_matrix([fb[1:5]], [hb[:4]])[0, 0] >= 0.5:
                    o["flags"].append("head_covered_" + flag.split("_")[1])
                    break


def track(job: JobPaths, settings: Settings, progress: ProgressFn = null_progress,
          cancel: CancelToken | None = None) -> StageResult:
    """detect/*.jsonl.gz + motion.json -> tracks.json (TracksDoc). Leak-prevention chain (ARCHITECTURE §7):
    every detection >= apply threshold belongs to an object; gap fill, fragment linking, explicit pad keys;
    never link/interpolate across motion.cuts. If motion was skipped (no motion.json) there is no cut information:
    record params {"cuts": "unknown"} and add one P1 review item "no_cut_info"."""
    log = stage_logger(job, "track")
    t0 = time.time()
    index = read_model(job.index, IndexDoc)
    if not job.detect_meta.exists():
        raise StageError("track: detect/meta.json missing (run detect first)", 2)
    meta = read_model(job.detect_meta, DetectMeta)
    fps = float(Fraction(*index.fps)) or 30.0
    motion = read_json(job.motion) if job.motion.exists() else None
    cuts = motion["cuts"] if motion else None
    cam = Camera(motion_context(motion) if motion else None)
    progress(0, 4, "loading detections")
    dets = load_detections(job, meta)
    check_cancel(cancel)
    by_id = {c: d for d in meta.detectors for c in d.classes}
    objs: list[dict] = []
    stats: dict = {}
    next_id = [1]
    for i, cls in enumerate(sorted(dets)):
        thr = _apply_threshold(cls, by_id[cls], settings)
        o, st = track_class(dets[cls], index.n_frames, fps, cls, thr, cuts, cam, index.width, index.height,
                            next_id=next_id, buffer=_buffer(cls, settings))
        dropped = len(drop_flickers(o))
        objs += o
        stats[cls] = {**st, "flickers_dropped": dropped, "objects": len(o), "apply_threshold": thr}
        progress(1 + i / max(1, len(dets)), 4, f"tracked {cls}")
        check_cancel(cancel)
    max_apart = max(1, int(round(DEFAULTS["max_apart_s"] * fps)))
    if "head" in stats:
        stats["head"]["absorbed_into_faces"] = absorb_heads(objs, max_apart=max_apart)
    overlap_merges = dedup_overlapping(objs, DEFAULTS["overlap_ios"], settings.merge_overlap or 2.0,
                                       max_apart=max_apart)
    face_thr = settings.threshold
    _flag_heads(objs, dets.get("face", {}), face_thr)
    pad = int(round(DEFAULTS["pad_s"] * fps))
    for o in objs:
        s0, s1 = o["shot"]
        if o["max_score"] < LOW_SCORE.get(o["cls"], 0.5):
            o["flags"].append("low_score")
        if "edge_end" not in o["flags"] and o["last"] < s1 - pad:
            o["flags"].append("lost_end")
        if "edge_start" not in o["flags"] and o["first"] > s0 + pad:
            o["flags"].append("lost_start")
    _head_continuity(objs, pad)
    objs.sort(key=lambda o: (o["first"], o["cls"], o["keys"][0][1]))
    out_objs = []
    for k, o in enumerate(objs, 1):
        o["id"] = f"t{k}"
        o["risk"] = object_risk(o, fps)
        out_objs.append(TrackObject(id=o["id"], cls=o["cls"], origin="detector", keys=o["keys"],
                                    max_score=o["max_score"], n_det=o["n_det"], flags=o["flags"], risk=o["risk"]))
    progress(3, 4, "candidates")
    store = min((d.store_threshold for d in meta.detectors if "face" in d.classes), default=0.1)
    # every face detection not covered by an object: sub-threshold ones and dropped flickers
    cands = _candidates(dets.get("face", {}), store, 1.01, objs, index.n_frames, fps) if "face" in dets else []
    params = {**DEFAULTS, "cuts": "motion" if motion is not None else "unknown",
              "shots": len(shots(index.n_frames, cuts)), "face_threshold": face_thr, "candidates": cands,
              "merge_overlap": settings.merge_overlap,
              "stats": stats, "overlap_merges": overlap_merges}
    doc = TracksDoc(n_frames=index.n_frames, params=params, objects=out_objs)
    atomic_write_json(job.tracks, doc, indent=None)
    el = time.time() - t0
    log.info("track: %d objects (%s, %d overlapping merged), %d candidates, cuts=%s, %.1f s", len(out_objs),
             {c: s["objects"] for c, s in stats.items()}, overlap_merges, len(cands), params["cuts"], el)
    progress(4, 4, "track done")
    return StageResult(outputs=["tracks.json"], stats={"objects": len(out_objs), "candidates": len(cands),
                                                       "overlap_merges": overlap_merges, "elapsed_s": round(el, 2),
                                                       **{f"objects_{c}": s["objects"] for c, s in stats.items()}})


def draft_plan(job: JobPaths, settings: Settings, progress: ProgressFn = null_progress,
               cancel: CancelToken | None = None, force: bool = False) -> StageResult:
    """tracks.json -> plan.json (PlanDoc rev 0, every object enabled, render params from
    common.presets.default_render_params(settings, w, h), audio.mode from settings) + review.json (risk items).
    Refuses (StageError) to overwrite a plan with rev > 0 unless force=True (then archives it as plan.rev<N>.json).
    If detect/track were skipped (settings.detect.enabled false; no tracks.json) it writes
    common.plan.empty_plan(...) and an empty review.json: the manual-only flow. Detector tracks get follow "none"."""
    log = stage_logger(job, "plan")
    index = read_model(job.index, IndexDoc)
    if job.plan.exists():
        old = read_json(job.plan)
        rev = int(old.get("rev", 0))
        if rev > 0:
            if not force:
                raise StageError(f"plan.json has operator edits (rev {rev}); re-run with force to replace it", 2)
            atomic_write_json(job.root / f"plan.rev{rev}.json", old)
            log.info("archived plan rev %d as plan.rev%d.json", rev, rev)
    fps = float(Fraction(*index.fps)) or 30.0
    if not settings.detect.enabled or not job.tracks.exists():
        if settings.detect.enabled:
            raise StageError("plan: tracks.json missing (run track first)", 2)
        plan = empty_plan(index.width, index.height, index.n_frames, index.fps, settings)
        plan["source"] = {"settings": sha256_json(settings)}
        atomic_write_json(job.plan, PlanDoc.model_validate(plan))
        atomic_write_json(job.review, ReviewDoc(items=[]))
        log.info("plan: detection skipped -> empty plan (manual-only flow)")
        progress(1, 1, "empty plan")
        return StageResult(outputs=["plan.json", "review.json"], stats={"objects": 0, "review_items": 0})
    tracks = read_model(job.tracks, TracksDoc)
    check_cancel(cancel)
    objs = [PlanObject(id=o.id, cls=o.cls, origin="detector", enabled=True, keys=o.keys, follow="none",
                       flags=o.flags, track=o.id) for o in tracks.objects]
    plan = PlanDoc(rev=0, video=VideoRef(width=index.width, height=index.height, n_frames=index.n_frames,
                                         fps=index.fps),
                   render=presets.default_render_params(settings, index.width, index.height),
                   audio=AudioPlan(mode=settings.audio),
                   objects=objs, source={"tracks": sha256_file(job.tracks), "settings": sha256_json(settings)})
    items = build_review([o.model_dump(mode="json") for o in tracks.objects], index.n_frames, fps, tracks.params)
    atomic_write_json(job.plan, plan, indent=None)
    atomic_write_json(job.review, ReviewDoc(items=items))
    by = {}
    for it in items:
        by[it.prio] = by.get(it.prio, 0) + 1
    log.info("plan: %d objects, %d review items %s", len(objs), len(items), by)
    progress(1, 1, "plan done")
    return StageResult(outputs=["plan.json", "review.json"],
                       stats={"objects": len(objs), "review_items": len(items), **{f"review_{k}": v for k, v in by.items()}})


def follow_object(job: JobPaths, n: int, box: Box, direction: str = "both", max_s: float = 10.0,
                  progress: ProgressFn = null_progress, cancel: CancelToken | None = None
                  ) -> tuple[list[Key], list[int], dict[str, str]]:
    """Follow-object: OpenCV CSRT (or LK on the box) from frame n forward and/or backward on display-space source
    frames (common.video.FrameReader) until lost (confidence drop, box jump > 50 % of its size), a cut, max_s,
    or the clip end. Detector boxes overlapping the track (IoU >= 0.3) may snap it. Returns (keys, lost, stopped):
    keys [m, x0, y0, x1, y1, "prop", 0.0] compacted at 1 px error (key at n: "manual"), lost = frames where it
    stopped because tracking failed, stopped = {"forward": "lost|cut|limit|end", ...}. Target < 5 s for 10 s."""
    from .follow import follow
    return follow(job, n, box, direction, max_s, progress, cancel)
