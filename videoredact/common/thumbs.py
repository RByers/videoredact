"""Object thumbnails: the cache key, the crop and the on-disk cache <job>/thumbs/, shared by the plan stage (which
writes every object's default thumbnail overnight: render.write_default_thumbs via pipeline.stages.plan) and the server (server/thumbs.py, which
reads them and makes the ones edits ask for later).

A thumbnail is a crop of one source frame. A random source frame is expensive (seek to the keyframe before it and
decode forward: ~1.5 s on 4K VP9 with 100-frame GOPs) while the next frame of a sequential decode is cheap
(~35 ms), so thumbnails are always made in sweeps over the wanted frames in increasing order. Key = (object id,
frame, box): an edited box is a new key, so a cached file is never stale."""
from __future__ import annotations

import hashlib
import os
import threading
from pathlib import Path

import numpy as np

from .paths import JobPaths

Key = tuple                      # (oid, n, (x0, y0, x1, y1))
MAX_SIDE = 128


def thumb_key(oid: str, n: int, box) -> Key:
    return (oid, int(n), tuple(round(float(v), 2) for v in box[:4]))


def default_key(obj) -> Key:
    """The objects list's thumbnail of a PlanObject (or its JSON dict): its middle key."""
    keys = obj["keys"] if isinstance(obj, dict) else obj.keys
    oid = obj["id"] if isinstance(obj, dict) else obj.id
    k = keys[len(keys) // 2]
    return thumb_key(oid, k[0], k[1:5])


def thumb_dir(job: JobPaths) -> Path:
    return job.root / "thumbs"


def thumb_file(job: JobPaths, key: Key) -> Path:
    return thumb_dir(job) / (hashlib.sha1(repr(key).encode()).hexdigest()[:24] + ".jpg")


def save_thumb(job: JobPaths, key: Key, data: bytes) -> None:
    """Atomic write; failures are ignored (the disk copy is only a cache)."""
    f = thumb_file(job, key)
    try:
        f.parent.mkdir(exist_ok=True)
        tmp = f.with_name(f"{f.stem}.{os.getpid()}.{threading.get_ident()}.part")
        tmp.write_bytes(data)
        os.replace(tmp, f)
    except OSError:
        pass


def crop_jpeg(img: np.ndarray, box) -> bytes:
    """JPEG of the box plus a 30 % margin, longest side <= 128, from an RGB display-space frame.
    ValueError if the box is outside the frame."""
    import cv2
    H, W = img.shape[:2]
    x0, y0, x1, y1 = box[:4]
    mx, my = max(4.0, 0.3 * (x1 - x0)), max(4.0, 0.3 * (y1 - y0))
    a, b = max(0, int(x0 - mx)), max(0, int(y0 - my))
    c, d = min(W, int(x1 + mx) + 1), min(H, int(y1 + my) + 1)
    if c - a < 2 or d - b < 2:
        raise ValueError("object box outside the frame")
    out = img[b:d, a:c]
    h0, w0 = out.shape[:2]
    if max(h0, w0) > MAX_SIDE:
        s = MAX_SIDE / max(h0, w0)
        out = cv2.resize(out, (max(1, round(w0 * s)), max(1, round(h0 * s))), interpolation=cv2.INTER_AREA)
    ok, buf = cv2.imencode(".jpg", cv2.cvtColor(np.ascontiguousarray(out), cv2.COLOR_RGB2BGR),
                           [cv2.IMWRITE_JPEG_QUALITY, 80])
    if not ok:
        raise ValueError("jpeg encode failed")
    return buf.tobytes()
