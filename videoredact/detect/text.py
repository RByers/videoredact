"""Text / documents (EXPERIMENTAL): Apple Vision text rectangles (macOS built-in, via pyobjc).

Uses VNRecognizeTextRequest in "fast" mode only for its bounding boxes (the recognised strings are discarded
immediately and never logged or stored). Falls back to VNDetectTextRectanglesRequest. Score = Vision confidence."""
from __future__ import annotations

import time

import cv2
import numpy as np

from .backends import Detector, register


class VisionText(Detector):
    id = "vision_text"
    model_id = ""
    classes = ("text",)
    provider = "Vision"

    def __init__(self, score: float = 0.3, **_):
        import Quartz  # noqa: F401
        import Vision  # noqa: F401
        from Foundation import NSData  # noqa: F401
        self.Q, self.V, self.NSData = Quartz, Vision, NSData
        self.score = score
        self.store_threshold = score
        self.timing: dict[str, list[float]] = {}

    def _cg(self, bgr: np.ndarray):
        h, w = bgr.shape[:2]
        rgba = np.ascontiguousarray(cv2.cvtColor(bgr, cv2.COLOR_BGR2RGBA))
        data = self.NSData.dataWithBytes_length_(rgba.tobytes(), rgba.nbytes)
        prov = self.Q.CGDataProviderCreateWithCFData(data)
        cs = self.Q.CGColorSpaceCreateDeviceRGB()
        return self.Q.CGImageCreate(w, h, 8, 32, w * 4, cs, self.Q.kCGImageAlphaNoneSkipLast, prov, None, False,
                                    self.Q.kCGRenderingIntentDefault)

    def tile_rects(self, w: int, h: int, up: int = 1) -> list[tuple]:
        return []

    def detect(self, bgr: np.ndarray, views: tuple[str, ...] = ("full",), cache=None, subsets=None) -> list[list]:
        t0 = time.perf_counter()
        h, w = bgr.shape[:2]
        req = self.V.VNRecognizeTextRequest.alloc().init()
        req.setRecognitionLevel_(1)            # fast
        req.setUsesLanguageCorrection_(False)
        handler = self.V.VNImageRequestHandler.alloc().initWithCGImage_options_(self._cg(bgr), None)
        ok, _ = handler.performRequests_error_([req], None)
        out = []
        for o in (req.results() or []) if ok else []:
            bb = o.boundingBox()
            x, y, bw, bh = bb.origin.x, bb.origin.y, bb.size.width, bb.size.height
            s = float(o.confidence())
            if s >= self.score:
                out.append([x * w, (1 - y - bh) * h, (x + bw) * w, (1 - y) * h, s, "text"])
        self.timing.setdefault("full", []).append(time.perf_counter() - t0)
        return out


@register("vision_text")
def _make(**kw) -> VisionText:
    return VisionText(**kw)
