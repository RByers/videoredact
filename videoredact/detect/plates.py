"""Licence plates (EXPERIMENTAL, recall not measured): YOLOv9-t plate ONNX (open-image-models, MIT).

The shipped model is "end2end" (NonMaxSuppression inside). The CoreML EP cannot run that NMS when it has zero
candidates (PDT Q2: crash on empty frames), so at load the graph is cut in memory just before the NMS
(onnx_edit.cut_outputs: boxes xyxy + max class score) and NMS runs in numpy. The cut model runs fully on CoreML
(~11 ms per 640 tile on the M1 vs ~41 ms CPU). Plates are 15-40 px at 1080p, so tiles are mandatory."""
from __future__ import annotations

import time

import cv2
import numpy as np

from .backends import Detector, check_model, ort_session, register, run_tiles
from .boxes import make_tiles, merge_dets, nms
from ..common.onnx_edit import cut_outputs

SIZE = 640
CUT = ["/end2end/Squeeze_output_0", "/end2end/ReduceMax_output_0"]


def letterbox_center(img: np.ndarray, size: int = SIZE) -> tuple[np.ndarray, float, int, int]:
    h, w = img.shape[:2]
    r = size / max(h, w)
    nw, nh = max(1, round(w * r)), max(1, round(h * r))
    canvas = np.full((size, size, 3), 114, np.uint8)
    px, py = (size - nw) // 2, (size - nh) // 2
    canvas[py:py + nh, px:px + nw] = cv2.resize(img, (nw, nh), interpolation=cv2.INTER_LINEAR if r > 1
                                                else cv2.INTER_AREA)
    return canvas, r, px, py


class Plates(Detector):
    id = "plate_yolov9t"
    model_id = "plate_yolov9t"
    classes = ("plate",)

    def __init__(self, provider: str = "coreml", score: float = 0.25, threads: int = 0, tile: int = SIZE):
        raw = check_model(self.model_id).read_bytes()
        self.cut = True
        try:
            model = cut_outputs(raw, CUT)
        except (ValueError, IndexError, UnicodeDecodeError):
            model, self.cut = raw, False
        dummy = {"images": np.zeros((1, 3, SIZE, SIZE), np.float32)}
        try:
            self.sess, self.provider = ort_session(model, provider, threads, warmup=dummy, label=self.id)
        except Exception:      # noqa: BLE001 - graph cut failed to load: use the original model on CPU
            self.sess, self.provider = ort_session(raw, "cpu", threads, label=self.id)
            self.cut = False
        self.score, self.tile = score, tile
        self.store_threshold = score
        self.timing: dict[str, list[float]] = {}

    def _run(self, img: np.ndarray) -> list[list]:
        canvas, r, px, py = letterbox_center(img)
        x = np.ascontiguousarray(canvas[:, :, ::-1].transpose(2, 0, 1)[None].astype(np.float32) / 255.0)
        outs = self.sess.run(None, {"images": x})
        if self.cut:
            b, s = outs[0].reshape(-1, 4), outs[1].reshape(-1)
            keep = s >= self.score
            b, s = b[keep], s[keep]
            rows = [(bb, ss) for k in nms(b, s, 0.5) for bb, ss in [(b[k], s[k])]]
        else:   # end2end rows: [batch, x1, y1, x2, y2, cls, score]
            rows = [(row[1:5], row[6]) for row in outs[0] if row[6] >= self.score]
        return [[(bb[0] - px) / r, (bb[1] - py) / r, (bb[2] - px) / r, (bb[3] - py) / r, float(ss), "plate"]
                for bb, ss in rows]

    def tile_rects(self, w: int, h: int, up: int = 1) -> list[tuple]:
        return make_tiles(w, h, self.tile, 0.2) if max(h, w) > self.tile else []

    def _tile(self, bgr: np.ndarray, rect) -> list[list]:
        x0, y0, x1, y1 = rect
        return [[d[0] + x0, d[1] + y0, d[2] + x0, d[3] + y0, d[4], d[5]] for d in self._run(bgr[y0:y1, x0:x1])]

    def detect(self, bgr: np.ndarray, views: tuple[str, ...] = ("full",), cache=None, subsets=None) -> list[list]:
        h, w = bgr.shape[:2]
        out: list[list] = []
        subsets = subsets or {}
        for v in views:
            t0 = time.perf_counter()
            if v == "full":
                out += self._run(bgr)
            elif v == "tiles":
                rects = subsets.get(v, self.tile_rects(w, h))
                out += run_tiles(rects, lambda r: self._tile(bgr, r), cache, f"{self.id}:1", None)
            else:
                raise ValueError(v)
            self.timing.setdefault(v, []).append(time.perf_counter() - t0)
        out = merge_dets(out) if views != ("full",) else out
        return [[max(0.0, float(d[0])), max(0.0, float(d[1])), min(float(w), float(d[2])), min(float(h), float(d[3])), float(d[4]), d[5]]
                for d in out if d[2] - d[0] >= 2 and d[3] - d[1] >= 2]


@register("plate_yolov9t")
def _make(**kw) -> Plates:
    return Plates(**kw)
