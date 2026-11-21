"""Shared helpers for the detect->track prototype (throwaway quality, not production).

Detectors (all return list of Det = (x1, y1, x2, y2, score, src) in full-frame pixel coords):
  - YuNet via cv2.FaceDetectorYN (CPU, OpenCV DNN)
  - Apple Vision VNDetectFaceRectanglesRequest rev3 (pyobjc; ANE/GPU chosen by the OS)
  - Apple Vision VNDetectHumanRectanglesRequest (person fallback)
  - YOLOv9-t plate detector (onnxruntime, CoreML EP or CPU)
Plus tiling, NMS/union and PyAV decoding.
"""
from __future__ import annotations

import os
import time
from fractions import Fraction

import av
import cv2
import numpy as np

ROOT = "/Users/rbagent/code/videoredact"
MODELS = f"{ROOT}/models"
SAMPLES = f"{ROOT}/samples"
WORK = os.environ.get("PROTO_WORK", f"{ROOT}/work/proto-detect")
os.makedirs(WORK, exist_ok=True)


# ---------------------------------------------------------------- decoding
def open_video(path):
    c = av.open(path)
    s = c.streams.video[0]
    s.thread_type = "AUTO"
    return c, s


def frame_to_bgr(frame, sar=None, fix_sar=True):
    img = frame.to_ndarray(format="bgr24")
    if fix_sar and sar and sar != 1:
        h, w = img.shape[:2]
        img = cv2.resize(img, (max(2, round(w * float(sar))), h), interpolation=cv2.INTER_AREA)
    return img


def iter_frames(path, max_frames=None, start_s=0.0, fix_sar=True):
    """Yield (index, pts_seconds, bgr). Index counts decoded frames from start."""
    c, s = open_video(path)
    if start_s > 0:
        c.seek(int(start_s / s.time_base), stream=s)
    i = 0
    for fr in c.decode(s):
        t = float(fr.pts * s.time_base) if fr.pts is not None else None
        if t is not None and t < start_s - 1e-3:
            continue
        yield i, t, frame_to_bgr(fr, s.sample_aspect_ratio, fix_sar)
        i += 1
        if max_frames and i >= max_frames:
            break
    c.close()


def grab_frames_at(path, times_s):
    """Return list of (t, bgr) nearest at/after each requested time (seek + decode)."""
    out = []
    c, s = open_video(path)
    for t in times_s:
        c.seek(int(t / s.time_base), stream=s, backward=True)
        for fr in c.decode(s):
            if fr.pts is not None and float(fr.pts * s.time_base) >= t - 1e-3:
                out.append((float(fr.pts * s.time_base), frame_to_bgr(fr, s.sample_aspect_ratio)))
                break
    c.close()
    return out


def duration_s(path):
    c = av.open(path)
    d = c.duration / 1e6 if c.duration else float(c.streams.video[0].duration * c.streams.video[0].time_base)
    c.close()
    return d


# ---------------------------------------------------------------- geometry
def iou_matrix(a, b):
    a = np.asarray(a, dtype=np.float32).reshape(-1, 4)
    b = np.asarray(b, dtype=np.float32).reshape(-1, 4)
    if len(a) == 0 or len(b) == 0:
        return np.zeros((len(a), len(b)), np.float32)
    x1 = np.maximum(a[:, None, 0], b[None, :, 0])
    y1 = np.maximum(a[:, None, 1], b[None, :, 1])
    x2 = np.minimum(a[:, None, 2], b[None, :, 2])
    y2 = np.minimum(a[:, None, 3], b[None, :, 3])
    inter = np.clip(x2 - x1, 0, None) * np.clip(y2 - y1, 0, None)
    aa = (a[:, 2] - a[:, 0]) * (a[:, 3] - a[:, 1])
    ab = (b[:, 2] - b[:, 0]) * (b[:, 3] - b[:, 1])
    return inter / np.maximum(aa[:, None] + ab[None, :] - inter, 1e-6)


def ios_matrix(a, b):
    """intersection over the smaller box (catches tile-cut partial boxes)."""
    a = np.asarray(a, dtype=np.float32).reshape(-1, 4)
    b = np.asarray(b, dtype=np.float32).reshape(-1, 4)
    if len(a) == 0 or len(b) == 0:
        return np.zeros((len(a), len(b)), np.float32)
    x1 = np.maximum(a[:, None, 0], b[None, :, 0])
    y1 = np.maximum(a[:, None, 1], b[None, :, 1])
    x2 = np.minimum(a[:, None, 2], b[None, :, 2])
    y2 = np.minimum(a[:, None, 3], b[None, :, 3])
    inter = np.clip(x2 - x1, 0, None) * np.clip(y2 - y1, 0, None)
    aa = (a[:, 2] - a[:, 0]) * (a[:, 3] - a[:, 1])
    ab = (b[:, 2] - b[:, 0]) * (b[:, 3] - b[:, 1])
    return inter / np.maximum(np.minimum(aa[:, None], ab[None, :]), 1e-6)


def merge_dets(dets, iou_thr=0.3, ios_thr=0.7):
    """Greedy NMS by score; a box suppressed by IoU>thr or mostly-contained (IoS) in a kept one.
    Keeps the source tags of suppressed boxes (src becomes e.g. 'yunet+vision')."""
    if not dets:
        return []
    dets = sorted(dets, key=lambda d: -d[4])
    boxes = np.array([d[:4] for d in dets], np.float32)
    iou = iou_matrix(boxes, boxes)
    ios = ios_matrix(boxes, boxes)
    used = np.zeros(len(dets), bool)
    out = []
    for i in range(len(dets)):
        if used[i]:
            continue
        grp = np.where((~used) & ((iou[i] > iou_thr) | (ios[i] > ios_thr)))[0]
        used[grp] = True
        srcs = sorted({s for g in grp for s in dets[g][5].split("+")})
        d = dets[i]
        out.append((d[0], d[1], d[2], d[3], d[4], "+".join(srcs)))
    return out


def make_tiles(w, h, tile=640, overlap=0.25):
    """Overlapping square tiles covering the frame at native resolution."""
    step = int(tile * (1 - overlap))
    xs = list(range(0, max(1, w - tile) + 1, step))
    ys = list(range(0, max(1, h - tile) + 1, step))
    if xs[-1] + tile < w:
        xs.append(w - tile)
    if ys[-1] + tile < h:
        ys.append(h - tile)
    return [(max(0, x), max(0, y), min(w, x + tile), min(h, y + tile)) for y in ys for x in xs]


# ---------------------------------------------------------------- YuNet
class YuNet:
    def __init__(self, score=0.5, nms=0.3, topk=5000):
        self.det = cv2.FaceDetectorYN.create(f"{MODELS}/face_detection_yunet_2023mar.onnx", "", (320, 320), score, nms, topk)
        self.size = None

    def _run(self, img):
        h, w = img.shape[:2]
        if self.size != (w, h):
            self.det.setInputSize((w, h))
            self.size = (w, h)
        _, faces = self.det.detect(img)
        out = []
        if faces is not None:
            for f in faces:
                x, y, bw, bh = f[:4]
                out.append((float(x), float(y), float(x + bw), float(y + bh), float(f[14])))
        return out

    def detect(self, img, mode="full", long_side=1280, tile=640):
        """mode: 'full' (resize long side to <=long_side), 'tiles' (full + native tiles),
        'up2' (full + 2x-upscaled tiles: helps faces < ~15 px)."""
        h, w = img.shape[:2]
        dets = []
        s = min(1.0, long_side / max(h, w))
        small = cv2.resize(img, (round(w * s), round(h * s)), interpolation=cv2.INTER_AREA) if s < 1 else img
        for b in self._run(small):
            dets.append((b[0] / s, b[1] / s, b[2] / s, b[3] / s, b[4], "yunet"))
        if mode in ("tiles", "up2"):
            up = 2.0 if mode == "up2" else 1.0
            t = int(tile / up)
            for (x1, y1, x2, y2) in make_tiles(w, h, t, 0.25):
                crop = img[y1:y2, x1:x2]
                if up != 1:
                    crop = cv2.resize(crop, None, fx=up, fy=up, interpolation=cv2.INTER_CUBIC)
                for b in self._run(crop):
                    dets.append((x1 + b[0] / up, y1 + b[1] / up, x1 + b[2] / up, y1 + b[3] / up, b[4], "yunet"))
            dets = merge_dets(dets)
        return dets


# ---------------------------------------------------------------- Apple Vision
_vision = None


def _vis():
    global _vision
    if _vision is None:
        import Quartz  # noqa
        import Vision  # noqa
        from Foundation import NSData  # noqa
        _vision = (Quartz, Vision, NSData)
    return _vision


def bgr_to_cgimage(img):
    Quartz, Vision, NSData = _vis()
    h, w = img.shape[:2]
    rgba = np.ascontiguousarray(cv2.cvtColor(img, cv2.COLOR_BGR2RGBA))
    data = NSData.dataWithBytes_length_(rgba.tobytes(), rgba.nbytes)
    prov = Quartz.CGDataProviderCreateWithCFData(data)
    cs = Quartz.CGColorSpaceCreateDeviceRGB()
    return Quartz.CGImageCreate(w, h, 8, 32, w * 4, cs, Quartz.kCGImageAlphaNoneSkipLast, prov, None, False,
                                Quartz.kCGRenderingIntentDefault)


def _vision_run(img, req_factory, src):
    Quartz, Vision, NSData = _vis()
    h, w = img.shape[:2]
    cg = bgr_to_cgimage(img)
    req = req_factory()
    handler = Vision.VNImageRequestHandler.alloc().initWithCGImage_options_(cg, None)
    ok, err = handler.performRequests_error_([req], None)
    out = []
    if not ok:
        return out
    for o in req.results() or []:
        bb = o.boundingBox()
        x, y, bw, bh = bb.origin.x, bb.origin.y, bb.size.width, bb.size.height
        out.append((x * w, (1 - y - bh) * h, (x + bw) * w, (1 - y) * h, float(o.confidence()), src))
    return out


def _face_req():
    _, Vision, _ = _vis()
    r = Vision.VNDetectFaceRectanglesRequest.alloc().init()
    r.setRevision_(3)
    return r


def _human_req():
    _, Vision, _ = _vis()
    r = Vision.VNDetectHumanRectanglesRequest.alloc().init()
    try:
        r.setRevision_(2)
        r.setUpperBodyOnly_(False)
    except Exception:
        pass
    return r


class VisionFaces:
    def detect(self, img, mode="full", tile=640):
        """mode 'full' = whole frame (Vision rescales internally); 'tiles' = full + overlapping
        tiles of `tile` px (Vision upsamples small crops internally, so smaller tile = more zoom);
        'up2' = full + 320 px tiles."""
        dets = _vision_run(img, _face_req, "vision")
        if mode in ("tiles", "up2"):
            h, w = img.shape[:2]
            t = 320 if mode == "up2" else tile
            for (x1, y1, x2, y2) in make_tiles(w, h, min(t, w, h), 0.25):
                for d in _vision_run(img[y1:y2, x1:x2], _face_req, "vision"):
                    dets.append((d[0] + x1, d[1] + y1, d[2] + x1, d[3] + y1, d[4], d[5]))
            dets = merge_dets(dets)
        return dets


class VisionHumans:
    def detect(self, img):
        return _vision_run(img, _human_req, "vhuman")


# ---------------------------------------------------------------- plates (ORT)
class Plates:
    def __init__(self, provider="coreml", score=0.25):
        import onnxruntime as ort
        so = ort.SessionOptions()
        so.log_severity_level = 4
        if provider == "coreml":
            provs = [("CoreMLExecutionProvider", {"MLComputeUnits": "ALL"}), "CPUExecutionProvider"]
        else:
            provs = ["CPUExecutionProvider"]
        self.sess = ort.InferenceSession(f"{MODELS}/yolo-v9-t-640-license-plates-end2end.onnx", so, providers=provs)
        self.score = score
        self.cpu_fallback, self.n_fallback = None, 0

    def _run(self, img):
        h, w = img.shape[:2]
        r = 640 / max(h, w)
        nw, nh = round(w * r), round(h * r)
        canvas = np.full((640, 640, 3), 114, np.uint8)
        px, py = (640 - nw) // 2, (640 - nh) // 2
        canvas[py:py + nh, px:px + nw] = cv2.resize(img, (nw, nh), interpolation=cv2.INTER_LINEAR if r > 1 else cv2.INTER_AREA)
        x = canvas[:, :, ::-1].transpose(2, 0, 1)[None].astype(np.float32) / 255.0
        try:
            o = self.sess.run(None, {"images": x})[0]
        except Exception:
            # CoreML EP fails when the end2end NMS yields zero boxes (dynamic 0-length shape).
            # Fall back to a CPU session for that frame; counted so the cost is visible.
            if self.cpu_fallback is None:
                import onnxruntime as ort
                so = ort.SessionOptions()
                so.log_severity_level = 4
                self.cpu_fallback = ort.InferenceSession(f"{MODELS}/yolo-v9-t-640-license-plates-end2end.onnx", so,
                                                         providers=["CPUExecutionProvider"])
            self.n_fallback += 1
            o = self.cpu_fallback.run(None, {"images": x})[0]
        out = []
        for row in o:
            # end2end: [batch, x1, y1, x2, y2, cls, score]
            sc = float(row[6])
            if sc < self.score:
                continue
            x1, y1, x2, y2 = (row[1] - px) / r, (row[2] - py) / r, (row[3] - px) / r, (row[4] - py) / r
            out.append((float(x1), float(y1), float(x2), float(y2), sc, "plate"))
        return out

    def detect(self, img, mode="full", tile=640):
        dets = self._run(img)
        if mode == "tiles":
            h, w = img.shape[:2]
            for (x1, y1, x2, y2) in make_tiles(w, h, tile, 0.2):
                for d in self._run(img[y1:y2, x1:x2]):
                    dets.append((d[0] + x1, d[1] + y1, d[2] + x1, d[3] + y1, d[4], d[5]))
            dets = merge_dets(dets)
        return dets


# ---------------------------------------------------------------- drawing
COLORS = {"yunet": (0, 200, 255), "vision": (255, 120, 0), "yunet+vision": (0, 255, 0),
          "vhuman": (200, 0, 200), "plate": (0, 0, 255)}


def draw(img, dets, color=None, thick=2, label=True):
    for d in dets:
        c = color or COLORS.get(d[5], (255, 255, 255))
        p1 = (int(d[0]), int(d[1]))
        p2 = (int(d[2]), int(d[3]))
        cv2.rectangle(img, p1, p2, c, thick)
        if label:
            cv2.putText(img, f"{d[4]:.2f}", (p1[0], max(10, p1[1] - 3)), cv2.FONT_HERSHEY_SIMPLEX, 0.45, c, 1)
    return img


class Timer:
    def __init__(self):
        self.t = {}

    def add(self, k, dt):
        self.t.setdefault(k, []).append(dt)

    def mean_ms(self, k):
        v = self.t.get(k, [])
        return 1000 * float(np.mean(v)) if v else float("nan")


def now():
    return time.perf_counter()
