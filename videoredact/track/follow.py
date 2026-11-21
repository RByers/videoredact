"""Follow-object (C§8, ARCHITECTURE §9): on-demand box tracker from an operator box at frame n.

Tracker = pyramidal LK on corners inside the box with a forward-backward check (median shift + median pairwise
scale), on display-space grey frames downscaled to <= 960 px. It is ~10x faster than CSRT (P13: CSRT ~25 ms per
960 px frame vs LK ~2 ms), which keeps 10 s of 1080p30 under the 5 s target incl. decoding. Stops when:
  lost   too few consistent points, low FB-consistency, or a jump > 50 % of the box size
  cut    the next frame starts a new shot (motion.json cuts)
  limit  max_s reached
  end    clip start/end
Detector boxes (detect/*.jsonl.gz, score >= 0.3) overlapping the tracked box (IoU >= 0.3, similar size) snap
the box centre to the detection (limits drift). Keys are compacted to <= 1 px interpolation error."""
from __future__ import annotations

import time
from typing import Optional

import cv2
import numpy as np

from ..common.jsonio import read_json, read_jsonl_gz, read_model
from ..common.paths import JobPaths
from ..common.plan import shot_bounds
from ..common.progress import CancelToken, ProgressFn, check_cancel, null_progress
from ..common.video import FrameReader
from ..contracts.models import DetectMeta, IndexDoc
from ..detect.boxes import iou_matrix
from ..motion import small_display_bgr
from .tracker import compact

MAX_SIDE = 960


def lk_step(prev: np.ndarray, curr: np.ndarray, box: np.ndarray) -> tuple[Optional[np.ndarray], float]:
    """Track box (x0, y0, x1, y1, analysis px) from prev to curr. Returns (new box | None if lost, confidence)."""
    h, w = prev.shape[:2]
    x0, y0, x1, y1 = box
    bw, bh = x1 - x0, y1 - y0
    mask = np.zeros_like(prev)
    mx, my = 0.1 * bw, 0.1 * bh
    xa, ya = int(max(0, x0 + mx)), int(max(0, y0 + my))
    xb, yb = int(min(w, x1 - mx)), int(min(h, y1 - my))
    if xb - xa < 3 or yb - ya < 3:
        return None, 0.0
    mask[ya:yb, xa:xb] = 255
    p0 = cv2.goodFeaturesToTrack(prev, maxCorners=80, qualityLevel=0.005, minDistance=max(2, int(min(bw, bh) / 12)),
                                 mask=mask, blockSize=5)
    if p0 is None or len(p0) < 5:
        return None, 0.0
    win = int(np.clip(min(bw, bh) / 3, 9, 31)) | 1
    lk = dict(winSize=(win, win), maxLevel=3, criteria=(cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 30, 0.01))
    p1, st, _ = cv2.calcOpticalFlowPyrLK(prev, curr, p0, None, **lk)
    p0r, st2, _ = cv2.calcOpticalFlowPyrLK(curr, prev, p1, None, **lk)
    fb = np.linalg.norm((p0 - p0r).reshape(-1, 2), axis=1)
    good = (st.reshape(-1) == 1) & (st2.reshape(-1) == 1) & (fb < 1.5)
    conf = float(good.sum()) / len(p0)
    if good.sum() < 4 or conf < 0.25:
        return None, conf
    a, b = p0.reshape(-1, 2)[good], p1.reshape(-1, 2)[good]
    d = np.median(b - a, axis=0)
    s = 1.0
    if len(a) >= 6:
        i, j = np.triu_indices(len(a), 1)
        da = np.linalg.norm(a[i] - a[j], axis=1)
        db = np.linalg.norm(b[i] - b[j], axis=1)
        ok = da > 3
        if ok.sum() >= 5:
            s = float(np.clip(np.median(db[ok] / da[ok]), 0.85, 1.18))
    if np.hypot(*d) > 0.5 * max(bw, bh):
        return None, conf
    cx, cy = (x0 + x1) / 2 + d[0], (y0 + y1) / 2 + d[1]
    nb = np.array([cx - bw * s / 2, cy - bh * s / 2, cx + bw * s / 2, cy + bh * s / 2])
    if nb[2] <= 0 or nb[3] <= 0 or nb[0] >= w or nb[1] >= h:
        return None, conf
    return nb, conf


def csrt_step(prev: np.ndarray, curr: np.ndarray, box: np.ndarray) -> Optional[np.ndarray]:
    """Fallback for low-texture / dark boxes where LK has too few corners: one CSRT init + update."""
    try:
        tr = cv2.TrackerCSRT_create() if hasattr(cv2, "TrackerCSRT_create") else cv2.legacy.TrackerCSRT_create()
    except (AttributeError, cv2.error):
        return None
    h, w = prev.shape[:2]
    x0, y0 = max(0, int(box[0])), max(0, int(box[1]))
    bw, bh = int(min(w, box[2]) - x0), int(min(h, box[3]) - y0)
    if bw < 4 or bh < 4:
        return None
    try:
        tr.init(cv2.cvtColor(prev, cv2.COLOR_GRAY2BGR), (x0, y0, bw, bh))
        ok, r = tr.update(cv2.cvtColor(curr, cv2.COLOR_GRAY2BGR))
    except cv2.error:
        return None
    if not ok:
        return None
    cx, cy = r[0] + r[2] / 2, r[1] + r[3] / 2
    ocx, ocy = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
    if np.hypot(cx - ocx, cy - ocy) > 0.5 * max(box[2] - box[0], box[3] - box[1]):
        return None
    hw, hh = (box[2] - box[0]) / 2, (box[3] - box[1]) / 2       # keep the operator's box size
    return np.array([cx - hw, cy - hh, cx + hw, cy + hh])


def _detections(job: JobPaths, frames: range) -> dict[int, list]:
    out: dict[int, list] = {}
    if not job.detect_meta.exists():
        return out
    meta = read_model(job.detect_meta, DetectMeta)
    for d in meta.detectors:
        p = job.detections(d.id)
        if not p.exists():
            continue
        for row in read_jsonl_gz(p):
            if row["n"] in frames:
                out.setdefault(row["n"], []).extend(x[:4] for x in row["d"] if x[4] >= 0.3)
    return out


def _snap(box: np.ndarray, dets: list) -> np.ndarray:
    if not dets:
        return box
    m = iou_matrix([box], dets)[0]
    k = int(np.argmax(m))
    if m[k] < 0.3:
        return box
    d = np.asarray(dets[k], float)
    sb, sd = max(box[2] - box[0], box[3] - box[1]), max(d[2] - d[0], d[3] - d[1])
    if not 0.5 < sd / max(sb, 1e-6) < 2.0:
        return box
    dx, dy = (d[0] + d[2] - box[0] - box[2]) / 2, (d[1] + d[3] - box[1] - box[3]) / 2
    return box + np.array([dx, dy, dx, dy]) * 0.7


def follow(job: JobPaths, n: int, box, direction: str = "both", max_s: float = 10.0,
           progress: ProgressFn = null_progress, cancel: CancelToken | None = None):
    index = read_model(job.index, IndexDoc)
    if not 0 <= n < index.n_frames:
        raise ValueError(f"frame {n} outside 0..{index.n_frames - 1}")
    if not (box[2] > box[0] and box[3] > box[1]):
        raise ValueError("empty box")
    fps = index.fps[0] / index.fps[1] if index.fps[1] else 30.0
    cuts = read_json(job.motion)["cuts"] if job.motion.exists() else []
    s0, s1 = shot_bounds(n, index.n_frames, cuts)
    lim = max(1, int(round(max_s * fps)))
    sc = min(1.0, MAX_SIDE / max(index.width, index.height))
    lo, hi = (max(s0, n - lim) if direction in ("both", "backward") else n,
              min(s1, n + lim) if direction in ("both", "forward") else n)
    dets = _detections(job, range(lo, hi + 1))
    box0 = np.asarray(box, float) * sc
    results: dict[int, np.ndarray] = {n: box0}
    lost: list[int] = []
    stopped: dict[str, str] = {}
    t_last = time.monotonic()
    total = hi - lo + 1
    done = [0]

    def tick():
        done[0] += 1
        nonlocal t_last
        if time.monotonic() - t_last > 0.3:
            progress(done[0], total, "following")
            t_last = time.monotonic()
        check_cancel(cancel)

    def run(frames_iter, end_reason_frame, key: str, step_sign: int):
        cur = box0
        prev = None
        m_last = n
        for m, g in frames_iter:
            tick()
            if prev is None:
                prev = g
                continue
            nb, _ = lk_step(prev, g, cur)
            if nb is None:
                nb = csrt_step(prev, g, cur)
            if nb is None:
                lost.append(m)
                stopped[key] = "lost"
                return
            nb = _snap(nb, [np.asarray(d, float) * sc for d in dets.get(m, [])])
            results[m] = nb
            cur, prev, m_last = nb, g, m
        if m_last == end_reason_frame:
            edge = (index.n_frames - 1) if step_sign > 0 else 0
            shot_edge = s1 if step_sign > 0 else s0
            if m_last == edge:
                stopped[key] = "end"
            elif m_last == shot_edge:
                stopped[key] = "cut"
            else:
                stopped[key] = "limit"
        else:
            stopped.setdefault(key, "lost")

    with FrameReader(job.source(), index) as rd:
        def gray(m):
            return cv2.cvtColor(small_display_bgr(rd.get(m), index, sc), cv2.COLOR_BGR2GRAY)
        if direction in ("both", "backward"):
            if lo < n:
                seq = [(m, gray(m)) for m in range(lo, n + 1)]      # decode forward, track backward
                run(reversed(seq), lo, "backward", -1)
                del seq
            else:
                stopped["backward"] = "end" if n == 0 else ("cut" if n == s0 else "limit")
        if direction in ("both", "forward"):
            if hi > n:
                run(((m, gray(m)) for m in range(n, hi + 1)), hi, "forward", +1)
            else:
                stopped["forward"] = "end" if n == index.n_frames - 1 else ("cut" if n == s1 else "limit")
    keys = []
    for m in sorted(results):
        b = results[m] / sc
        b = [float(np.clip(b[0], 0, index.width)), float(np.clip(b[1], 0, index.height)),
             float(np.clip(b[2], 0, index.width)), float(np.clip(b[3], 0, index.height))]
        keys.append([m, *[round(v, 2) for v in b], "det", 0.0])
    # compaction at 1 px: split at n so the operator key is always kept
    before = [k for k in keys if k[0] <= n]
    after = [k for k in keys if k[0] >= n]
    comp = compact(before, 0.0) + compact(after, 0.0)[1:]
    out = []
    for k in comp:
        if k[0] == n:
            out.append([n, *[float(v) for v in box], "manual", 0.0])
        else:
            out.append([k[0], k[1], k[2], k[3], k[4], "prop", 0.0])
    progress(total, total, "follow done")
    return out, sorted(lost), stopped
