"""RTMO-m (body7, 640, Apache-2.0) one-stage multi-person pose -> keypoint head boxes (class "head").

Face recall fallback (ARCHITECTURE §7, PRC): backs of heads, profiles, people looking down. A head box is a
square around the confident head keypoints (nose, eyes, ears), sized max(1.3 x keypoint span, 0.6 x shoulder
width); persons without a confident head keypoint produce no box (the "top of the person box" fallback tripled the
false area for little recall in PRC)."""
from __future__ import annotations

import logging
import time

import cv2
import numpy as np

from .backends import Detector, check_model, ort_session, register, run_tiles
from .boxes import make_tiles, nms
from ..common.onnx_edit import fix_input_dims, list_nodes, split

SIZE = 640
log = logging.getLogger("videoredact.detect")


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
        raw = check_model(self.model_id).read_bytes()
        self.threads = threads
        self.score, self.tile = score, tile
        self.store_threshold = score
        self.timing: dict[str, list[float]] = {}
        self.head = self.cross = None
        # The end2end graph has a dynamic batch and a dynamic tail (score filter, TopK, NMS, per-person keypoint
        # decoding). On the CoreML EP that left 315 of 718 nodes in 12 partitions (~220 ms per pass on the M1) and
        # crashed on frames without people (zero-length tensors). So the graph is split after its last Conv: the
        # static backbone + heads (batch fixed to 1) run on CoreML in one partition (~47 ms), the tail on the CPU
        # (~6 ms). Outputs match the CPU-only model.
        if provider == "coreml":
            try:
                ops = [n["op_type"] for n in list_nodes(raw)]
                last_conv = max(i for i, op in enumerate(ops) if op == "Conv")
                head, tail, self.cross = split(raw, last_conv)
                head = fix_input_dims(head, {0: 1})
                x = {"input": np.full((1, 3, SIZE, SIZE), 114, np.float32)}
                self.head, hp = ort_session(head, "coreml", threads, warmup=x, label=self.id + "-backbone")
                self.sess, _ = ort_session(tail, "cpu", threads, label=self.id + "-tail")
                self._infer(x["input"])            # verify the pair end to end on an empty frame
                self.provider = "CoreML+CPU" if hp == "CoreML" else "CPU"
                return
            except Exception as e:      # noqa: BLE001 - any failure: run the original model on the CPU
                log.warning("rtmo_head: backbone/tail split failed (%s: %s); using CPU", type(e).__name__,
                            str(e)[:200])
                self.head = self.cross = None
        self.sess, self.provider = ort_session(raw, "cpu", threads, label=self.id)

    def _infer(self, x: np.ndarray):
        if self.head is None:
            return self.sess.run(None, {"input": x})
        mid = self.head.run(self.cross, {"input": x})
        return self.sess.run(None, dict(zip(self.cross, mid)))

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
