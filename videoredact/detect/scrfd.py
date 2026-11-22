"""SCRFD-10G face detector (InsightFace det_10g, NON-COMMERCIAL weights) on ONNX Runtime.

Views (combined per frame by the cadence in detect/__init__.py):
  full   whole frame letterboxed to 640 (faces >= ~30 px at 1080p)
  tiles  native-resolution 640 px tiles, 25 % overlap (faces >= ~10 px)
  up2    320 px tiles upscaled 2x to 640 (faces 5-15 px; thorough only)
The shipped model has a fixed batch of 1 and dynamic H/W. Every view feeds exactly 640x640, and the input is fixed
to 1x3x640x640 at load (onnx_edit.fix_input_dims): with dynamic H/W the CoreML EP rejects the FPN Resize/Reshape
nodes and splits the graph into 4 CoreML/CPU partitions (~59 ms per tile on the M1); static, all 137 nodes run in
one CoreML partition.
Accelerator (`accel`): "ane" (default) compiles the CoreML NeuralNetwork format, which CoreML schedules on the Neural
Engine in fp16 (~4 ms per tile with 2 lanes; scores within ~0.003 of CPU); its three ResNet-D shortcut AveragePools
are switched from ceil_mode=1 (unsupported there; it would split the graph into 4 partitions with CPU hops, ~11 ms
and erratic with 2 lanes) to 0, which is identical on the even-sized maps of the 640 input. "gpu" compiles MLProgram
(fp32 on the GPU, ~21 ms per tile, outputs identical to CPU). The ANE also leaves the GPU to RTMO, which runs at the
same time. If ANE fails to load, the GPU path is tried, then CPU. VIDEOREDACT_SCRFD_ACCEL=gpu|ane overrides.
Detections of all views are merged with a union-preserving NMS (boxes.merge_dets)."""
from __future__ import annotations

import logging
import os
import time

import cv2
import numpy as np

from .backends import Detector, SessionPool, check_model, ort_session, register, run_tiles
from .boxes import make_tiles, merge_dets, nms
from ..common.onnx_edit import fix_input_dims, set_int_attr

log = logging.getLogger("videoredact.detect")

SIZE = 640
STRIDES = (8, 16, 32)
# CoreML EP options per accelerator (backends.ort_session `coreml`); MLComputeUnits stays ALL in both
ACCEL = {"ane": {"ModelFormat": "NeuralNetwork"}, "gpu": {"ModelFormat": "MLProgram"}}


def letterbox(img: np.ndarray, size: int = SIZE) -> tuple[np.ndarray, float]:
    """Top-left letterbox (pad 0 after normalisation = grey 127.5) -> (canvas, scale)."""
    h, w = img.shape[:2]
    r = min(size / h, size / w)
    nw, nh = max(1, int(round(w * r))), max(1, int(round(h * r)))
    canvas = np.full((size, size, 3), 127, np.uint8)
    canvas[:nh, :nw] = cv2.resize(img, (nw, nh), interpolation=cv2.INTER_AREA if r < 1 else cv2.INTER_LINEAR)
    return canvas, r


def to_blob(bgr: np.ndarray) -> np.ndarray:
    """BGR uint8 HxWx3 -> 1x3xHxW float32 RGB normalised (x - 127.5) / 128."""
    x = bgr[:, :, ::-1].astype(np.float32)
    x -= 127.5
    x *= 1.0 / 128.0
    return np.ascontiguousarray(x.transpose(2, 0, 1)[None])


class SCRFD(Detector):
    id = "scrfd10g"
    model_id = "scrfd10g"
    classes = ("face",)

    def __init__(self, provider: str = "coreml", score: float = 0.1, threads: int = 0, tile: int = SIZE,
                 overlap: float = 0.25, lanes: int = 1, accel: str = "ane"):
        raw = check_model(self.model_id).read_bytes()
        try:
            model = fix_input_dims(raw, {2: SIZE, 3: SIZE})
        except (ValueError, IndexError):
            model = raw
        static = model is not raw           # the ceil_mode edit below is exact only on the static 640 input
        dummy = {"input.1": np.zeros((1, 3, SIZE, SIZE), np.float32)}
        accel = os.environ.get("VIDEOREDACT_SCRFD_ACCEL") or accel
        n = max(1, lanes)

        def lanes_on(a: str) -> tuple[list, str]:
            m = model
            if a == "ane" and static:
                try:
                    m = set_int_attr(model, "AveragePool", "ceil_mode", 0)[0]
                except (ValueError, IndexError):
                    pass
            out, prov = [], ""
            for _ in range(n):
                s, prov = ort_session(m, provider, threads, warmup=dummy, label=f"{self.id}-{a}", coreml=ACCEL[a],
                                      cpu_fallback=False)
                if s is None:
                    return [], ""
                out.append(s)
            return out, prov

        sessions: list = []
        self.provider, self.accel = "CPU", "cpu"
        for a in (["ane", "gpu"] if accel == "ane" else ["gpu"]):
            sessions, prov = lanes_on(a)
            if sessions:                    # CoreML on `a`, or CPU when CoreML is off (provider "cpu", FORCE_CPU)
                self.provider, self.accel = prov, (a if prov == "CoreML" else "cpu")
                break
            log.warning("SCRFD: CoreML on the %s failed", a.upper())
        if not sessions:
            sessions = [ort_session(model, "cpu", threads, label=self.id)[0] for _ in range(n)]
        self.sess = sessions[0]
        self.pool = SessionPool(sessions)
        self.inp = self.sess.get_inputs()[0].name
        self.score, self.tile, self.overlap = score, tile, overlap
        self.store_threshold = score
        self._centers: dict[tuple[int, int, int], np.ndarray] = {}
        self.timing: dict[str, list[float]] = {}

    # ------------------------------------------------------------------ raw model
    def _anchors(self, h: int, w: int, st: int) -> np.ndarray:
        k = (h, w, st)
        if k not in self._centers:
            gy, gx = np.mgrid[: h // st, : w // st]
            c = np.stack([gx, gy], -1).astype(np.float32).reshape(-1, 2) * st
            self._centers[k] = np.repeat(c, 2, axis=0)
        return self._centers[k]

    def run_blob(self, blob: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """blob 1x3xHxW -> (boxes Nx4 in blob px, scores N), NMS 0.4 applied, scores >= self.score."""
        h, w = blob.shape[2:]
        outs = self.pool.run({self.inp: blob})
        boxes, scores = [], []
        for i, st in enumerate(STRIDES):
            sc = outs[i].reshape(-1)
            keep = sc >= self.score
            if not keep.any():
                continue
            d = outs[i + 3].reshape(-1, 4)[keep] * st
            c = self._anchors(h, w, st)[keep]
            boxes.append(np.stack([c[:, 0] - d[:, 0], c[:, 1] - d[:, 1], c[:, 0] + d[:, 2], c[:, 1] + d[:, 3]], 1))
            scores.append(sc[keep])
        if not boxes:
            return np.zeros((0, 4), np.float32), np.zeros(0, np.float32)
        b, s = np.concatenate(boxes), np.concatenate(scores)
        k = nms(b, s, 0.4)
        return b[k], s[k]

    # ------------------------------------------------------------------ views
    def view_full(self, bgr: np.ndarray) -> list[list]:
        canvas, r = letterbox(bgr)
        b, s = self.run_blob(to_blob(canvas))
        return [[*(bb / r).tolist(), float(sc), "face"] for bb, sc in zip(b, s)]

    def view_tiles(self, bgr: np.ndarray, up: int = 1, cache=None, rects=None) -> list[list]:
        """Native (up=1) or upscaled (up=2: tile/2 crops resized 2x) tiles (all, or the given subset `rects`).
        cache: TileCache (unchanged tiles re-use their previous detections)."""
        h, w = bgr.shape[:2]
        t = self.tile // up
        if max(h, w) <= t and up == 1:
            return []                      # the frame is smaller than one tile: "full" already saw it natively
        if rects is None:
            rects = self.tile_rects(w, h, up)
        return run_tiles(rects, lambda r: self._tile(bgr, r, up), cache, f"{self.id}:{up}", self.pool)

    def tile_rects(self, w: int, h: int, up: int = 1) -> list[tuple]:
        t = self.tile // up
        if max(h, w) <= t and up == 1:
            return []
        return make_tiles(w, h, t, self.overlap)

    def _tile(self, bgr: np.ndarray, rect, up: int) -> list[list]:
        x0, y0, x1, y1 = rect
        crop = bgr[y0:y1, x0:x1]
        if up != 1:
            crop = cv2.resize(crop, None, fx=up, fy=up, interpolation=cv2.INTER_LINEAR)
        ch, cw = crop.shape[:2]
        if (ch, cw) != (SIZE, SIZE):   # edge tiles of small frames: pad to the compiled 640 shape
            pad = np.full((SIZE, SIZE, 3), 127, np.uint8)
            pad[:ch, :cw] = crop[:SIZE, :SIZE]
            crop = pad
        b, s = self.run_blob(to_blob(crop))
        return [[x0 + bb[0] / up, y0 + bb[1] / up, x0 + bb[2] / up, y0 + bb[3] / up, float(sc), "face"]
                for bb, sc in zip(b.tolist(), s.tolist())]

    def detect(self, bgr: np.ndarray, views: tuple[str, ...] = ("full",), cache=None, subsets=None) -> list[list]:
        """views: full / tiles / up2. subsets: {view: [tile rects]} to run only some tiles (staggered cadence)."""
        dets: list[list] = []
        subsets = subsets or {}
        for v in views:
            t0 = time.perf_counter()
            if v == "full":
                dets += self.view_full(bgr)
            elif v == "tiles":
                dets += self.view_tiles(bgr, 1, cache, subsets.get(v))
            elif v == "up2":
                dets += self.view_tiles(bgr, 2, cache, subsets.get(v))
            else:
                raise ValueError(v)
            self.timing.setdefault(v, []).append(time.perf_counter() - t0)
        h, w = bgr.shape[:2]
        merged = merge_dets(dets) if views != ("full",) else dets
        return [[max(0.0, float(d[0])), max(0.0, float(d[1])), min(float(w), float(d[2])), min(float(h), float(d[3])), float(d[4]), d[5]]
                for d in merged if d[2] - d[0] >= 2 and d[3] - d[1] >= 2]

    def close(self) -> None:
        self.pool.close()


@register("scrfd10g")
def _make(**kw) -> SCRFD:
    return SCRFD(**kw)
