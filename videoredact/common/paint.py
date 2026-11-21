"""THE redaction paint function (CONTRACTS.md §5.3). Used by render (every output frame), the server's exact
preview PNG and verify's reference frame. The web UI mirrors it approximately on the proxy (preview only).

Boxes are integer, even-aligned (x0, y0, x1, y1, style) in luma-plane pixels of 4:2:0 planes (as produced by
common.plan.materialise + display_box_to_planes). Rules:
  1. All "pixelate" boxes first, in the given order, then all "solid" boxes (solid wins overlaps).
  2. pixelate: the box is split into nx = max(1, round(w / B)) by ny = max(1, round(h / B)) cells with integer
     edges x0 + (i * w) // nx (same for y); each cell is set to the rounded mean of the SOURCE (unpainted)
     pixels of that cell. Chroma planes use the halved box and the same nx, ny. B = block_px (default 32).
  3. solid: Y = 16 (limited) / 0 (full range), U = V = 128, scaled by << 2 for 10-bit.
"""
from __future__ import annotations

from typing import Iterable, Sequence

import numpy as np

PaintBox = tuple[int, int, int, int, str]


def fill_values(bit_depth: int = 8, full_range: bool = False) -> tuple[int, int]:
    sh = 2 if bit_depth > 8 else 0
    return (0 if full_range else 16) << sh, 128 << sh


def _edges(a0: int, length: int, n: int) -> list[int]:
    return [a0 + (i * length) // n for i in range(n + 1)]


def cell_grid(x0: int, y0: int, x1: int, y1: int, block_px: int) -> tuple[list[int], list[int]]:
    """Luma cell edges (xs, ys) for a pixelated box. Chroma: cell_grid of the halved box with the same counts."""
    w, h = x1 - x0, y1 - y0
    nx, ny = max(1, round(w / block_px)), max(1, round(h / block_px))
    return _edges(x0, w, nx), _edges(y0, h, ny)


def _pixelate(dst: np.ndarray, src: np.ndarray, x0: int, y0: int, x1: int, y1: int, nx: int, ny: int) -> None:
    xs, ys = _edges(x0, x1 - x0, nx), _edges(y0, y1 - y0, ny)
    for j in range(ny):
        for i in range(nx):
            a, b, c, d = ys[j], ys[j + 1], xs[i], xs[i + 1]
            if b > a and d > c:
                dst[a:b, c:d] = np.round(src[a:b, c:d].mean(dtype=np.float64)).astype(dst.dtype)


def paint_planes(planes: Sequence[np.ndarray], boxes: Iterable[PaintBox], block_px: int = 32,
                 bit_depth: int = 8, full_range: bool = False) -> None:
    """Paint boxes into 4:2:0 [Y, U, V] planes in place."""
    boxes = list(boxes)
    if not boxes:
        return
    H, W = planes[0].shape
    norm = []
    for (x0, y0, x1, y1, style) in boxes:
        x0, y0 = max(0, x0 - (x0 & 1)), max(0, y0 - (y0 & 1))      # defensive: outward to even, clip
        x1, y1 = min(W, x1 + (x1 & 1)), min(H, y1 + (y1 & 1))
        if x1 > x0 and y1 > y0:
            norm.append((x0, y0, x1, y1, style))
    pix = [b for b in norm if b[4] == "pixelate"]
    if pix:
        src = [p.copy() for p in planes]
        for (x0, y0, x1, y1, _) in pix:
            w, h = x1 - x0, y1 - y0
            nx, ny = max(1, round(w / block_px)), max(1, round(h / block_px))
            _pixelate(planes[0], src[0], x0, y0, x1, y1, nx, ny)
            for k in (1, 2):
                _pixelate(planes[k], src[k], x0 // 2, y0 // 2, x1 // 2, y1 // 2, min(nx, w // 2), min(ny, h // 2))
    yv, cv = fill_values(bit_depth, full_range)
    for (x0, y0, x1, y1, style) in norm:
        if style != "pixelate":
            planes[0][y0:y1, x0:x1] = yv
            planes[1][y0 // 2:y1 // 2, x0 // 2:x1 // 2] = cv
            planes[2][y0 // 2:y1 // 2, x0 // 2:x1 // 2] = cv
