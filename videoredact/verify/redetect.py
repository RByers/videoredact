"""Independent re-detection of the OUTPUT video with the validator model (YuNet 2023mar, a different model family from
the SCRFD/RTMO pipeline). Verify may not import detect, so this is a small self-contained wrapper.

Passes (presets.VALIDATOR cadence): the whole frame scaled to <= 1280 px long side every frame, plus native-resolution
640 px tiles (25 % overlap) every `tiles_every`-th frame. A detection is a *residual* when its shrunken box
(inset 15 % per side) is covered < 90 % by the redacted boxes of that frame.

Backends. The network runs on ONNX Runtime's CoreML EP (GPU) with the input shape fixed per call shape (full frame
1 x 3 x H x W padded to 32; all tiles of a frame as ONE batch B x 3 x 640 x 640): with fixed shapes the whole graph
is one CoreML partition (106/106 nodes). Pre/post-processing reproduces OpenCV's FaceDetectorYN exactly (pad
bottom/right to a multiple of 32, BGR float 0..255, score = sqrt(clamp(cls) * clamp(obj)), box/landmark decode per
stride, cv2.dnn.NMSBoxes on int rects at 0.3, top-k 5000). Measured against cv2.FaceDetectorYN on real renders:
every detection matched, boxes within 3e-4 px, scores within 2e-6. Each new CoreML session is cross-checked once
against an ORT CPU run of the same input; any CoreML failure or mismatch, or VIDEOREDACT_FORCE_CPU=1, falls back to
cv2.FaceDetectorYN on the CPU (the original path).

`submit()` runs detection on one worker thread so the caller can overlap it with its own per-frame checks."""
from __future__ import annotations

import hashlib
import logging
import os
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import Optional, Sequence

import numpy as np

INSET = 0.15
COVER_OK = 0.90
FULL_LONG_SIDE = 1280
TILE = 640
NMS_IOU = 0.3             # FaceDetectorYN nms_threshold (per call)
TOP_K = 5000
STRIDES = (8, 16, 32)
OUTS = [f"{k}_{s}" for k in ("cls", "obj", "bbox", "kps") for s in STRIDES]
CHECK_TOL = 1e-3          # CoreML vs CPU raw-output tolerance of the one-off session cross-check (measured ~2e-6)

log = logging.getLogger("videoredact.verify")


def model_sha256(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _coreml_cache() -> Optional[Path]:
    """<work>/cache/coreml (shared with detect's compiled-model cache; never in the repo)."""
    try:
        from ..common.paths import work_root   # noqa: PLC0415
        d = work_root() / "cache" / "coreml"
        (d / "models").mkdir(parents=True, exist_ok=True)
        return d
    except OSError:
        return None


class _OrtYuNet:
    """YuNet on ORT + CoreML EP, one static-shape session per (batch, padded H, padded W)."""

    def __init__(self, model: Path, threshold: float):
        import onnxruntime as ort                                     # noqa: PLC0415
        from ..common.onnx_edit import cut_outputs                    # noqa: PLC0415
        if "CoreMLExecutionProvider" not in ort.get_available_providers():
            raise RuntimeError("CoreML EP not available")
        self.ort = ort
        self.thr = np.float32(threshold)
        self.thr_f = float(threshold)
        # outputs re-declared without the stale 640x640 shapes / value_info (they conflict with other input sizes)
        self.base = cut_outputs(Path(model).read_bytes(), OUTS)
        self.cache = _coreml_cache()
        self.sessions: dict[tuple[int, int, int], object] = {}

    def _session(self, b: int, ph: int, pw: int, x: np.ndarray):
        key = (b, ph, pw)
        s = self.sessions.get(key)
        if s is not None:
            return s
        from ..common.onnx_edit import fix_input_dims                 # noqa: PLC0415
        ort = self.ort
        m = fix_input_dims(self.base, {0: b, 2: ph, 3: pw})
        src: object = m
        opts = {"ModelFormat": "MLProgram", "MLComputeUnits": "ALL"}
        if self.cache is not None:
            p = self.cache / "models" / f"yunet-{hashlib.sha256(m).hexdigest()[:16]}.onnx"
            try:
                if not p.exists():
                    tmp = p.with_suffix(".tmp")
                    tmp.write_bytes(m)
                    tmp.replace(p)
                src = str(p)
                opts["ModelCacheDirectory"] = str(self.cache)
            except OSError:
                pass
        so = ort.SessionOptions()
        so.log_severity_level = 4
        s = ort.InferenceSession(src, so, providers=[("CoreMLExecutionProvider", opts), "CPUExecutionProvider"])
        if "CoreMLExecutionProvider" not in s.get_providers():
            raise RuntimeError("CoreML EP not used")
        # one-off cross-check against the CPU EP on this (real) input
        cpu = ort.InferenceSession(m, so, providers=["CPUExecutionProvider"])
        a, c = s.run(OUTS, {"input": x}), cpu.run(OUTS, {"input": x})
        diff = max(float(np.abs(u - v).max()) for u, v in zip(a, c))
        if not diff <= CHECK_TOL:
            raise RuntimeError(f"CoreML output differs from CPU by {diff:g}")
        self.sessions[key] = s
        return s

    def run(self, imgs: list[np.ndarray]) -> list[np.ndarray]:
        """Same-size HxWx3 uint8 BGR images -> FaceDetectorYN-format faces (N x 15 float32) per image."""
        h, w = imgs[0].shape[:2]
        ph, pw = (h - 1) // 32 * 32 + 32, (w - 1) // 32 * 32 + 32
        b = len(imgs)
        x = np.zeros((b, 3, ph, pw), np.float32)
        for i, im in enumerate(imgs):
            x[i, :, :h, :w] = im.transpose(2, 0, 1)
        outs = self._session(b, ph, pw, x).run(OUTS, {"input": x})
        return [self._post([o.reshape(b, -1, o.shape[-1])[i] for o in outs], ph, pw) for i in range(b)]

    def _post(self, outs: list[np.ndarray], ph: int, pw: int) -> np.ndarray:
        """OpenCV FaceDetectorYN::postProcess (decode per stride, then NMSBoxes on int rects)."""
        import cv2                                                    # noqa: PLC0415
        faces = []
        for i, st in enumerate(STRIDES):
            cols = pw // st
            cls = np.clip(outs[i].reshape(-1), 0, 1)
            obj = np.clip(outs[i + 3].reshape(-1), 0, 1)
            score = np.sqrt(cls * obj)
            idx = np.nonzero(score >= self.thr)[0]
            if not len(idx):
                continue
            bb = outs[i + 6].reshape(-1, 4)[idx]
            kp = outs[i + 9].reshape(-1, 10)[idx]
            r, c = (idx // cols).astype(np.float32), (idx % cols).astype(np.float32)
            s = np.float32(st)
            cx, cy = (c + bb[:, 0]) * s, (r + bb[:, 1]) * s
            bw, bh = np.exp(bb[:, 2]) * s, np.exp(bb[:, 3]) * s
            f = np.empty((len(idx), 15), np.float32)
            f[:, 0] = cx - bw / np.float32(2)
            f[:, 1] = cy - bh / np.float32(2)
            f[:, 2] = bw
            f[:, 3] = bh
            f[:, 4:14:2] = (kp[:, 0::2] + c[:, None]) * s
            f[:, 5:14:2] = (kp[:, 1::2] + r[:, None]) * s
            f[:, 14] = score[idx]
            faces.append(f)
        if not faces:
            return np.zeros((0, 15), np.float32)
        out = np.concatenate(faces)
        if len(out) > 1:
            rects = [[int(v) for v in row] for row in out[:, :4]]
            keep = cv2.dnn.NMSBoxes(rects, out[:, 14].tolist(), self.thr_f, NMS_IOU, 1.0, TOP_K)
            out = out[np.asarray(keep, np.int64).reshape(-1)]
        return out


class YuNet:
    def __init__(self, model: Path, threshold: float = 0.2, tiles_every: int = 2, provider: str = "coreml"):
        import cv2   # noqa: PLC0415 - imported lazily
        self.cv2 = cv2
        self.model = Path(model)
        self.thr = threshold
        self.tiles_every = max(0, tiles_every)
        self.det = None
        self._size: tuple[int, int] = (0, 0)
        self._ort: Optional[_OrtYuNet] = None
        self.backend = "CPU (cv2)"
        if provider == "coreml" and os.environ.get("VIDEOREDACT_FORCE_CPU") != "1":
            try:
                self._ort = _OrtYuNet(self.model, threshold)
                self.backend = "CoreML"
            except Exception as e:  # noqa: BLE001 - any EP problem means "use the CPU path"
                self._fallback(e)
        self._pool: Optional[ThreadPoolExecutor] = None

    def _fallback(self, e: BaseException) -> None:
        log.warning("validator: CoreML YuNet unavailable (%s: %s); using cv2 on the CPU", type(e).__name__,
                    str(e)[:200])
        self._ort = None
        self.backend = "CPU (cv2)"

    def _run_cv2(self, img: np.ndarray) -> np.ndarray:
        if self.det is None:
            self.det = self.cv2.FaceDetectorYN.create(str(self.model), "", (320, 320), self.thr, NMS_IOU, TOP_K)
        h, w = img.shape[:2]
        if (w, h) != self._size:
            self.det.setInputSize((w, h))
            self._size = (w, h)
        _, faces = self.det.detect(img)
        return faces if faces is not None else np.zeros((0, 15), np.float32)

    def _run(self, imgs: list[np.ndarray]) -> list[np.ndarray]:
        if self._ort is not None:
            try:
                return self._ort.run(imgs)
            except Exception as e:  # noqa: BLE001
                self._fallback(e)
        return [self._run_cv2(im) for im in imgs]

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
        for f in self._run([img])[0]:
            out.append([f[0] * sx, f[1] * sy, (f[0] + f[2]) * sx, (f[1] + f[3]) * sy, float(f[14])])
        if self.tiles_every and n % self.tiles_every == 0 and max(W, H) > 800:
            step = int(TILE * 0.75)
            xs = list(range(0, max(1, W - TILE) + 1, step))
            ys = list(range(0, max(1, H - TILE) + 1, step))
            if xs[-1] + TILE < W:
                xs.append(W - TILE)
            if ys[-1] + TILE < H:
                ys.append(H - TILE)
            origins, tiles = [], []
            for y in ys:
                for x in xs:
                    tile = bgr[y:y + TILE, x:x + TILE]
                    th, tw = tile.shape[:2]
                    if th < 64 or tw < 64:
                        continue
                    origins.append((x, y))
                    tiles.append(np.ascontiguousarray(tile))
            # all tiles of a frame share one size (frame >= TILE on both sides) -> one batched call; else one each
            same = len({t.shape for t in tiles}) == 1
            res = self._run(tiles) if same and tiles else [self._run([t])[0] for t in tiles]
            for (x, y), faces in zip(origins, res):
                for f in faces:
                    out.append([x + f[0], y + f[1], x + f[0] + f[2], y + f[1] + f[3], float(f[14])])
        return self._nms(out)

    def submit(self, bgr: np.ndarray, n: int) -> Future:
        """detect() on the worker thread (inference releases the GIL, so the caller's checks overlap it)."""
        if self._pool is None:
            self._pool = ThreadPoolExecutor(1, thread_name_prefix="yunet")
        return self._pool.submit(self.detect, bgr, n)

    def close(self) -> None:
        if self._pool is not None:
            self._pool.shutdown(wait=True, cancel_futures=True)
            self._pool = None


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
