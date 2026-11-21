"""WS-RENDER: independent verification (CONTRACTS.md section 5.8). MUST NOT import videoredact.render (import test).
Source frames via the ffmpeg CLI (autorotate, passthrough), source timestamps via ffprobe, output via PyAV; the
reference painting uses the shared common.paint / common.plan functions (by contract).

Checks (ids as in VerifyReport): frames, pts, coverage (solid fill / box actually painted), pixelate (cells flat and
equal to the source block means), fidelity (luma PSNR outside the boxes), container, metadata (exiftool), bytescan,
audio, redetect (YuNet on the output, an independent model; residuals = detections < 90 % covered).
"""
from __future__ import annotations

import math
import subprocess
import time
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

__all__ = ["verify", "residual_item_id", "residual_clusters"]

CHECK_IDS = ("frames", "pts", "coverage", "pixelate", "fidelity", "container", "metadata", "bytescan", "audio",
             "redetect")
TOL = 10                  # 8-bit levels, x4 for 10-bit
CHROMA_TOL_X = 3
CELL_BIAS = 4             # allowed mean error of a pixelate cell (8-bit levels)
FRAC_BAD = 0.005          # allowed share of interior pixels beyond TOL
RING = 4                  # px excluded around every box edge (codec bleed, PRV)
CELL_RING = 3             # px excluded around interior cell boundaries
PSNR_MIN = 28.0
PSNR_GUARD = 24
PTS_TOL = Fraction(1, 2000)
MAX_FRAMES_LISTED = 100
MAX_RESIDUALS = 5000


def residual_item_id(n: int, box) -> str:
    """Review-item id the server/UI should use for a residual (the export gate looks it up in review_state)."""
    return f"res-{n}-{int(round(box[0]))}-{int(round(box[1]))}"


def residual_clusters(residuals, max_gap: int = 3) -> list[dict]:
    """Group per-frame residual detections into tracks (overlapping boxes on frames <= max_gap apart) so the review
    UI shows one P0 item per visible face instead of one per frame. Each cluster: {id, n0, n1, box (union), score
    (max), members: [residual_item_id of every detection]}. `id` = residual_item_id of the first detection; the
    export gate treats a cluster as resolved when its id or any member id is resolved in review_state."""
    out: list[dict] = []
    open_: list[dict] = []
    for r in sorted(residuals, key=lambda r: (r.n, r.box[0])):
        hit = None
        for c in open_:
            if r.n - c["n1"] <= max_gap and _overlap(c["last"], r.box):
                hit = c
                break
        mid = residual_item_id(r.n, r.box)
        if hit is None:
            hit = {"id": mid, "n0": r.n, "n1": r.n, "box": list(r.box), "score": r.score, "members": [], "last": r.box}
            out.append(hit)
            open_.append(hit)
        hit["n1"], hit["last"] = r.n, r.box
        hit["box"] = [min(hit["box"][0], r.box[0]), min(hit["box"][1], r.box[1]),
                      max(hit["box"][2], r.box[2]), max(hit["box"][3], r.box[3])]
        hit["score"] = max(hit["score"], r.score)
        hit["members"].append(mid)
        open_ = [c for c in open_ if r.n - c["n1"] <= max_gap]
    for c in out:
        c.pop("last")
    return out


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
        if bad > FRAC_BAD * sel.sum() or hard or cdev_max > CHROMA_TOL_X * tol:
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
    detections / HDR metadata / colour-tag drift, else pass."""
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
    src_ts = _src_timestamps(src, sv)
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
                rects = [(b[0], b[1], b[2], b[3]) for b in boxes]
                old = old_frames.get(str(n))
                if use_cache and old is not None and not _shrank(old["b"], rects):
                    dets = old["d"]
                    inherited += 1
                else:
                    bgr = ofr.to_ndarray(format="bgr24") if ofmt == "yuv420p" else \
                        ofr.reformat(format="bgr24").to_ndarray()
                    dets = [[round(float(v), 2) for v in d] for d in yn.detect(bgr, n)]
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
        raise
    finally:
        oc.close()
    n_src_extra = sum(1 for _ in srcit)
    n_out = n + 1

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

    # ---- container / metadata / bytescan / audio
    cf, cwarn, oprobe = hygiene.container_check(out_path, src_probe, plan.audio.mode, (W, H), src)
    for m in cf:
        acc.fail("container", m)
    for m in cwarn:
        acc.fail("container", m, status="warn")
    sv_t, ov_t = float(sv.get("start_time") or 0), float((hygiene._video_stream(oprobe) or {}).get("start_time") or 0)
    if abs(sv_t - ov_t) > 0.05:
        acc.fail("container", f"video start moved {sv_t:.3f} -> {ov_t:.3f} s", status="warn")
    ef, n_ex = hygiene.exiftool_check(out_path)
    for m in ef:
        acc.fail("metadata", m)
    names = [Path(src).stem]
    try:
        from ..common.jobs import load_job
        jd = load_job(job)
        names += [jd.source.name, Path(jd.source.name).stem, jd.label] + ([jd.source.volume.split("/")[-1]]
                                                                         if jd.source.volume else [])
    except Exception:  # noqa: BLE001
        pass
    for m in hygiene.bytescan(out_path, hygiene.source_needles(src_probe, sorted(set(names)))):
        acc.fail("bytescan", m)
    af, awarn, ainfo = hygiene.audio_check(src, out_path, src_probe, oprobe, plan.audio.mode,
                                           [(a, b) for a, b in plan.audio.mute])
    for m in af:
        acc.fail("audio", m)
    for m in awarn:
        acc.fail("audio", m, status="warn")

    # ---- re-detection verdict + cache
    residuals.sort(key=lambda r: (-r.score, r.n))
    if len(residuals) > MAX_RESIDUALS:
        acc.fail("redetect", f"{len(residuals)} residual detections (list truncated to {MAX_RESIDUALS})",
                 status="warn")
        residuals = residuals[:MAX_RESIDUALS]
    if residuals:
        fr = sorted({r.n for r in residuals})
        acc.fail("redetect", f"{len(residuals)} detection(s) on {len(fr)} frame(s) not covered >= "
                             f"{int(redetect.COVER_OK * 100)}% by redaction", status="warn")
        acc.frames["redetect"].update(fr[:MAX_FRAMES_LISTED])
    if yn is not None:
        atomic_write_json(job.verify_dir / "redetect_cache.json", cache_out, indent=None)
    residuals.sort(key=lambda r: (r.n, r.box[0]))

    checks = [acc.check(c, _OK[c]) for c in CHECK_IDS]
    status = "fail" if any(c.status == "fail" for c in checks) else (
        "warn" if any(c.status == "warn" for c in checks) else "pass")
    report = VerifyReport(status=status, created=now_iso(), render_sha256=out_sha, plan_rev=plan.rev, plan_sha256=psha,
                          checks=checks, residuals=residuals,
                          validator={**val_info, "frames_redetected": redetected, "frames_inherited": inherited,
                                     "psnr_outside_min": round(psnr_min, 1) if psnr_min < 1e8 else None,
                                     "exiftool_lines": n_ex, **{f"audio_{k}": v for k, v in ainfo.items()}},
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
