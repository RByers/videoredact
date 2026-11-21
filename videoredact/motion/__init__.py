"""WS-DETECT: global camera motion (CONTRACTS.md §5.5). Follow-scene regions are NOT baked here: their boxes are
composed from motion.json at materialisation time by common.plan (MotionCtx), identically in render, verify,
server preview and the JS mirror."""
from __future__ import annotations

import time

import numpy as np

from ..common.jsonio import atomic_write_json, read_model
from ..common.log import stage_logger
from ..common.paths import JobPaths
from ..common.progress import CancelToken, IntegrityError, ProgressFn, StageResult, check_cancel, null_progress
from ..common.video import iter_frames
from ..contracts.models import IndexDoc, MotionDoc, Settings
from .estimate import IDENT, CutDetector, estimate_pair, hist_dist, hs_hist, residual, to_full_res

ANALYSIS_LONG_SIDE = 480


def analysis_scale(width: int, height: int, long_side: int = ANALYSIS_LONG_SIDE) -> float:
    return min(1.0, long_side / max(width, height))


def small_display_bgr(frame, index: IndexDoc, s: float) -> np.ndarray:
    """Decoded frame -> display-space BGR at scale s (SAR + rotation applied) in one swscale call."""
    r = index.rotation
    w, h = max(16, int(round(index.width * s))), max(16, int(round(index.height * s)))
    pw, ph = (w, h) if r in (0, 180) else (h, w)
    arr = frame.reformat(width=pw, height=ph, format="bgr24").to_ndarray()
    k = (r // 90) % 4
    return np.ascontiguousarray(np.rot90(arr, k)) if k else arr


def analyse_frames(frames, s: float, progress=None, cancel=None, total: int = 0) -> MotionDoc:
    """frames: iterable of display-space small BGR frames (analysis scale s). Returns a MotionDoc in full-res px."""
    import cv2
    T, conf, mag, cuts = [IDENT], [0.0], [0.0], []
    cutdet = CutDetector()
    prev_g = prev_h = None
    n = -1
    t_last = time.monotonic()
    for n, small in enumerate(frames):
        g = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
        hh = hs_hist(small)
        if prev_g is not None:
            pr = estimate_pair(prev_g, g)
            d = hist_dist(prev_h, hh)
            r = residual(prev_g, g, pr.T) if pr.conf < 0.3 else 0.0
            if cutdet.update(n, d, pr.conf, r):
                cuts.append(n)
                T.append(IDENT), conf.append(0.0), mag.append(0.0)
            else:
                T.append(tuple(round(v, 6) for v in to_full_res(pr.T, s)))
                conf.append(round(pr.conf, 3))
                mag.append(round(pr.mag / s, 2))
        prev_g, prev_h = g, hh
        if cancel is not None and n % 15 == 0:
            check_cancel(cancel)
        if progress is not None and time.monotonic() - t_last > 0.5:
            progress(n + 1, total or n + 1, f"motion {n + 1}")
            t_last = time.monotonic()
    nf = n + 1
    if nf == 0:
        T, conf, mag = [], [], []
    return MotionDoc(n_frames=nf, analysis_scale=round(s, 6), T=T, conf=conf, mag=mag, cuts=cuts)


def compute_motion(job: JobPaths, settings: Settings, progress: ProgressFn = null_progress,
                   cancel: CancelToken | None = None) -> StageResult:
    """Writes motion.json (MotionDoc): per-frame affine n-1 -> n estimated on downscaled luma (e.g. 1/4 scale,
    goodFeaturesToTrack + pyramidal LK + estimateAffinePartial2D RANSAC; ECC fallback), confidence, median
    displacement `mag`, and shot `cuts` (histogram distance). Results in display-space SOURCE px."""
    log = stage_logger(job, "motion")
    index = read_model(job.index, IndexDoc)
    s = analysis_scale(index.width, index.height)
    t0 = time.time()
    log.info("motion: %d frames %dx%d analysis scale %.3f", index.n_frames, index.width, index.height, s)
    frames = (small_display_bgr(fr, index, s) for _, fr in iter_frames(job.source()))
    doc = analyse_frames(frames, s, progress, cancel, index.n_frames)
    if doc.n_frames != index.n_frames:
        raise IntegrityError(f"motion decoded {doc.n_frames} frames, index has {index.n_frames}")
    atomic_write_json(job.motion, doc, indent=None)
    el = time.time() - t0
    low = sum(1 for c in doc.conf[1:] if c < 0.3)
    log.info("motion done: %.1f s (%.1f ms/frame), %d cuts, %d low-confidence frames", el,
             1000 * el / max(1, doc.n_frames), len(doc.cuts), low)
    progress(index.n_frames, index.n_frames, "motion done")
    return StageResult(outputs=["motion.json"], stats={"elapsed_s": round(el, 2), "cuts": len(doc.cuts),
                                                       "low_conf_frames": low,
                                                       "ms_per_frame": round(1000 * el / max(1, doc.n_frames), 2)})
