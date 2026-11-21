"""Frame-to-frame global motion + shot-cut detection on small frames (pure functions, testable on synthetic data).

Per pair (prev, curr) of analysis-scale frames:
  * Shi-Tomasi corners on prev -> pyramidal LK to curr -> LK back to prev (forward-backward check, 1 px)
  * estimateAffinePartial2D (similarity: rotation + uniform scale + translation) with RANSAC; full affine
    only if it explains clearly more points (zoom with perspective); conf = inlier ratio x point-count factor
  * ECC (euclidean) fallback on low-texture frames (few corners), conf capped at 0.5
  * mag = median displacement of all forward-backward-consistent points (camera + objects)
Cuts: HSV hue/saturation histogram Bhattacharyya distance against the previous frame, relative to the recent
distances (flashes and fast pans raise the baseline), confirmed by a motion-model failure for borderline values.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field

import cv2
import numpy as np

IDENT = (1.0, 0.0, 0.0, 0.0, 1.0, 0.0)


@dataclass
class PairResult:
    T: tuple                    # affine prev->curr in ANALYSIS px
    conf: float
    mag: float                  # analysis px
    n_pts: int
    method: str


def _to_tuple(M: np.ndarray) -> tuple:
    return (float(M[0, 0]), float(M[0, 1]), float(M[0, 2]), float(M[1, 0]), float(M[1, 1]), float(M[1, 2]))


def estimate_pair(prev: np.ndarray, curr: np.ndarray, max_corners: int = 400) -> PairResult:
    """prev/curr: uint8 grayscale analysis frames."""
    h, w = prev.shape[:2]
    p0 = cv2.goodFeaturesToTrack(prev, maxCorners=max_corners, qualityLevel=0.005,
                                 minDistance=max(4, min(w, h) // 60), blockSize=7)
    if p0 is not None and len(p0) >= 8:
        lk = dict(winSize=(21, 21), maxLevel=3, criteria=(cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 30, 0.01))
        p1, st, _ = cv2.calcOpticalFlowPyrLK(prev, curr, p0, None, **lk)
        p0r, st2, _ = cv2.calcOpticalFlowPyrLK(curr, prev, p1, None, **lk)
        fb = np.linalg.norm((p0 - p0r).reshape(-1, 2), axis=1)
        good = (st.reshape(-1) == 1) & (st2.reshape(-1) == 1) & (fb < 1.0)
        a, b = p0.reshape(-1, 2)[good], p1.reshape(-1, 2)[good]
        n = len(a)
        if n >= 8:
            mag = float(np.median(np.linalg.norm(b - a, axis=1)))
            thr = max(0.75, 0.004 * max(w, h))
            M, inl = cv2.estimateAffinePartial2D(a, b, method=cv2.RANSAC, ransacReprojThreshold=thr,
                                                 maxIters=2000, confidence=0.995)
            if M is not None:
                ratio = float(inl.sum()) / n
                M2, inl2 = cv2.estimateAffine2D(a, b, method=cv2.RANSAC, ransacReprojThreshold=thr,
                                                maxIters=2000, confidence=0.995)
                if M2 is not None and inl2.sum() > 1.15 * inl.sum() + 4:
                    M, ratio = M2, float(inl2.sum()) / n
                count_factor = min(1.0, n / 40.0)
                return PairResult(_to_tuple(M), ratio * count_factor, mag, n, "lk")
    # low texture: ECC on the whole frame
    try:
        warp = np.eye(2, 3, dtype=np.float32)
        cc, warp = cv2.findTransformECC(prev.astype(np.float32), curr.astype(np.float32), warp,
                                        cv2.MOTION_EUCLIDEAN,
                                        (cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 50, 1e-4), None, 5)
        # ECC estimates curr->prev alignment of template (prev) onto input (curr): x_curr = warp(x_prev)
        M = warp.astype(np.float64)
        mag = float(np.hypot(M[0, 2], M[1, 2]))
        return PairResult(_to_tuple(M), float(max(0.0, min(0.5, cc * 0.5))), mag, 0, "ecc")
    except cv2.error:
        return PairResult(IDENT, 0.0, 0.0, 0, "none")


def hs_hist(bgr_small: np.ndarray) -> np.ndarray:
    hsv = cv2.cvtColor(bgr_small, cv2.COLOR_BGR2HSV)
    hist = cv2.calcHist([hsv], [0, 1], None, [16, 16], [0, 180, 0, 256])
    g = cv2.calcHist([hsv], [2], None, [16], [0, 256])
    v = np.concatenate([hist.reshape(-1) / max(hist.sum(), 1), g.reshape(-1) / max(g.sum(), 1)]).astype(np.float32)
    return v


def hist_dist(a: np.ndarray, b: np.ndarray) -> float:
    return float(cv2.compareHist(a, b, cv2.HISTCMP_BHATTACHARYYA))


def residual(prev: np.ndarray, curr: np.ndarray, T: tuple) -> float:
    """Mean absolute grey difference between prev warped by T and curr (border excluded): small when the motion
    model explains the change, large at a cut even if both shots have similar colour histograms."""
    h, w = prev.shape[:2]
    M = np.array([[T[0], T[1], T[2]], [T[3], T[4], T[5]]], np.float32)
    wp = cv2.warpAffine(prev, M, (w, h), flags=cv2.INTER_LINEAR, borderValue=0)
    valid = cv2.warpAffine(np.full_like(prev, 255), M, (w, h), flags=cv2.INTER_NEAREST, borderValue=0) > 0
    mh, mw = h // 10, w // 10
    valid[:mh], valid[-mh:], valid[:, :mw], valid[:, -mw:] = False, False, False, False
    if valid.sum() < 0.2 * h * w:
        return 255.0
    return float(np.abs(wp.astype(np.int16) - curr.astype(np.int16))[valid].mean())


@dataclass
class CutDetector:
    """Stateful: feed (hist distance, motion conf, motion residual) per frame; returns True when the frame starts
    a new shot. Two cues, each relative to the recent baseline (flashes, fast pans and noisy footage raise it):
    colour-histogram change, and an unexplained appearance change (motion model failed + large residual)."""
    hard: float = 0.55             # histogram distance that is a cut on its own
    soft: float = 0.30             # borderline distance: a cut only if the motion model also failed
    res_thr: float = 28.0          # grey levels: residual that, with a failed motion model, is a cut
    min_gap: int = 4               # frames; no two cuts closer than this (flash / fade protection)
    recent: deque = field(default_factory=lambda: deque(maxlen=15))
    recent_r: deque = field(default_factory=lambda: deque(maxlen=15))
    last_cut: int = -1000

    def update(self, n: int, d: float, conf: float, r: float = 0.0) -> bool:
        base = float(np.median(self.recent)) if len(self.recent) >= 3 else 0.0
        base_r = float(np.median(self.recent_r)) if len(self.recent_r) >= 3 else 0.0
        hist_cut = d > max(2.5 * base, base + 0.2) and (d >= self.hard or (d >= self.soft and conf < 0.3))
        res_cut = conf < 0.3 and r > max(self.res_thr, 2.5 * base_r)
        cut = (hist_cut or res_cut) and n - self.last_cut >= self.min_gap
        self.recent.append(d)
        self.recent_r.append(min(r, 255.0))
        if cut:
            self.last_cut = n
            self.recent.clear()
            self.recent_r.clear()
        return cut


def to_full_res(T: tuple, s: float) -> tuple:
    """Affine estimated on frames scaled by s -> the same motion in full-resolution px (S^-1 T S)."""
    a, b, c, d, e, f = T
    return (a, b, c / s, d, e, f / s)
