"""Static-tile skip (P13): on a static camera most tiles do not change between the frames a tile pass runs on.
A tile is skipped (its previous detections are re-emitted) when its 1/8-scale grey thumbnail differs from the
thumbnail of the frame it last ran on by a mean absolute difference < mad_thr AND no 8x8-thumbnail-pixel block
(64x64 source px) changed by more than block_thr grey levels on average; a tile is never reused for more than
max_age frames, and every tile runs on frames the scheduler marks as "full set" (cuts, fast motion)."""
from __future__ import annotations

import cv2
import numpy as np

THUMB = 8          # source px per thumbnail px


def thumbnail(bgr: np.ndarray) -> np.ndarray:
    h, w = bgr.shape[:2]
    g = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    return cv2.resize(g, (max(1, w // THUMB), max(1, h // THUMB)), interpolation=cv2.INTER_AREA).astype(np.int16)


class TileCache:
    def __init__(self, mad_thr: float = 1.2, block_thr: float = 5.0, max_age: int = 30, enabled: bool = True):
        self.mad_thr, self.block_thr, self.max_age, self.enabled = mad_thr, block_thr, max_age, enabled
        self.state: dict[tuple, tuple] = {}       # (key, rect) -> (n, thumb crop, dets)
        self.n = -1
        self.thumb: np.ndarray | None = None
        self.force = True
        self.hits = self.misses = 0

    def new_frame(self, n: int, thumb: np.ndarray, force: bool) -> None:
        self.n, self.thumb, self.force = n, thumb, force or not self.enabled

    def _crop(self, rect) -> np.ndarray:
        x0, y0, x1, y1 = rect
        return self.thumb[y0 // THUMB:max(y0 // THUMB + 1, y1 // THUMB), x0 // THUMB:max(x0 // THUMB + 1, x1 // THUMB)]

    def lookup(self, key: str, rect) -> list | None:
        if self.force or self.thumb is None:
            self.misses += 1
            return None
        st = self.state.get((key, rect))
        if st is None or self.n - st[0] > self.max_age:
            self.misses += 1
            return None
        cur = self._crop(rect)
        if cur.shape != st[1].shape:
            self.misses += 1
            return None
        d = np.abs(cur - st[1]).astype(np.float32)
        if d.mean() >= self.mad_thr:
            self.misses += 1
            return None
        h, w = d.shape
        bh, bw = max(1, h // 8), max(1, w // 8)
        blocks = d[: h - h % bh, : w - w % bw].reshape(h // bh, bh, w // bw, bw).mean(axis=(1, 3))
        if blocks.size and blocks.max() >= self.block_thr:
            self.misses += 1
            return None
        self.hits += 1
        return [list(x) for x in st[2]]

    def store(self, key: str, rect, dets: list) -> None:
        if self.thumb is not None:
            self.state[(key, rect)] = (self.n, self._crop(rect).copy(), [list(x) for x in dets])
