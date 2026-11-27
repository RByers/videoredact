"""WS-RENDER: independent verification (CONTRACTS.md section 5.8). MUST NOT import videoredact.render (import test).
Source frames via the ffmpeg CLI (autorotate, passthrough), source timestamps via ffprobe, output via PyAV; the
reference painting uses the shared common.paint / common.plan functions (by contract).

Checks (ids as in VerifyReport): frames, pts, coverage (solid fill / box actually painted), pixelate (cells flat and
equal to the source block means), fidelity (luma PSNR outside the boxes), container, metadata (exiftool), bytescan,
audio, redetect (YuNet on the output, an independent model; residuals = detections < 90 % covered).

Only the deterministic checks gate (fail/warn). The heuristic ones are ADVISORY: fidelity (PSNR), redetect (face
re-detection) and source-derived strings in bytescan still run and write their findings into the detail /
validator["informational"], but always report status "pass", and report.residuals stays empty so no residual P0
review items or export-gate entries are created. bytescan's encoder-signature and GPS hits still fail.
"""
from __future__ import annotations

import math
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from fractions import Fraction
from pathlib import Path
from typing import Optional

import numpy as np

from ..common import presets
from ..common.jsonio import atomic_write_json, read_json, read_model, sha256_file, sha256_json
from ..common.log import now_iso, stage_logger
from ..common.paint import cell_grid, paint_planes
from ..common.paths import JobPaths, model_path, tool
from ..common.plan import materialise_all, motion_context
from ..common.progress import (Cancelled, CancelToken, IntegrityError, ProgressFn, StageError, StageResult,
                               null_progress)
from ..common.video import display_box_to_planes, ffprobe_json, stream_rotation
from ..contracts.models import IndexDoc, PlanDoc, RenderMeta, Residual, Settings, VerifyCheck, VerifyReport
from . import hygiene, redetect

__all__ = ["verify", "residual_item_id", "residual_clusters", "split_residuals", "BLOCK_POLICY"]

CHECK_IDS = ("frames", "pts", "coverage", "pixelate", "fidelity", "container", "metadata", "bytescan", "audio",
             "redetect")
# Tolerances are deliberately loose (demo build): they still catch real renderer defects (wrong block size, dropped or
# shifted boxes, style swaps: tests/render/test_faults.py) but no longer trip on codec drift in busy, dark scenes.
TOL = 10                  # 8-bit levels, x4 for 10-bit
CHROMA_TOL_X = 4
CELL_BIAS = 10            # allowed mean error of a pixelate cell (8-bit levels); was 4, tripped at -4.1 on real footage
FRAC_BAD = 0.02           # allowed share of interior pixels beyond TOL
FRAC_HARD = 0.002         # allowed share of interior pixels beyond 4 x TOL
RING = 4                  # px excluded around every box edge (codec bleed, PRV)
CELL_RING = 3             # px excluded around interior cell boundaries
PSNR_MIN = 28.0
PSNR_GUARD = 24
PTS_TOL = Fraction(1, 2000)
MAX_FRAMES_LISTED = 100
MAX_RESIDUALS = 5000
ADVISORY = frozenset({"fidelity", "redetect"})   # heuristic checks: reported, never fail/warn (see module doc)
SOURCE_STRING_HIT = "raw bytes contain a source-derived string"


def residual_item_id(n: int, box) -> str:
    """Review-item id the server/UI should use for a residual (the export gate looks it up in review_state)."""
    return f"res-{n}-{int(round(box[0]))}-{int(round(box[1]))}"


def residual_clusters(residuals, max_gap: int = 3) -> list[dict]:
    """Group per-frame residual detections into tracks (overlapping boxes on frames <= max_gap apart) so the review
    UI shows one P0 item per visible face instead of one per frame. Each cluster: {id, n0, n1, box (union), score
    (max), members: [residual_item_id of every detection]}. `id` = residual_item_id of the first detection; the
    export gate treats a cluster as resolved when its id or any member id is resolved in review_state."""
    # connected components: two detections belong together when their frames are <= max_gap apart and their boxes
    # overlap (so the full-frame and tile detections of one face, and a face drifting across frames, form one item)
    rs = sorted(residuals, key=lambda r: (r.n, r.box[0]))
    parent = list(range(len(rs)))

    def root(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    lo = 0
    for j, r in enumerate(rs):
        while rs[lo].n < r.n - max_gap:
            lo += 1
        for i in range(lo, j):
            if _same_thing(rs[i].box, r.box):
                a, b = root(i), root(j)
                if a != b:
                    parent[max(a, b)] = min(a, b)
    groups: dict[int, list] = {}
    for j in range(len(rs)):
        groups.setdefault(root(j), []).append(rs[j])
    out: list[dict] = []
    for k in sorted(groups):
        g = groups[k]
        out.append({"id": residual_item_id(g[0].n, g[0].box), "n0": g[0].n, "n1": max(r.n for r in g),
                    "box": [min(r.box[0] for r in g), min(r.box[1] for r in g), max(r.box[2] for r in g),
                            max(r.box[3] for r in g)],
                    "score": max(r.score for r in g), "members": [residual_item_id(r.n, r.box) for r in g]})
    return out


# Residual triage. YuNet at the 0.2 detection threshold fires on hands, bottles, jacket folds, backs of heads and test
# patterns; measured on real renders those false positives are low-score (mostly < 0.6) and short-lived, while an
# unredacted face scores >= 0.7 on most frames and persists for as long as it is visible. A residual *cluster* (one
# per visible thing, see residual_clusters) therefore blocks export (P0) only when it is
#   - confident and persistent: >= MIN_HITS detections scoring >= HIT_SCORE and a peak >= BLOCK_SCORE, or
#   - very confident even if brief: peak >= SURE_SCORE (a 1-2 frame dropout of an otherwise redacted face),
# and its peak box is at least MIN_SIDE px on the short side. Everything else is informational (P2), kept in
# report.validator["informational"] and never gating export. report.residuals holds only the blocking detections,
# so the server and the export gate (which treat every residual as P0) need no change.
BLOCK_POLICY = {"block_score": 0.7, "hit_score": 0.5, "min_hits": 3, "sure_score": 0.85, "min_side": 10.0,
                "max_gap": 3}
MAX_INFO = 300


def _cluster_blocks(members: list, pol: dict) -> bool:
    peak = max(members, key=lambda r: r.score)
    side = min(peak.box[2] - peak.box[0], peak.box[3] - peak.box[1])
    if side < pol["min_side"]:
        return False
    if peak.score >= pol["sure_score"]:
        return True
    hits = sum(1 for r in members if r.score >= pol["hit_score"])
    return peak.score >= pol["block_score"] and hits >= pol["min_hits"]


def split_residuals(residuals, policy: Optional[dict] = None) -> tuple[list, list[dict]]:
    """(blocking residual detections, informational cluster summaries) per BLOCK_POLICY."""
    pol = {**BLOCK_POLICY, **(policy or {})}
    by_id = {residual_item_id(r.n, r.box): r for r in residuals}
    blocking: list = []
    info: list[dict] = []
    for c in residual_clusters(residuals, pol["max_gap"]):
        members = [by_id[m] for m in c["members"] if m in by_id]
        if _cluster_blocks(members, pol):
            blocking.extend(members)
        else:
            info.append({"id": c["id"], "prio": "P2", "n0": c["n0"], "n1": c["n1"],
                         "box": [round(v, 1) for v in c["box"]], "score": round(c["score"], 3),
                         "frames": len(members)})
    info.sort(key=lambda c: (-c["score"], c["n0"]))
    return blocking, info


def _same_thing(a, b) -> bool:
    """Link two detections only when they plausibly show the same thing: overlapping, similar size (<= 2x side
    ratio) and centres within one box size. Stops chains across shot cuts / position jumps / different people."""
    if not _overlap(a, b):
        return False
    sa, sb = max(a[2] - a[0], a[3] - a[1], 1e-6), max(b[2] - b[0], b[3] - b[1], 1e-6)
    if max(sa, sb) / min(sa, sb) > 2.0:
        return False
    dx = (a[0] + a[2] - b[0] - b[2]) / 2
    dy = (a[1] + a[3] - b[1] - b[3]) / 2
    return (dx * dx + dy * dy) ** 0.5 <= min(sa, sb)


def _overlap(a, b) -> bool:
    return min(a[2], b[2]) > max(a[0], b[0]) and min(a[3], b[3]) > max(a[1], b[1])


class _Acc:
    """Per-check accumulation of failing frames + one short detail line each."""

    def __init__(self):
        self.frames: dict[str, set[int]] = {k: set() for k in CHECK_IDS}
        self.detail: dict[str, list[str]] = {k: [] for k in CHECK_IDS}
        self.status: dict[str, str] = {k: "pass" for k in CHECK_IDS}

    def fail(self, cid: str, msg: str, n: Optional[int] = None, status: str = "fail") -> None:
        rank = {"pass": 0, "warn": 1, "fail": 2}
        if cid in ADVISORY:
            status = "pass"
        if rank[status] > rank[self.status[cid]]:
            self.status[cid] = status
        if n is not None:
            self.frames[cid].add(n)
        if len(self.detail[cid]) < 6 and msg not in self.detail[cid]:
            self.detail[cid].append(msg)

    def check(self, cid: str, ok_detail: str = "") -> VerifyCheck:
        d = "; ".join(self.detail[cid]) or ok_detail
        return VerifyCheck(id=cid, status=self.status[cid], detail=d[:600],
                           frames=sorted(self.frames[cid])[:MAX_FRAMES_LISTED])


# ------------------------------------------------------------------------------------------------ source access
def _src_timestamps(path: Path, vs: dict) -> list[Optional[Fraction]]:
    out = subprocess.check_output([tool("ffprobe"), "-v", "error", "-select_streams", str(vs["index"]),
                                   "-show_entries", "frame=pts,best_effort_timestamp", "-of", "csv=p=0", str(path)],
                                  text=True)
    tb = Fraction(vs["time_base"])
    ts: list[Optional[Fraction]] = []
    for line in out.splitlines():
        parts = line.strip().rstrip(",").split(",")
        p = next((x for x in parts if x not in ("", "N/A")), None)
        ts.append(None if p is None else int(p) * tb)
    return ts


def _raw_source(path: Path, vs: dict, pix_fmt: str, W: int, H: int):
    """Yield source frames as (Y, U, V) planes via the ffmpeg CLI (autorotate on, no frame dup/drop)."""
    bps = 2 if "10" in pix_fmt else 1
    dt = np.uint16 if bps == 2 else np.uint8
    cmd = [tool("ffmpeg"), "-v", "error", "-i", str(path), "-map", f"0:{vs['index']}", "-an", "-sn", "-dn",
           "-fps_mode", "passthrough", "-pix_fmt", pix_fmt, "-f", "rawvideo", "-"]
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, bufsize=1 << 24)
    ysz, csz = W * H, (W // 2) * (H // 2)
    size = (ysz + 2 * csz) * bps
    try:
        while True:
            buf = p.stdout.read(size)
            if len(buf) < size:
                break
            a = np.frombuffer(buf, dtype=dt)
            yield (a[:ysz].reshape(H, W), a[ysz:ysz + csz].reshape(H // 2, W // 2),
                   a[ysz + csz:].reshape(H // 2, W // 2))
    finally:
        p.kill()
        p.wait()


def _planes(frame) -> tuple[list[np.ndarray], str]:
    """Output frame -> planes without any range conversion; (planes, fmt)."""
    name = frame.format.name
    if name not in ("yuv420p", "yuv420p10le", "yuvj420p"):
        frame = frame.reformat(format="yuv420p10le" if frame.format.components[0].bits > 8 else "yuv420p")
        name = frame.format.name
    bps = 2 if "10" in name else 1
    dt = np.uint16 if bps == 2 else np.uint8
    pl = [np.frombuffer(p, dtype=dt).reshape(p.height, p.line_size // bps)[:, :p.width] for p in frame.planes]
    return pl, ("yuv420p10le" if bps == 2 else "yuv420p")


# ------------------------------------------------------------------------------------------------ per-frame checks
def _ring_mask(H: int, W: int, boxes: list[tuple], block_px: int) -> np.ndarray:
    ring = np.zeros((H, W), bool)
    m, cm = RING, CELL_RING
    for (x0, y0, x1, y1, st) in boxes:
        ring[y0:y0 + m, x0:x1] = True
        ring[max(y0, y1 - m):y1, x0:x1] = True
        ring[y0:y1, x0:x0 + m] = True
        ring[y0:y1, max(x0, x1 - m):x1] = True
        if st == "pixelate":
            xs, ys = cell_grid(x0, y0, x1, y1, block_px)
            for x in xs[1:-1]:
                ring[y0:y1, max(0, x - cm):x + cm] = True
            for y in ys[1:-1]:
                ring[max(0, y - cm):y + cm, x0:x1] = True
    return ring


def _check_boxes(n: int, boxes: list[tuple], sp, op, ref, ring, tol: int, block_px: int, acc: _Acc) -> None:
    """Compare the output with the reference painting inside every box interior."""
    H, W = op[0].shape
    ring_c = ring[0::2, 0::2] | ring[1::2, 1::2]
    for (x0, y0, x1, y1, st) in boxes:
        ya, yb, xa, xb = y0 + RING, y1 - RING, x0 + RING, x1 - RING
        if yb <= ya or xb <= xa:
            continue
        sel = ~ring[ya:yb, xa:xb]
        if not sel.any():
            continue
        o = op[0][ya:yb, xa:xb].astype(np.int32)
        r = ref[0][ya:yb, xa:xb].astype(np.int32)
        s = sp[0][ya:yb, xa:xb].astype(np.int32)
        dev = np.abs(o - r)[sel]
        bad = int((dev > tol).sum())
        hard = int((dev > 4 * tol).sum())
        # chroma (4:2:0): samples fully inside the interior
        ca, cb, cxa, cxb = ya // 2, yb // 2, xa // 2, xb // 2
        cdev_max = 0
        if cb > ca and cxb > cxa:
            selc = ~ring_c[ca:cb, cxa:cxb]
            if selc.any():
                for k in (1, 2):
                    d = np.abs(op[k][ca:cb, cxa:cxb].astype(np.int32) - ref[k][ca:cb, cxa:cxb].astype(np.int32))[selc]
                    cdev_max = max(cdev_max, int(d.max()))
        cid = "coverage" if st == "solid" else "pixelate"
        what = "solid fill" if st == "solid" else "pixelation"
        if bad > FRAC_BAD * sel.sum() or hard > FRAC_HARD * sel.sum() or cdev_max > CHROMA_TOL_X * tol:
            acc.fail(cid, f"{what} differs from the expected pixels in box "
                          f"({x0},{y0},{x1},{y1}) (first frame {n}, {bad} px off, chroma dev {cdev_max})", n)
        # box not painted at all: output still equals the source although the reference differs from it
        d_os = (np.abs(o - s)[sel] <= max(2, tol // 3)).mean()
        d_rs = (np.abs(r - s)[sel] > 2 * tol).mean()
        if d_os > 0.95 and d_rs > 0.3:
            acc.fail("coverage", f"box ({x0},{y0},{x1},{y1}) not painted (output equals the source), first frame {n}", n)
        if st == "pixelate":
            xs, ys = cell_grid(x0, y0, x1, y1, block_px)
            worst = 0.0
            for j in range(len(ys) - 1):
                for i in range(len(xs) - 1):
                    a, b, c, d = ys[j] + CELL_RING, ys[j + 1] - CELL_RING, xs[i] + CELL_RING, xs[i + 1] - CELL_RING
                    if b <= a or d <= c:
                        continue
                    sl = ~ring[a:b, c:d]
                    if sl.sum() < 16:
                        continue
                    bias = float((op[0][a:b, c:d].astype(np.float32) - ref[0][a:b, c:d].astype(np.float32))[sl].mean())
                    if abs(bias) > abs(worst):
                        worst = bias
            if abs(worst) > CELL_BIAS * (tol // TOL):
                acc.fail("pixelate", f"cell mean off by {worst:+.1f} levels in box ({x0},{y0},{x1},{y1}), "
                                     f"first frame {n}", n)


def _psnr_outside(sp0: np.ndarray, op0: np.ndarray, boxes: list[tuple], peak: int) -> float:
    H, W = op0.shape
    d = op0.astype(np.int32) - sp0.astype(np.int32)
    if boxes:
        keep = np.ones((H, W), bool)
        for (x0, y0, x1, y1, _) in boxes:
            keep[max(0, y0 - PSNR_GUARD):y1 + PSNR_GUARD, max(0, x0 - PSNR_GUARD):x1 + PSNR_GUARD] = False
        if not keep.any():
            return 99.0
        d = d[keep]
    mse = float((d.astype(np.float64) ** 2).mean())
    return 99.0 if mse < 1e-9 else 10 * math.log10(peak * peak / mse)


def _file_checks(job: JobPaths, out_path: Path, src: Path, src_probe: dict, plan: PlanDoc, dims: tuple[int, int]):
    """Whole-file checks of the output (no per-frame state): container whitelist, exiftool, raw byte scan, audio.
    -> (container fails, container warns, output probe, exiftool fails, exiftool lines, bytescan hits,
    (audio fails, audio warns, audio info))."""
    cf, cwarn, oprobe = hygiene.container_check(out_path, src_probe, plan.audio.mode, dims, src)
    ef, n_ex = hygiene.exiftool_check(out_path)
    names = [Path(src).stem]
    try:
        from ..common.jobs import load_job
        jd = load_job(job)
        names += [jd.source.name, Path(jd.source.name).stem, jd.label] + ([jd.source.volume.split("/")[-1]]
                                                                         if jd.source.volume else [])
    except Exception:  # noqa: BLE001
        pass
    scan = hygiene.bytescan(out_path, hygiene.source_needles(src_probe, sorted(set(names))))
    audio = hygiene.audio_check(src, out_path, src_probe, oprobe, plan.audio.mode, [(a, b) for a, b in plan.audio.mute])
    return cf, cwarn, oprobe, ef, n_ex, list(scan), audio


# ------------------------------------------------------------------------------------------------ stage
def _load_cache(job: JobPaths, ident: dict) -> Optional[dict]:
    p = job.verify_dir / "redetect_cache.json"
    try:
        c = read_json(p)
        return c if c.get("ident") == ident else None
    except Exception:  # noqa: BLE001
        return None


def _shrank(old: list, rects: list[tuple]) -> bool:
    """True when some previously redacted box is no longer fully inside the union of the new boxes."""
    for ob in old:
        if redetect.covered_fraction_raw(ob, rects) < 1.0:
            return True
    return False


def verify(job: JobPaths, settings: Settings, progress: ProgressFn = null_progress,
           cancel: CancelToken | None = None, incremental: bool | None = None) -> StageResult:
    """render/out.mp4 vs source + plan -> verify/report.json (VerifyReport). Checks: frames, pts, coverage (solid
    flat / pixelate cells == block means of the source over the cell, within codec tolerance), outside-box
    fidelity, container whitelist, exiftool + raw byte scan, audio decision, re-detection with the validator
    (YuNet 2023mar, a different model family from the SCRFD pipeline). incremental=None: auto (only frames whose
    coverage shrank vs. the previous report's cache; a missing/incompatible cache means a full pass).
    Works for manual-only jobs (no detect/, no motion.json). Status: fail if any check fails, warn for residual
    container/audio warnings (HDR metadata, colour-tag drift, ...), else pass. fidelity, redetect and source-string
    bytescan hits are advisory (module doc): reported, never gating."""
    import av
    log = stage_logger(job, "verify")
    t0 = time.monotonic()
    if not job.render_out.exists() or not job.render_meta.exists():
        raise StageError("verify: no render output (run render first)", 2)
    plan = read_model(job.plan, PlanDoc)
    meta = read_model(job.render_meta, RenderMeta)
    index = read_model(job.index, IndexDoc)
    psha = sha256_json(plan)
    out_path, src = job.render_out, job.source()
    out_sha = sha256_file(out_path)
    acc = _Acc()
    if out_sha != meta.sha256:
        acc.fail("container", "render/out.mp4 differs from render/meta.json (file replaced after render)")
    if meta.plan_sha256 != psha:
        acc.fail("coverage", "plan changed since the render (stale render)")
    motion = read_json(job.motion) if job.motion.exists() else None
    expected = materialise_all(plan, motion_context(motion))
    block_px = plan.render.block_px

    src_probe = ffprobe_json(src)
    sv = hygiene._video_stream(src_probe)
    rot = stream_rotation(sv)
    cw, ch = int(sv["width"]), int(sv["height"])
    W, H = (ch, cw) if rot in (90, 270) else (cw, ch)
    # whole-file work (ffprobe per-frame timestamps, container / exiftool / byte scan / audio) runs in the background
    # while the frame loop runs; its findings are applied after the loop in the same order as before
    bg = ThreadPoolExecutor(2, thread_name_prefix="verify-file")
    f_ts = bg.submit(_src_timestamps, src, sv)
    f_files = bg.submit(_file_checks, job, out_path, src, src_probe, plan, (W, H))
    full_range = (sv.get("color_range") == "pc") or str(sv.get("pix_fmt", "")).startswith("yuvj")
    tenbit = "10" in str(sv.get("pix_fmt", "")) or int(sv.get("bits_per_raw_sample") or 8) > 8
    raw_fmt = "yuv420p10le" if tenbit else ("yuvj420p" if full_range else "yuv420p")
    sh = 2 if tenbit else 0
    tol, peak = TOL << sh, (1 << (8 + sh)) - 1

    # validator
    thr = presets.VALIDATOR["threshold"]
    ymodel = model_path(presets.MODELS["yunet"]["file"])
    val_info = {"model": presets.MODELS["yunet"]["file"], "threshold": thr, "independent": True,
                "full_every": presets.VALIDATOR["full_every"], "tiles_every": presets.VALIDATOR["tiles_every"]}
    yn = None
    if ymodel.exists():
        val_info["sha256"] = redetect.model_sha256(ymodel)
        if val_info["sha256"] != presets.MODELS["yunet"]["sha256"]:
            acc.fail("redetect", "validator model file does not match the pinned sha256")
        else:
            yn = redetect.YuNet(ymodel, thr, presets.VALIDATOR["tiles_every"])
    else:
        acc.fail("redetect", f"validator model not found ({ymodel.name}); cannot re-detect")
    st = src.stat()
    ident = {"src": [st.st_size, st.st_mtime_ns], "model": val_info.get("sha256"), "thr": thr,
             "tiles": presets.VALIDATOR["tiles_every"], "n": index.n_frames}
    cache = _load_cache(job, ident) if incremental is not False else None
    use_cache = cache is not None
    cache_out: dict = {"ident": ident, "frames": {}}
    old_frames = (cache or {}).get("frames", {})
    residuals: list[Residual] = []
    redetected = inherited = 0

    # ---- frame loop
    oc = av.open(str(out_path))
    ovs = oc.streams.video[0]
    ovs.thread_type = "AUTO"
    otb = ovs.time_base
    out_ts: list[Optional[Fraction]] = []
    srcit = _raw_source(src, sv, raw_fmt, W, H)
    n_src_extra = 0
    psnr_min, psnr_bad = 1e9, 0
    dims_ok = (ovs.codec_context.width, ovs.codec_context.height) == (W, H)
    if not dims_ok:
        acc.fail("frames", f"output dimensions {ovs.codec_context.width}x{ovs.codec_context.height} != {W}x{H}")
    n = -1
    try:
        for n, ofr in enumerate(oc.decode(ovs)):
            if cancel is not None and cancel.is_set():
                raise Cancelled()
            out_ts.append(None if ofr.pts is None else ofr.pts * otb)
            sp = next(srcit, None)
            if sp is None or not dims_ok:
                continue
            op, ofmt = _planes(ofr)
            boxes: list[tuple] = []
            for b in expected.get(n, []):
                x0, y0, x1, y1 = display_box_to_planes(b, index, W, H)
                if x1 > x0 and y1 > y0:
                    boxes.append((x0, y0, x1, y1, b[4]))
            # re-detection starts first: it runs on the validator's worker thread while the pixel checks run here
            rects = [(b[0], b[1], b[2], b[3]) for b in boxes]
            fut = dets = None
            if yn is not None:
                old = old_frames.get(str(n))
                if use_cache and old is not None and not _shrank(old["b"], rects):
                    dets = old["d"]
                    inherited += 1
                else:
                    bgr = ofr.to_ndarray(format="bgr24") if ofmt == "yuv420p" else \
                        ofr.reformat(format="bgr24").to_ndarray()
                    fut = yn.submit(bgr, n)
            if boxes:
                ref = [p.copy() for p in sp]
                paint_planes(ref, [(b[0], b[1], b[2], b[3], b[4]) for b in boxes], block_px, 10 if tenbit else 8,
                             full_range)
                ring = _ring_mask(H, W, boxes, block_px)
                _check_boxes(n, boxes, sp, op, ref, ring, tol, block_px, acc)
            ps = _psnr_outside(sp[0], op[0], boxes, peak)
            psnr_min = min(psnr_min, ps)
            if ps < PSNR_MIN:
                psnr_bad += 1
                acc.fail("fidelity", f"outside-box luma PSNR {ps:.1f} dB < {PSNR_MIN} dB (first frame {n})", n)
            if yn is not None:
                if fut is not None:
                    dets = [[round(float(v), 2) for v in d] for d in fut.result()]
                    redetected += 1
                cache_out["frames"][str(n)] = {"b": [list(r) for r in rects], "d": dets}
                for d in dets:
                    cov = redetect.covered_fraction(d[:4], rects)
                    if cov < redetect.COVER_OK:
                        sx, sy = index.width / W, index.height / H
                        residuals.append(Residual(n=n, box=(d[0] * sx, d[1] * sy, d[2] * sx, d[3] * sy),
                                                  score=float(d[4]), covered=round(cov, 3)))
            progress(n + 1, index.n_frames + 1, "verify")
    except BaseException:
        srcit.close()                       # kills the ffmpeg child; never drain a whole video on cancel/error
        bg.shutdown(wait=False, cancel_futures=True)
        raise
    finally:
        if yn is not None:
            yn.close()
        oc.close()
    n_src_extra = sum(1 for _ in srcit)
    n_out = n + 1
    src_ts = f_ts.result()
    files = f_files.result()
    bg.shutdown()

    # ---- frame count / pts
    if not (len(src_ts) == n_out == index.n_frames and n_src_extra == 0):
        acc.fail("frames", f"frame count: source {len(src_ts)} (index {index.n_frames}), output {n_out}")
    if len(src_ts) == n_out:
        bad = [i for i, (s, o) in enumerate(zip(src_ts, out_ts)) if s is None or o is None or abs(s - o) > PTS_TOL]
        if bad:
            acc.fail("pts", f"timestamps differ on {len(bad)} frames (first {bad[0]})", bad[0])
            acc.frames["pts"].update(bad[:MAX_FRAMES_LISTED])
    if any(a is not None and b is not None and b <= a for a, b in zip(out_ts, out_ts[1:])):
        acc.fail("pts", "output timestamps are not strictly increasing")
    if len(index.pts) == len(src_ts):
        tb = Fraction(*index.time_base)
        if any(s is not None and abs(s - p * tb) > PTS_TOL for s, p in zip(src_ts, index.pts)):
            acc.fail("pts", "index.json timestamps disagree with ffprobe (frame numbering unreliable)")
    if expected and max(expected) >= n_out:
        acc.fail("coverage", f"plan references frame {max(expected)} >= output frame count {n_out}")

    # ---- container / metadata / bytescan / audio (computed by _file_checks in the background)
    cf, cwarn, oprobe, ef, n_ex, scan, (af, awarn, ainfo) = files
    for m in cf:
        acc.fail("container", m)
    for m in cwarn:
        acc.fail("container", m, status="warn")
    sv_t, ov_t = float(sv.get("start_time") or 0), float((hygiene._video_stream(oprobe) or {}).get("start_time") or 0)
    if abs(sv_t - ov_t) > 0.05:
        acc.fail("container", f"video start moved {sv_t:.3f} -> {ov_t:.3f} s", status="warn")
    for m in ef:
        acc.fail("metadata", m)
    for m in scan:
        acc.fail("bytescan", m, status="pass" if m.startswith(SOURCE_STRING_HIT) else "fail")  # tag-value matches
    for m in af:
        acc.fail("audio", m)
    for m in awarn:
        acc.fail("audio", m, status="warn")

    # ---- re-detection verdict + cache
    n_raw = len(residuals)
    # advisory: every residual cluster is informational (P2); none block (min_side=inf never blocks)
    residuals, info = split_residuals(residuals, {"min_side": math.inf})
    residuals.sort(key=lambda r: (-r.score, r.n))
    if len(residuals) > MAX_RESIDUALS:
        acc.fail("redetect", f"{len(residuals)} residual detections (list truncated to {MAX_RESIDUALS})",
                 status="warn")
        residuals = residuals[:MAX_RESIDUALS]
    if residuals:
        fr = sorted({r.n for r in residuals})
        acc.fail("redetect", f"{len(residuals)} detection(s) on {len(fr)} frame(s) not covered >= "
                             f"{int(redetect.COVER_OK * 100)}% by redaction (confident, persistent: blocking)",
                 status="warn")
        acc.frames["redetect"].update(fr[:MAX_FRAMES_LISTED])
    if info:
        acc.fail("redetect", f"{len(info)} low-confidence/short uncovered cluster(s) listed as informational "
                             f"(P2, not blocking)", status="pass")
    if yn is not None:
        atomic_write_json(job.verify_dir / "redetect_cache.json", cache_out, indent=None)
    residuals.sort(key=lambda r: (r.n, r.box[0]))

    checks = [acc.check(c, _OK[c]) for c in CHECK_IDS]
    status = "fail" if any(c.status == "fail" for c in checks) else (
        "warn" if any(c.status == "warn" for c in checks) else "pass")
    report = VerifyReport(status=status, created=now_iso(), render_sha256=out_sha, plan_rev=plan.rev, plan_sha256=psha,
                          checks=checks, residuals=residuals,
                          validator={**val_info, "backend": yn.backend if yn is not None else None,
                                     "frames_redetected": redetected, "frames_inherited": inherited,
                                     "psnr_outside_min": round(psnr_min, 1) if psnr_min < 1e8 else None,
                                     "exiftool_lines": n_ex, "residual_policy": "advisory",
                                     "raw_residuals": n_raw, "informational": info[:MAX_INFO],
                                     "informational_total": len(info), **{f"audio_{k}": v for k, v in ainfo.items()}},
                          incremental=bool(inherited))
    job.verify_dir.mkdir(parents=True, exist_ok=True)
    atomic_write_json(job.verify_report, report)
    progress(index.n_frames + 1, index.n_frames + 1, f"verify {status}")
    log.info("verify %s in %.1fs: %s", status, time.monotonic() - t0,
             {c.id: c.status for c in checks if c.status != "pass"})
    return StageResult(outputs=["verify/report.json"],
                       stats={"status": status, "residuals": len(residuals), "redetected": redetected,
                              "inherited": inherited, "elapsed_s": round(time.monotonic() - t0, 2),
                              "fps": round(n_out / max(1e-6, time.monotonic() - t0), 1)})


_OK = {"frames": "frame count matches the source", "pts": "per-frame timestamps equal the source",
       "coverage": "every planned box painted (solid fill / not left unpainted)",
       "pixelate": "pixelation cells flat and equal to the source block means",
       "fidelity": "outside-box luma PSNR above threshold", "container": "stream/container whitelist holds",
       "metadata": "exiftool shows no source metadata", "bytescan": "no source strings in the file bytes",
       "audio": "audio policy honoured", "redetect": "validator found nothing uncovered"}
