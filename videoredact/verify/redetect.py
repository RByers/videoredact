"""Independent re-detection of the OUTPUT video with the validator model (YuNet 2023mar, a different model family from
the SCRFD/RTMO pipeline). Verify may not import detect, so this is a small self-contained OpenCV wrapper.

Passes (presets.VALIDATOR cadence): the whole frame scaled to <= 1280 px long side every frame, plus native-resolution
640 px tiles (25 % overlap) every `tiles_every`-th frame. A detection is a *residual* when its shrunken box
(inset 15 % per side) is covered < 90 % by the redacted boxes of that frame."""
from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Optional, Sequence

import numpy as np

INSET = 0.15
COVER_OK = 0.90
FULL_LONG_SIDE = 1280
TILE = 640


def model_sha256(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


class YuNet:
    def __init__(self, model: Path, threshold: float = 0.2, tiles_every: int = 2):
        import cv2   # noqa: PLC0415 - imported lazily (importing cv2 beside PyAV prints harmless ObjC warnings)
        self.cv2 = cv2
        self.thr = threshold
        self.tiles_every = max(0, tiles_every)
        self.det = cv2.FaceDetectorYN.create(str(model), "", (320, 320), threshold, 0.3, 5000)
        self._size: tuple[int, int] = (0, 0)

    def _run(self, img: np.ndarray) -> np.ndarray:
        h, w = img.shape[:2]
        if (w, h) != self._size:
            self.det.setInputSize((w, h))
            self._size = (w, h)
        _, faces = self.det.detect(img)
        return faces if faces is not None else np.zeros((0, 15), np.float32)

    @staticmethod
    def _nms(boxes: list[list[float]], iou_thr: float = 0.4) -> list[list[float]]:
        boxes = sorted(boxes, key=lambda b: -b[4])
        keep: list[list[float]] = []
        for b in boxes:
            ok = True
            for k in keep:
                ix = max(0.0, min(b[2], k[2]) - max(b[0], k[0]))
                iy = max(0.0, min(b[3], k[3]) - max(b[1], k[1]))
                inter = ix * iy
                ua = (b[2] - b[0]) * (b[3] - b[1]) + (k[2] - k[0]) * (k[3] - k[1]) - inter
                if ua > 0 and inter / ua > iou_thr:
                    ok = False
                    break
            if ok:
                keep.append(b)
        return keep

    def detect(self, bgr: np.ndarray, n: int) -> list[list[float]]:
        """[[x0, y0, x1, y1, score], ...] in frame pixels."""
        cv2 = self.cv2
        H, W = bgr.shape[:2]
        out: list[list[float]] = []
        sc = min(1.0, FULL_LONG_SIDE / max(W, H))
        img = cv2.resize(bgr, (max(32, int(round(W * sc / 32)) * 32), max(32, int(round(H * sc / 32)) * 32))) \
            if sc < 1.0 else bgr
        sx, sy = W / img.shape[1], H / img.shape[0]
        for f in self._run(img):
            out.append([f[0] * sx, f[1] * sy, (f[0] + f[2]) * sx, (f[1] + f[3]) * sy, float(f[14])])
        if self.tiles_every and n % self.tiles_every == 0 and max(W, H) > 800:
            step = int(TILE * 0.75)
            xs = list(range(0, max(1, W - TILE) + 1, step))
            ys = list(range(0, max(1, H - TILE) + 1, step))
            if xs[-1] + TILE < W:
                xs.append(W - TILE)
            if ys[-1] + TILE < H:
                ys.append(H - TILE)
            for y in ys:
                for x in xs:
                    tile = bgr[y:y + TILE, x:x + TILE]
                    th, tw = tile.shape[:2]
                    if th < 64 or tw < 64:
                        continue
                    for f in self._run(np.ascontiguousarray(tile)):
                        out.append([x + f[0], y + f[1], x + f[0] + f[2], y + f[1] + f[3], float(f[14])])
        return self._nms(out)


def covered_fraction(box: Sequence[float], rects: Sequence[Sequence[float]]) -> float:
    """Fraction of the validator box shrunk by INSET per side that lies inside the union of rects."""
    x0, y0, x1, y1 = box
    w, h = x1 - x0, y1 - y0
    if w <= 0 or h <= 0:
        return 1.0
    return covered_fraction_raw((x0 + INSET * w, y0 + INSET * h, x1 - INSET * w, y1 - INSET * h), rects)


def covered_fraction_raw(box: Sequence[float], rects: Sequence[Sequence[float]]) -> float:
    """Fraction of box (x0, y0, x1, y1) inside the union of rects."""
    x0, y0, x1, y1 = box
    xi0, xi1 = int(np.floor(x0)), max(int(np.ceil(x1)), int(np.floor(x0)) + 1)
    yi0, yi1 = int(np.floor(y0)), max(int(np.ceil(y1)), int(np.floor(y0)) + 1)
    m = np.zeros((yi1 - yi0, xi1 - xi0), bool)
    for r in rects:
        a0, b0 = max(int(r[0]), xi0) - xi0, max(int(r[1]), yi0) - yi0
        a1, b1 = min(int(r[2]), xi1) - xi0, min(int(r[3]), yi1) - yi0
        if a1 > a0 and b1 > b0:
            m[b0:b1, a0:a1] = True
    return float(m.mean())
