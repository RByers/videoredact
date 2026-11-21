"""Box geometry helpers shared by detect and track (numpy only). Boxes are [x0, y0, x1, y1] display px."""
from __future__ import annotations

from typing import Sequence

import numpy as np


def as_boxes(b) -> np.ndarray:
    a = np.asarray(b, dtype=np.float64)
    return a.reshape(-1, 4) if a.size else np.zeros((0, 4))


def _inter(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    x1 = np.maximum(a[:, None, 0], b[None, :, 0])
    y1 = np.maximum(a[:, None, 1], b[None, :, 1])
    x2 = np.minimum(a[:, None, 2], b[None, :, 2])
    y2 = np.minimum(a[:, None, 3], b[None, :, 3])
    return np.clip(x2 - x1, 0, None) * np.clip(y2 - y1, 0, None)


def area(a: np.ndarray) -> np.ndarray:
    return np.clip(a[:, 2] - a[:, 0], 0, None) * np.clip(a[:, 3] - a[:, 1], 0, None)


def iou_matrix(a, b) -> np.ndarray:
    a, b = as_boxes(a), as_boxes(b)
    if not len(a) or not len(b):
        return np.zeros((len(a), len(b)))
    inter = _inter(a, b)
    return inter / np.maximum(area(a)[:, None] + area(b)[None, :] - inter, 1e-9)


def ios_matrix(a, b) -> np.ndarray:
    """Intersection over the smaller box (catches tile-cut partial boxes / boxes inside boxes)."""
    a, b = as_boxes(a), as_boxes(b)
    if not len(a) or not len(b):
        return np.zeros((len(a), len(b)))
    inter = _inter(a, b)
    return inter / np.maximum(np.minimum(area(a)[:, None], area(b)[None, :]), 1e-9)


def scale_box(b: Sequence[float], s: float) -> list[float]:
    cx, cy = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2
    w, h = (b[2] - b[0]) * s, (b[3] - b[1]) * s
    return [cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2]


def clip_box(b: Sequence[float], w: float, h: float) -> list[float]:
    return [min(max(b[0], 0.0), w), min(max(b[1], 0.0), h), min(max(b[2], 0.0), w), min(max(b[3], 0.0), h)]


def nms(boxes, scores, iou_thr: float = 0.4, ios_thr: float | None = None) -> list[int]:
    """Greedy NMS by score. With ios_thr, a box mostly contained in a kept higher-score box is also dropped
    (tile-cut fragments). Returns kept indices (descending score)."""
    b = as_boxes(boxes)
    if not len(b):
        return []
    order = np.argsort(-np.asarray(scores, dtype=np.float64), kind="stable")
    b = b[order]
    iou = iou_matrix(b, b)
    ios = ios_matrix(b, b) if ios_thr is not None else None
    alive = np.ones(len(b), bool)
    keep = []
    for i in range(len(b)):
        if not alive[i]:
            continue
        keep.append(int(order[i]))
        sup = iou[i] > iou_thr
        if ios is not None:
            sup |= ios[i] > ios_thr
        sup[: i + 1] = False
        alive &= ~sup
    return keep


def merge_dets(dets: list[list], iou_thr: float = 0.4, ios_thr: float = 0.75) -> list[list]:
    """Merge detections from overlapping views (full frame + tiles) of ONE detector: per cluster keep the highest
    score but grow the box to the union of strongly overlapping boxes of the same class, so a large face cut by a tile
    border is never shrunk to the fragment. dets: [x0, y0, x1, y1, score, cls]."""
    if not dets:
        return []
    out = []
    for cls in sorted({d[5] for d in dets}):
        ds = [d for d in dets if d[5] == cls]
        b = as_boxes([d[:4] for d in ds])
        s = np.array([d[4] for d in ds])
        order = np.argsort(-s, kind="stable")
        iou, ios = iou_matrix(b, b), ios_matrix(b, b)
        used = np.zeros(len(ds), bool)
        for i in order:
            if used[i]:
                continue
            grp = np.where(~used & ((iou[i] > iou_thr) | (ios[i] > ios_thr)))[0]
            used[grp] = True
            g = b[grp]
            # members all overlap the anchor strongly (no chaining), so their union is one face seen by
            # several views; a tile-cut fragment with a higher score never shrinks the full box
            box = [g[:, 0].min(), g[:, 1].min(), g[:, 2].max(), g[:, 3].max()]
            out.append([float(box[0]), float(box[1]), float(box[2]), float(box[3]), float(s[i]), cls])
    return out


def make_tiles(w: int, h: int, tile: int, overlap: float = 0.25) -> list[tuple[int, int, int, int]]:
    """Overlapping square tiles (x0, y0, x1, y1) covering a w x h frame; tile clipped to the frame."""
    tw, th = min(tile, w), min(tile, h)
    step_x, step_y = max(1, int(tw * (1 - overlap))), max(1, int(th * (1 - overlap)))
    xs = list(range(0, max(1, w - tw) + 1, step_x))
    ys = list(range(0, max(1, h - th) + 1, step_y))
    if xs[-1] + tw < w:
        xs.append(w - tw)
    if ys[-1] + th < h:
        ys.append(h - th)
    return [(x, y, x + tw, y + th) for y in ys for x in xs]
