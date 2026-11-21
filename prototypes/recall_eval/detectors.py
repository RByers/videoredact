"""Candidate detectors for the recall study. Each returns raw detections in full-image pixels.

Face detectors return list of (x1, y1, x2, y2, score).
Person/pose detectors return list of (x1, y1, x2, y2, score, kps) with kps = 17x3 COCO keypoints
(x, y, score) or None; `head_boxes()` turns them into head boxes at scoring time.

No NMS across tiles on purpose: for redaction the union of all boxes is what is drawn, and
greedy NMS can drop a large low-score box in favour of a tile-cut partial one.
"""
from __future__ import annotations

import os
import sys

import cv2
import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "detect_track"))
from common import MODELS, make_tiles  # noqa: E402  (reuse the first prototype's helpers)

RMODELS = "/Users/rbagent/code/videoredact/work/proto-recall/models"
OMM = f"{RMODELS}/openmmlab"


def ort_session(path, provider="coreml"):
    import onnxruntime as ort
    so = ort.SessionOptions()
    so.log_severity_level = 4
    provs = ([("CoreMLExecutionProvider", {"MLComputeUnits": "ALL"})] if provider == "coreml" else []) + [
        "CPUExecutionProvider"]
    return ort.InferenceSession(path, so, providers=provs)


def nms(boxes, scores, thr):
    if len(boxes) == 0:
        return []
    idx = cv2.dnn.NMSBoxes([[float(b[0]), float(b[1]), float(b[2] - b[0]), float(b[3] - b[1])] for b in boxes],
                           [float(s) for s in scores], 0.0, thr)
    return list(np.array(idx).reshape(-1))


def views(img, mode, tile=640):
    """Yield (crop, scale, ox, oy): the crop is fed to a detector, detections map back as d/scale + offset.
    mode: 'full' (whole image, model handles resize), 'tiles' (+native tiles), 'up2' (+2x-upscaled tile/2 tiles),
    'multi' (full + native tiles + 2x tiles)."""
    h, w = img.shape[:2]
    yield img, 1.0, 0, 0
    if mode in ("tiles", "multi"):
        for (x1, y1, x2, y2) in make_tiles(w, h, min(tile, w, h), 0.25):
            yield img[y1:y2, x1:x2], 1.0, x1, y1
    if mode in ("up2", "multi"):
        t = tile // 2
        for (x1, y1, x2, y2) in make_tiles(w, h, min(t, w, h), 0.25):
            yield cv2.resize(img[y1:y2, x1:x2], None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC), 2.0, x1, y1


def letterbox(img, size=640, center=False):
    h, w = img.shape[:2]
    r = min(size / h, size / w)
    nw, nh = int(round(w * r)), int(round(h * r))
    canvas = np.full((size, size, 3), 114, np.uint8)
    px, py = ((size - nw) // 2, (size - nh) // 2) if center else (0, 0)
    canvas[py:py + nh, px:px + nw] = cv2.resize(img, (nw, nh), interpolation=cv2.INTER_AREA if r < 1 else cv2.INTER_LINEAR)
    return canvas, r, px, py


# ------------------------------------------------------------------ YuNet (OpenCV, CPU)
class YuNetRaw:
    name = "yunet"

    def __init__(self, score=0.2, long_side=1280):
        self.det = cv2.FaceDetectorYN.create(f"{MODELS}/face_detection_yunet_2023mar.onnx", "", (320, 320), score, 0.3, 5000)
        self.size, self.long_side = None, long_side

    def _run(self, img):
        h, w = img.shape[:2]
        if self.size != (w, h):
            self.det.setInputSize((w, h))
            self.size = (w, h)
        _, f = self.det.detect(img)
        return [] if f is None else [(x, y, x + bw, y + bh, s) for x, y, bw, bh, s in f[:, [0, 1, 2, 3, 14]].tolist()]

    def detect(self, img, mode="full"):
        if mode == "small":  # whole image at long side 640 only: catches very large (close-up) faces
            r = min(1.0, 640 / max(img.shape[:2]))
            im = cv2.resize(img, None, fx=r, fy=r, interpolation=cv2.INTER_AREA)
            return [(b[0] / r, b[1] / r, b[2] / r, b[3] / r, b[4]) for b in self._run(im)]
        out = []
        for k, (crop, s, ox, oy) in enumerate(views(img, mode)):
            r = 1.0
            if k == 0 and max(crop.shape[:2]) > self.long_side:  # full view: cap long side like the video pipeline
                r = self.long_side / max(crop.shape[:2])
                crop = cv2.resize(crop, None, fx=r, fy=r, interpolation=cv2.INTER_AREA)
            out += [(ox + b[0] / s / r, oy + b[1] / s / r, ox + b[2] / s / r, oy + b[3] / s / r, b[4]) for b in self._run(crop)]
        return out


# ------------------------------------------------------------------ SCRFD (InsightFace, NON-COMMERCIAL weights)
class SCRFD:
    def __init__(self, path, provider="coreml", score=0.2):
        self.sess = ort_session(path, provider)
        self.inp = self.sess.get_inputs()[0].name
        self.score = score
        self.centers = {}

    def _run(self, img):
        canvas, r, px, py = letterbox(img, 640, center=False)
        blob = cv2.dnn.blobFromImage(canvas, 1.0 / 128, (640, 640), (127.5, 127.5, 127.5), swapRB=True)
        outs = self.sess.run(None, {self.inp: blob})
        boxes, scores = [], []
        for i, st in enumerate((8, 16, 32)):
            sc = outs[i].reshape(-1)
            bb = outs[i + 3].reshape(-1, 4) * st
            if st not in self.centers:
                n = 640 // st
                ac = np.stack(np.mgrid[:n, :n][::-1], axis=-1).astype(np.float32).reshape(-1, 2) * st
                self.centers[st] = np.repeat(ac, 2, axis=0)
            ac = self.centers[st]
            keep = sc >= self.score
            c, d = ac[keep], bb[keep]
            boxes.append(np.stack([c[:, 0] - d[:, 0], c[:, 1] - d[:, 1], c[:, 0] + d[:, 2], c[:, 1] + d[:, 3]], 1))
            scores.append(sc[keep])
        boxes, scores = np.concatenate(boxes), np.concatenate(scores)
        keep = nms(boxes, scores, 0.4)
        return [((b[0] - px) / r, (b[1] - py) / r, (b[2] - px) / r, (b[3] - py) / r, float(s))
                for b, s in zip(boxes[keep].tolist(), scores[keep].tolist())]

    def detect(self, img, mode="full"):
        out = []
        for crop, s, ox, oy in views(img, mode):
            out += [(ox + b[0] / s, oy + b[1] / s, ox + b[2] / s, oy + b[3] / s, b[4]) for b in self._run(crop)]
        return out


# ------------------------------------------------------------------ person detectors / pose (OpenMMLab, Apache-2.0)
class YOLOXPerson:
    """yolox_m human-art (rtmlib's default person detector). end2end ONNX with NMS inside."""

    def __init__(self, provider="coreml", score=0.1, path=f"{OMM}/yolox_m_8xb8-300e_humanart-c2c7a14a.onnx", size=640):
        self.sess = ort_session(path, provider)
        self.score, self.size = score, size

    def _run(self, img):
        canvas, r, _, _ = letterbox(img, self.size)
        x = canvas.transpose(2, 0, 1)[None].astype(np.float32)
        dets, labels = self.sess.run(None, {"input": x})
        out = []
        for d, l in zip(dets[0], labels[0]):
            if l == 0 and d[4] >= self.score:
                out.append((d[0] / r, d[1] / r, d[2] / r, d[3] / r, float(d[4]), None))
        return out

    def detect(self, img, mode="full"):
        out = []
        for crop, s, ox, oy in views(img, mode):
            out += [(ox + b[0] / s, oy + b[1] / s, ox + b[2] / s, oy + b[3] / s, b[4], None) for b in self._run(crop)]
        return out


class RTMPose:
    """Top-down RTMPose-m body7 256x192 on given person boxes -> 17 COCO keypoints."""

    def __init__(self, provider="coreml",
                 path=f"{OMM}/rtmpose-m_simcc-body7_pt-body7_420e-256x192-e48f03d0_20230504.onnx"):
        self.sess = ort_session(path, provider)
        self.mean = np.array([123.675, 116.28, 103.53], np.float32)
        self.std = np.array([58.395, 57.12, 57.375], np.float32)

    def __call__(self, img, boxes, batch=8):
        W, H = 192, 256
        crops, meta = [], []
        for b in boxes:
            cx, cy = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2
            bw, bh = (b[2] - b[0]) * 1.25, (b[3] - b[1]) * 1.25
            if bw > bh * W / H:
                bh = bw * H / W
            else:
                bw = bh * W / H
            sx = W / bw
            M = np.array([[sx, 0, W / 2 - cx * sx], [0, sx, H / 2 - cy * sx]], np.float32)
            c = cv2.warpAffine(img, M, (W, H), flags=cv2.INTER_LINEAR)
            crops.append(((c[:, :, ::-1].astype(np.float32) - self.mean) / self.std).transpose(2, 0, 1))
            meta.append((cx, cy, bw, bh))
        kps = []
        for i in range(0, len(crops), batch):
            sx_, sy_ = self.sess.run(None, {"input": np.stack(crops[i:i + batch])})
            xl, yl = sx_.argmax(-1) / 2.0, sy_.argmax(-1) / 2.0
            v = np.minimum(sx_.max(-1), sy_.max(-1))
            for j in range(len(xl)):
                cx, cy, bw, bh = meta[i + j]
                kps.append(np.stack([xl[j] / W * bw + cx - bw / 2, yl[j] / H * bh + cy - bh / 2, v[j]], -1))
        return kps


class RTMO:
    """One-stage multi-person pose (RTMO-m body7 640). Returns person boxes + 17 keypoints."""

    def __init__(self, provider="coreml", score=0.1, path=f"{OMM}/rtmo-m_16xb16-600e_body7-640x640-39e78cc4_20231211.onnx"):
        self.sess = ort_session(path, provider)
        self.score = score

    def _run(self, img):
        canvas, r, _, _ = letterbox(img, 640)
        x = canvas.transpose(2, 0, 1)[None].astype(np.float32)
        dets, kps = self.sess.run(None, {"input": x})
        dets, kps = dets[0], kps[0]
        keep = dets[:, 4] >= self.score
        dets, kps = dets[keep], kps[keep]
        k = nms(dets[:, :4], dets[:, 4], 0.65)
        out = []
        for i in k:
            d = dets[i]
            kp = kps[i].copy()
            kp[:, :2] /= r
            out.append((d[0] / r, d[1] / r, d[2] / r, d[3] / r, float(d[4]), kp))
        return out

    def detect(self, img, mode="full"):
        out = []
        for crop, s, ox, oy in views(img, mode):
            for b in self._run(crop):
                kp = b[5].copy()
                kp[:, 0] = kp[:, 0] / s + ox
                kp[:, 1] = kp[:, 1] / s + oy
                out.append((ox + b[0] / s, oy + b[1] / s, ox + b[2] / s, oy + b[3] / s, b[4], kp))
        return out


# ------------------------------------------------------------------ keypoints -> head box
def head_box(person, kthr=0.3, top_frac=0.3):
    """COCO kps (0 nose, 1-2 eyes, 3-4 ears, 5-6 shoulders) -> square head box, or None.
    Size = max(1.3 x head-keypoint span, 0.6 x shoulder width); centre = mean head keypoint, nudged up
    (eyes/nose sit below the head centre). Falls back to the top `top_frac` of the person box when
    no head keypoint is confident (top_frac=0 disables the fallback)."""
    x1, y1, x2, y2, s, kp = person[:6]
    pw = x2 - x1
    if kp is not None:
        kp = np.asarray(kp)
        head = kp[:5][kp[:5, 2] >= kthr]
        sh = kp[5:7][kp[5:7, 2] >= kthr]
        if len(head):
            span = max(np.ptp(head[:, 0]), np.ptp(head[:, 1])) if len(head) > 1 else 0
            size = 1.3 * span
            if len(sh) == 2:
                size = max(size, 0.6 * abs(sh[0, 0] - sh[1, 0]))
            size = max(size, 0.25 * pw, 4)
            size = min(size, max(pw, 1) * 1.2)
            cx, cy = head[:, 0].mean(), head[:, 1].mean() - 0.1 * size
            return (cx - size / 2, cy - size / 2, cx + size / 2, cy + size / 2, s)
    if top_frac <= 0:
        return None
    hh = min(y2 - y1, max(pw * 1.0, (y2 - y1) * top_frac))
    return (x1, y1, x2, y1 + hh, s)
