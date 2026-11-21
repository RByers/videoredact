"""Video I/O helpers shared by all stages (CONTRACTS.md §4).

Frame identity: n = 0-based index of frames emitted by PyAV's decoder for video stream 0 (presentation order,
default edit-list handling, no dropping). index.json pts[n] is the frame's pts in the stream time base.
Rotation convention (ffmpeg display matrix): rotation r in {0,90,180,270} = np.rot90(plane, r // 90)
(counter-clockwise), exactly what `ffmpeg -autorotate` shows (PRV-verified).
cv2 is NOT imported here (importing cv2 and av together prints duplicate-libavdevice objc warnings; harmless).
"""
from __future__ import annotations

import bisect
import json
import subprocess
from fractions import Fraction
from pathlib import Path
from typing import Iterator

import numpy as np

from ..contracts.models import FileProbe, IndexDoc
from .paths import tool
from .progress import IntegrityError

VIDEO_EXTS = {".mp4", ".mov", ".m4v", ".mkv", ".webm", ".avi", ".mts", ".m2ts", ".ts", ".ogv", ".3gp", ".mpg",
              ".mpeg", ".wmv", ".flv"}
SUPPORTED_PIX = ("yuv420p", "yuv420p10le")


def ffprobe_json(path: str | Path, *extra: str) -> dict:
    out = subprocess.check_output([tool("ffprobe"), "-v", "error", "-show_format", "-show_streams",
                                   "-show_chapters", "-show_programs", "-of", "json", *extra, str(path)])
    return json.loads(out)


def stream_rotation(stream: dict) -> int:
    for sd in stream.get("side_data_list", []) or []:
        if "rotation" in sd:
            return int(round(float(sd["rotation"]))) % 360
    tag = (stream.get("tags") or {}).get("rotate")
    return int(tag) % 360 if tag else 0


def _main_video(j: dict) -> dict | None:
    for s in j.get("streams", []):
        if s.get("codec_type") == "video" and not (s.get("disposition") or {}).get("attached_pic"):
            return s
    return None


def _ratio(s: str | None) -> Fraction:
    try:
        num, den = (s or "0/1").split("/")
        return Fraction(int(num), int(den)) if int(den) else Fraction(0)
    except (ValueError, ZeroDivisionError):
        return Fraction(0)


def display_size(coded_w: int, coded_h: int, sar: tuple[int, int], rotation: int) -> tuple[int, int]:
    """Display (w, h): SAR applied to width, rotation applied, both rounded to even."""
    w = coded_w * Fraction(sar[0], sar[1]) if sar[0] and sar[1] else Fraction(coded_w)
    w_i, h_i = int(round(w / 2)) * 2, coded_h + (coded_h & 1)
    return (h_i, w_i) if rotation in (90, 270) else (w_i, h_i)


def quick_probe(path: str | Path) -> FileProbe:
    """Container-level probe for the settings screen / ETA (no decoding; ~50 ms per file)."""
    p = Path(path)
    try:
        j = ffprobe_json(p)
    except (subprocess.CalledProcessError, FileNotFoundError, json.JSONDecodeError) as e:
        return FileProbe(path=str(p), ok=False, error=f"probe failed: {e.__class__.__name__}")
    v = _main_video(j)
    if v is None:
        return FileProbe(path=str(p), ok=False, error="no video stream", size=p.stat().st_size)
    fps = _ratio(v.get("avg_frame_rate")) or _ratio(v.get("r_frame_rate"))
    dur = float(v.get("duration") or j.get("format", {}).get("duration") or 0.0)
    nb = int(v.get("nb_frames") or 0) or int(round(dur * float(fps)))
    sar = _ratio(v.get("sample_aspect_ratio")) or Fraction(1)
    rot = stream_rotation(v)
    w, h = display_size(int(v.get("width") or 0), int(v.get("height") or 0), (sar.numerator, sar.denominator), rot)
    return FileProbe(path=str(p), ok=True, size=p.stat().st_size, duration_s=dur, fps=float(fps), n_frames=nb,
                     width=w, height=h, rotation=rot, codec=v.get("codec_name"),
                     has_audio=any(s.get("codec_type") == "audio" for s in j.get("streams", [])))


def open_video(path: str | Path):
    import av
    c = av.open(str(path))
    vs = c.streams.video[0]
    vs.thread_type = "AUTO"
    return c, vs


def iter_frames(path: str | Path) -> Iterator[tuple[int, "object"]]:
    """Yield (n, av.VideoFrame) for every decoded frame of video stream 0."""
    c, vs = open_video(path)
    try:
        for n, fr in enumerate(c.decode(vs)):
            yield n, fr
    finally:
        c.close()


def frame_planes(frame) -> tuple[list[np.ndarray], str, bool]:
    """VideoFrame -> ([Y, U, V] numpy copies, fmt in SUPPORTED_PIX, full_range). Other formats are converted."""
    full = frame.color_range == 2 or frame.format.name.startswith("yuvj")
    if frame.format.name not in SUPPORTED_PIX:
        bits = frame.format.components[0].bits
        frame = frame.reformat(format="yuv420p10le" if bits > 8 else "yuv420p")
    fmt = frame.format.name
    bps = 2 if "10" in fmt else 1
    dt = np.uint16 if bps == 2 else np.uint8
    planes = [np.frombuffer(p, dtype=dt).reshape(p.height, p.line_size // bps)[:, :p.width].copy()
              for p in frame.planes]
    return planes, fmt, full


def planes_to_frame(planes: list[np.ndarray], fmt: str):
    import av
    h, w = planes[0].shape
    nf = av.VideoFrame(w, h, fmt)
    bps = 2 if "10" in fmt else 1
    dt = np.uint16 if bps == 2 else np.uint8
    for p, a in zip(nf.planes, planes):
        dst = np.frombuffer(p, dtype=dt).reshape(p.height, p.line_size // bps)
        dst[:a.shape[0], :a.shape[1]] = a
    return nf


def rotate_planes(planes: list[np.ndarray], rotation: int) -> list[np.ndarray]:
    k = (rotation // 90) % 4
    return [np.ascontiguousarray(np.rot90(p, k)) for p in planes] if k else planes


def planes_to_rgb(planes: list[np.ndarray], fmt: str) -> np.ndarray:
    """Preview conversion (BT.601 matrix via swscale; previews only, never verification)."""
    return planes_to_frame(planes, fmt).reformat(format="rgb24").to_ndarray()


def to_display_bgr(frame, index: IndexDoc) -> np.ndarray:
    """Decoded frame -> display-space BGR uint8 (SAR-corrected, rotated) for detectors / trackers."""
    r = index.rotation
    pw, ph = (index.width, index.height) if r in (0, 180) else (index.height, index.width)
    arr = frame.reformat(width=pw, height=ph, format="bgr24").to_ndarray()
    k = (r // 90) % 4
    return np.ascontiguousarray(np.rot90(arr, k)) if k else arr


def display_box_to_planes(box, index: IndexDoc, plane_w: int, plane_h: int) -> tuple[int, int, int, int]:
    """Map a display-space box onto rotated luma planes of size (plane_w, plane_h) (differs only for
    non-square SAR), rounding outward to even and clipping."""
    sx, sy = plane_w / index.width, plane_h / index.height
    x0, y0, x1, y1 = box[0] * sx, box[1] * sy, box[2] * sx, box[3] * sy
    x0, y0 = int(np.floor(x0 / 2)) * 2, int(np.floor(y0 / 2)) * 2
    x1, y1 = int(np.ceil(x1 / 2)) * 2, int(np.ceil(y1 / 2)) * 2
    return max(0, x0), max(0, y0), min(plane_w, x1), min(plane_h, y1)


class FrameReader:
    """Random access to source frame n via index.json (seek to keyframe <= n, decode forward, match pts).
    Sequential get(n), get(n+1)... does not re-seek. Raises IntegrityError if n cannot be reached exactly."""

    def __init__(self, path: str | Path, index: IndexDoc):
        self.c, self.vs = open_video(path)
        self.index = index
        self.n_of = {p: i for i, p in enumerate(index.pts)}
        self.keys = sorted(index.keyframes) or [0]
        self.it, self.next_n = None, None

    def close(self) -> None:
        self.c.close()

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()

    def get(self, n: int):
        if not 0 <= n < self.index.n_frames:
            raise IndexError(n)
        if self.it is None or self.next_n is None or n < self.next_n or n - self.next_n > 120:
            k = self.keys[max(0, bisect.bisect_right(self.keys, n) - 1)]
            self.c.seek(self.index.pts[k], stream=self.vs, backward=True, any_frame=False)
            self.it, self.next_n = self.c.decode(self.vs), None
        for fr in self.it:
            m = self.n_of.get(fr.pts)
            if m is None:
                continue
            self.next_n = m + 1
            if m == n:
                return fr
            if m > n:
                break
        self.it = None
        raise IntegrityError(f"frame {n} not reachable by seeking (index/pts mismatch)")
