"""THE redaction paint function (CONTRACTS.md §5.3). Used by render (every output frame), the server's exact
preview PNG and verify's reference frame. The web UI mirrors it approximately on the proxy (preview only).

Boxes are integer, even-aligned (x0, y0, x1, y1, style) in luma-plane pixels of 4:2:0 planes (as produced by
common.plan.materialise + display_box_to_planes). Rules:
  1. All "pixelate" boxes first, in the given order, then all "solid" boxes (solid wins overlaps).
  2. pixelate: the mosaic grid is anchored to the FRAME, not to the box: grid lines at multiples of B (luma;
     B = block_px, resolved per video from settings.block_pct) and at (k * B) // 2 in the chroma planes. Every
     pixel of the box is set to the
     rounded mean of the SOURCE (unpainted) pixels of the whole grid cell it lies in (clipped to the frame), so a
     cell's value does not depend on the box: a box that wobbles by a pixel or two from frame to frame (tracking
     jitter) only changes which cells are painted at its edges, never re-samples the interior (no shimmer), and
     overlapping pixelate boxes agree. Each painted value is a mean over a full B x B block (at least as coarse as
     a box-anchored grid).
  3. solid: Y = 16 (limited) / 0 (full range), U = V = 128, scaled by << 2 for 10-bit.
"""
from __future__ import annotations

from typing import Iterable, Sequence

import numpy as np

PaintBox = tuple[int, int, int, int, str]


def fill_values(bit_depth: int = 8, full_range: bool = False) -> tuple[int, int]:
    sh = 2 if bit_depth > 8 else 0
    return (0 if full_range else 16) << sh, 128 << sh


def _floor_cell(a: int, block: int, sub: int) -> int:
    """Index k of the grid cell [(k*block)//sub, ((k+1)*block)//sub) that contains coordinate a."""
    k = (a * sub) // block
    while ((k + 1) * block) // sub <= a:      # integer-division corrections for odd block with sub=2
        k += 1
    while (k * block) // sub > a:
        k -= 1
    return k


def _lines(a0: int, a1: int, block: int, sub: int = 1) -> list[int]:
    """Grid lines covering [a0, a1): first line <= a0, last line >= a1 (unclipped)."""
    k0, k1 = _floor_cell(a0, block, sub), _floor_cell(a1 - 1, block, sub) + 1
    return [(k * block) // sub for k in range(k0, k1 + 1)]


def cell_grid(x0: int, y0: int, x1: int, y1: int, block_px: int) -> tuple[list[int], list[int]]:
    """Luma edges (xs, ys) of the painted cells of a pixelated box: the box edges plus every frame-grid line
    (multiple of block_px) strictly inside it. Each painted cell is flat."""
    def seg(a0, a1):
        return [a0] + _lines(a0, a1, block_px)[1:-1] + [a1]
    return seg(x0, x1), seg(y0, y1)


def _pixelate(dst: np.ndarray, src: np.ndarray, x0: int, y0: int, x1: int, y1: int, block: int, sub: int) -> None:
    H, W = src.shape
    xl = [min(v, W) for v in _lines(x0, x1, block, sub)]
    yl = [min(v, H) for v in _lines(y0, y1, block, sub)]
    reg = src[yl[0]:yl[-1], xl[0]:xl[-1]].astype(np.float64)
    rs, cs = [v - yl[0] for v in yl[:-1]], [v - xl[0] for v in xl[:-1]]
    sums = np.add.reduceat(np.add.reduceat(reg, rs, axis=0), cs, axis=1)
    rh, cw = np.diff(yl), np.diff(xl)
    means = np.round(sums / np.outer(rh, cw)).astype(dst.dtype)
    full = np.repeat(np.repeat(means, rh, axis=0), cw, axis=1)
    dst[y0:y1, x0:x1] = full[y0 - yl[0]:y1 - yl[0], x0 - xl[0]:x1 - xl[0]]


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
            _pixelate(planes[0], src[0], x0, y0, x1, y1, block_px, 1)
            for k in (1, 2):
                _pixelate(planes[k], src[k], x0 // 2, y0 // 2, x1 // 2, y1 // 2, block_px, 2)
    yv, cv = fill_values(bit_depth, full_range)
    for (x0, y0, x1, y1, style) in norm:
        if style != "pixelate":
            planes[0][y0:y1, x0:x1] = yv
            planes[1][y0 // 2:y1 // 2, x0 // 2:x1 // 2] = cv
            planes[2][y0 // 2:y1 // 2, x0 // 2:x1 // 2] = cv
