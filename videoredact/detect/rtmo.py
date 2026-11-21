"""RTMO-m (body7, 640, Apache-2.0) one-stage multi-person pose -> keypoint head boxes (class "head").

Face recall fallback (ARCHITECTURE §7, PRC): backs of heads, profiles, people looking down. A head box is a
square around the confident head keypoints (nose, eyes, ears), sized max(1.3 x keypoint span, 0.6 x shoulder
width); persons without a confident head keypoint produce no box (the "top of the person box" fallback tripled the
false area for little recall in PRC)."""
from __future__ import annotations

import time

import cv2
import numpy as np

from .backends import Detector, check_model, ort_session, register, run_tiles
from .boxes import make_tiles, nms

SIZE = 640


def letterbox114(img: np.ndarray, size: int = SIZE) -> tuple[np.ndarray, float]:
    h, w = img.shape[:2]
    r = min(size / h, size / w)
    nw, nh = max(1, int(round(w * r))), max(1, int(round(h * r)))
    canvas = np.full((size, size, 3), 114, np.uint8)
    canvas[:nh, :nw] = cv2.resize(img, (nw, nh), interpolation=cv2.INTER_AREA if r < 1 else cv2.INTER_LINEAR)
    return canvas, r


def head_box(kp: np.ndarray, person: tuple[float, float, float, float], kthr: float = 0.3):
    """COCO keypoints (17x3: x, y, score) -> square head box (x0, y0, x1, y1) or None."""
    x1, y1, x2, y2 = person
    pw = max(x2 - x1, 1.0)
    head = kp[:5][kp[:5, 2] >= kthr]
    if not len(head):
        return None
    sh = kp[5:7][kp[5:7, 2] >= kthr]
    span = max(np.ptp(head[:, 0]), np.ptp(head[:, 1])) if len(head) > 1 else 0.0
    size = 1.3 * span
    if len(sh) == 2:
        size = max(size, 0.6 * abs(sh[0, 0] - sh[1, 0]))
    size = min(max(size, 0.25 * pw, 4.0), pw * 1.2)
    cx, cy = float(head[:, 0].mean()), float(head[:, 1].mean() - 0.1 * size)
    return (cx - size / 2, cy - size / 2, cx + size / 2, cy + size / 2)


class RTMOHead(Detector):
    id = "rtmo_head"
    model_id = "rtmo_m"
    classes = ("head",)

    def __init__(self, provider: str = "coreml", score: float = 0.3, threads: int = 0, tile: int = SIZE):
        self.path = check_model(self.model_id)
        self.threads = threads
        # The graph's built-in score filter + NMS yields a zero-length tensor on frames without people, which the
        # CoreML EP cannot handle (P13). No warm-up check is possible; every failing call is re-run on a lazily
        # created CPU session, and if most calls fail (e.g. empty scenes) the adapter switches to CPU for good.
        self.sess, self.provider = ort_session(self.path, provider, threads, warmup=None, label=self.id)
        self.cpu = None
        self.calls = self.fallbacks = 0
        self.score, self.tile = score, tile
        self.store_threshold = score
        self.timing: dict[str, list[float]] = {}

    def _infer(self, x: np.ndarray):
        self.calls += 1
        if self.provider == "CoreML":
            try:
                return self.sess.run(None, {"input": x})
            except Exception:       # noqa: BLE001 - empty result on CoreML; redo on CPU
                self.fallbacks += 1
                if self.cpu is None:
                    self.cpu, _ = ort_session(self.path, "cpu", self.threads, label=self.id + "-cpu")
                if self.calls >= 30 and self.fallbacks > 0.6 * self.calls:
                    import logging
                    logging.getLogger("videoredact.detect").warning(
                        "rtmo_head: CoreML failed on %d of %d calls; switching to CPU", self.fallbacks, self.calls)
                    self.sess, self.provider = self.cpu, "CPU+CoreML"
                return self.cpu.run(None, {"input": x})
        return self.sess.run(None, {"input": x})

    def _run(self, img: np.ndarray) -> list[list]:
        canvas, r = letterbox114(img)
        x = np.ascontiguousarray(canvas.transpose(2, 0, 1)[None].astype(np.float32))
        dets, kps = self._infer(x)
        dets, kps = dets[0], kps[0]
        keep = dets[:, 4] >= self.score
        dets, kps = dets[keep], kps[keep]
        out = []
        for i in nms(dets[:, :4], dets[:, 4], 0.65):
            kp = kps[i].copy()
            kp[:, :2] /= r
            hb = head_box(kp, tuple(dets[i, :4] / r))
            if hb is not None:
                out.append([*hb, float(dets[i, 4]), "head"])
        return out

    def tile_rects(self, w: int, h: int, up: int = 1) -> list[tuple]:
        return make_tiles(w, h, self.tile, 0.25) if max(h, w) > self.tile else []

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
        if views != ("full",) and out:
            k = nms([d[:4] for d in out], [d[4] for d in out], 0.5, ios_thr=0.8)
            out = [out[i] for i in k]
        return [[max(0.0, float(d[0])), max(0.0, float(d[1])), min(float(w), float(d[2])), min(float(h), float(d[3])), float(d[4]), d[5]]
                for d in out if d[2] - d[0] >= 2 and d[3] - d[1] >= 2]


@register("rtmo_head")
def _make(**kw) -> RTMOHead:
    return RTMOHead(**kw)
