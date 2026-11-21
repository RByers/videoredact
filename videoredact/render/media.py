"""Shared A/V building blocks of the WS-RENDER stream (render, ingest proxy, preview): plane extraction that keeps
the colour range, the single decode->rotate->paint function, encoder selection, SEI stripping and audio transcoding.

NOT imported by verify (verify is independent by contract)."""
from __future__ import annotations

import fractions
from dataclasses import dataclass
from typing import Optional, Sequence

import numpy as np

from ..common.paint import paint_planes
from ..common.video import display_box_to_planes, rotate_planes
from ..contracts.models import IndexDoc

PIX8, PIX10 = "yuv420p", "yuv420p10le"
AAC_RATES = (8000, 11025, 12000, 16000, 22050, 24000, 32000, 44100, 48000, 64000, 88200, 96000)
MUTE_PAD_S = 0.150          # ARCHITECTURE section 12: samples zeroed with a +-150 ms pad
LAYOUT_CHANNELS = {"mono": 1, "stereo": 2, "3.0": 3, "4.0": 4, "5.0": 5, "5.1": 6, "6.1": 7, "7.1": 8}


# ------------------------------------------------------------------------------------------------ planes
def _copy_plane(p, dt, bps) -> np.ndarray:
    return np.frombuffer(p, dtype=dt).reshape(p.height, p.line_size // bps)[:, :p.width].copy()


def source_planes(frame) -> tuple[list[np.ndarray], str, bool]:
    """VideoFrame -> ([Y, U, V] copies, "yuv420p" | "yuv420p10le", full_range).
    Unlike common.video.frame_planes this keeps full-range (yuvj420p) data untouched instead of range-converting it."""
    name = frame.format.name
    full = frame.color_range == 2 or name.startswith("yuvj")
    if name == "yuvj420p":
        fmt = PIX8                                           # identical memory layout, only the range flag differs
    elif name in (PIX8, PIX10):
        fmt = name
    else:
        bits = frame.format.components[0].bits
        fmt = PIX10 if bits > 8 else PIX8
        frame = frame.reformat(format=fmt)
    bps = 2 if "10" in fmt else 1
    dt = np.uint16 if bps == 2 else np.uint8
    return [_copy_plane(p, dt, bps) for p in frame.planes], fmt, bool(full)


def planes_frame(planes: Sequence[np.ndarray], fmt: str):
    from ..common.video import planes_to_frame
    return planes_to_frame(list(planes), fmt)


def paint_frame(frame, index: IndexDoc, boxes: Sequence[tuple], block_px: int):
    """THE per-frame pixel path of render AND preview_frame: decoded frame -> planes -> rotation baked -> paint.
    boxes = materialise_all() rows (display space). Returns (planes, fmt, full_range)."""
    planes, fmt, full = source_planes(frame)
    if index.rotation:
        planes = rotate_planes(planes, index.rotation)
    if boxes:
        H, W = planes[0].shape
        pb = []
        for b in boxes:
            x0, y0, x1, y1 = display_box_to_planes(b, index, W, H)
            if x1 > x0 and y1 > y0:
                pb.append((x0, y0, x1, y1, b[4]))
        paint_planes(planes, pb, block_px, 10 if fmt == PIX10 else 8, full)
    return planes, fmt, full


def colour_matrix(index: IndexDoc) -> str:
    sp = (index.color or {}).get("space") or ""
    if "2020" in sp:
        return "itu2020"
    if sp == "bt709" or (not sp and index.coded_height >= 720):
        return "itu709"
    return "itu601"


def planes_to_rgb(planes: Sequence[np.ndarray], fmt: str, matrix: str) -> np.ndarray:
    """Preview conversion (display only; never used for verification). Honours the colour matrix."""
    from av.video.reformatter import Colorspace as CS
    cs = {"itu709": CS.ITU709, "itu601": CS.ITU601, "itu2020": CS.BT2020}[matrix]
    return planes_frame(planes, fmt).reformat(format="rgb24", src_colorspace=cs).to_ndarray()


# ------------------------------------------------------------------------------------------------ encoders
@dataclass
class EncSpec:
    codec: str
    pix_fmt: str                    # what the encoder is fed
    options: dict[str, str]
    bit_rate: Optional[int] = None
    tenbit: bool = False
    sei_types: str = "6"


def target_bitrate(width: int, height: int, fps: float, src_bps: Optional[int]) -> int:
    """VideoToolbox is rate-controlled (PRV): ~0.2 bit/px, capped at 2x the source's own video bitrate."""
    want = 0.2 * width * height * max(fps, 1.0)
    if src_bps:
        want = min(want, max(2.0 * src_bps, 1.5e6))
    return int(min(max(want, 1.0e6), 60e6))


def choose_encoder(index: IndexDoc, quality: str, src_bitrate: Optional[int], use_vt: bool = True) -> EncSpec:
    # 10-bit only when the SOURCE is >8-bit: an 8-bit HLG/BT.2020 clip stays 8-bit (colour tags are carried over)
    tenbit = index.bit_depth > 8
    fps = index.fps[0] / max(1, index.fps[1])
    if quality == "archival" or not use_vt:
        if tenbit:
            return EncSpec("libx265", PIX10, {"crf": "18", "preset": "fast", "x265-params": "no-info=1:log-level=error",
                                              "flags": "+bitexact"}, tenbit=True, sei_types="39|40")
        return EncSpec("libx264", PIX8, {"crf": "18", "preset": "medium", "x264-params": "no-info=1",
                                         "flags": "+bitexact"}, sei_types="6")
    br = target_bitrate(index.width, index.height, fps, src_bitrate)
    if tenbit:
        return EncSpec("hevc_videotoolbox", "p010le", {"profile": "main10", "flags": "+bitexact"}, br, True, "39|40")
    return EncSpec("h264_videotoolbox", PIX8, {"flags": "+bitexact"}, br, False, "6")


def set_colour(ctx, tags: dict) -> None:
    """Copy the source colour tags (ints from the decoder context) to an encoder context (PRV)."""
    for attr in ("color_primaries", "color_trc", "colorspace", "color_range"):
        v = tags.get(attr)
        if v:
            try:
                setattr(ctx, attr, v)
            except Exception:  # noqa: BLE001
                pass


def sei_filter(stream, sei_types: str):
    import av
    return av.bitstream.BitStreamFilterContext(f"filter_units=remove_types={sei_types}", in_stream=stream)


# ------------------------------------------------------------------------------------------------ audio
def audio_layout(stream) -> tuple[str, int, int]:
    """(layout name, sample rate, channels) the AAC encoder is given: the source layout where AAC supports it
    (mono->stereo upmix costs -3 dB, PRV), the source rate when standard."""
    name = stream.layout.name if stream.layout is not None else "stereo"
    if name not in LAYOUT_CHANNELS:
        name = "stereo"
    rate = stream.rate if stream.rate in AAC_RATES else 48000
    return name, int(rate), LAYOUT_CHANNELS[name]


class AudioTranscoder:
    """Source audio stream 0 -> mute ranges zeroed -> AAC packets (never a packet copy).
    Mute ranges are seconds relative to the first video frame (the UI timeline); +-MUTE_PAD_S is applied.
    The stream must be created before the first mux() (PyAV segfaults otherwise, PRV)."""

    def __init__(self, path: str, out, video_start_s: float, mute: Sequence[tuple[float, float]],
                 rebase: bool = False):
        import av
        self.inp = av.open(path)
        self.a_in = self.inp.streams.audio[0]
        self.layout, self.rate, self.channels = audio_layout(self.a_in)
        self.out_stream = out.add_stream("aac", rate=self.rate, options={"flags": "+bitexact"})
        self.out_stream.layout = self.layout
        self.out_stream.bit_rate = 64000 * (1 if self.channels == 1 else max(2, self.channels))
        self.resampler = av.AudioResampler(format="fltp", layout=self.layout, rate=self.rate)
        self.mute = [(float(a) - MUTE_PAD_S, float(b) + MUTE_PAD_S) for a, b in mute]
        self.video_start = video_start_s
        self.rebase = rebase                     # proxy: output pts relative to the first video frame
        self.shift = int(round(video_start_s * self.rate)) if rebase else 0
        self.apts: Optional[int] = None
        self.t_decoded = -1.0
        self.it = self.inp.decode(self.a_in)
        self.out = out
        self.done = False

    def _process(self, fr) -> None:
        for rf in self.resampler.resample(fr):
            self._emit(rf.to_ndarray().copy(), fr)

    def _emit(self, arr: np.ndarray, fr=None) -> None:
        import av
        if self.apts is None:
            self.apts = int(round(float(fr.pts * fr.time_base) * self.rate)) if fr is not None and fr.pts is not None else 0
        n = arr.shape[1]
        if self.mute:
            t = (self.apts + np.arange(n)) / self.rate - self.video_start
            m = np.zeros(n, bool)
            for s, e in self.mute:
                m |= (t >= s) & (t < e)
            if m.any():
                arr[:, m] = 0
        out_pts = self.apts - self.shift
        self.apts += n
        self.t_decoded = self.apts / self.rate
        if out_pts < 0:                          # audio that starts before the first video frame (proxy only)
            if out_pts + n <= 0:
                return
            arr, out_pts = arr[:, -out_pts:], 0
        nf = av.AudioFrame.from_ndarray(np.ascontiguousarray(arr), format="fltp", layout=self.layout)
        nf.sample_rate = self.rate
        nf.pts = out_pts
        nf.time_base = fractions.Fraction(1, self.rate)
        for p in self.out_stream.encode(nf):
            self.out.mux(p)

    def pump(self, until_abs_s: float) -> None:
        """Decode/encode/mux source audio up to (about) the given absolute media time."""
        while not self.done and self.t_decoded < until_abs_s:
            try:
                fr = next(self.it)
            except StopIteration:
                self.done = True
                break
            self._process(fr)

    def finish(self) -> None:
        self.pump(float("inf"))
        for rf in self.resampler.resample(None):
            self._emit(rf.to_ndarray().copy())
        for p in self.out_stream.encode(None):
            self.out.mux(p)
        self.inp.close()
