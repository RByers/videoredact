"""Container / metadata / byte-scan / audio checks of the output file (independent of the renderer: ffprobe, exiftool,
the ffmpeg CLI and raw bytes only). Details never contain source tag values (logs and reports are shareable)."""
from __future__ import annotations

import hashlib
import json
import mmap
import re
import subprocess
from fractions import Fraction
from pathlib import Path
from typing import Optional

import numpy as np

from ..common.paths import tool
from ..common.video import ffprobe_json

ALLOWED_FMT_TAGS = {"major_brand", "minor_version", "compatible_brands"}
ALLOWED_STREAM_TAGS = {"language": {"und"}, "handler_name": {"VideoHandler", "SoundHandler"}}
FORBIDDEN_EXIF = re.compile(r"GPS|Make|Model|Software|Author|Artist|Title|Comment|Location|Keys|Serial|Description|"
                            r"Encoder|Lens|UserData|Chapter|Thumbnail|Cover|Timecode|Rotation|Copyright|Album|"
                            r"Genre|Composer|Director|Producer", re.I)
OK_EXIF_LINE = re.compile(r"HandlerDescription\s*: (VideoHandler|SoundHandler)\s*$|Composite\]\s+Rotation\s*: 0\s*$")
ZERO_DATE = re.compile(r": (0000:00:00 00:00:00|1904:01:01 00:00:00)\s*$")
NEEDLES = [b"x264", b"x265", b"Lavf", b"Lavc", b"libx", b"\xa9xyz", b"com.apple", b"FFmpeg"]
GPS_RE = re.compile(rb"[+-]\d{1,3}\.\d{2,}[+-]\d{1,3}\.\d{2,}")
IGNORED_SRC_TAG_KEYS = {"major_brand", "minor_version", "compatible_brands", "encoder", "handler_name", "language",
                        "vendor_id", "timecode"}


def _video_stream(j: dict) -> Optional[dict]:
    for s in j.get("streams", []):
        if s.get("codec_type") == "video" and not (s.get("disposition") or {}).get("attached_pic"):
            return s
    return None


def has_hdr10_metadata(src: Path, src_probe: dict) -> bool:
    """HDR10 static metadata (mastering display / MaxCLL) in the source: container side data or in-band SEI of the first
    frame (what the renderer's SEI strip removes)."""
    v = _video_stream(src_probe) or {}
    txt = json.dumps(v.get("side_data_list", []))
    if "Mastering display" not in txt and "Content light" not in txt:
        try:
            txt = subprocess.run([tool("ffprobe"), "-v", "error", "-select_streams", str(v.get("index", 0)),
                                  "-show_frames", "-read_intervals", "%+#1", "-of", "json", str(src)],
                                 capture_output=True, text=True, timeout=60).stdout
        except (OSError, subprocess.TimeoutExpired):
            return False
    return "Mastering display" in txt or "Content light" in txt


def container_check(out: Path, src_probe: dict, plan_audio_mode: str, expect_dims: tuple[int, int] | None,
                    src: Optional[Path] = None) -> tuple[list[str], list[str], dict]:
    """(fails, warns, ffprobe json of the output). Whitelist: exactly 1 video (+ <= 1 AAC audio if the plan keeps
    audio), mp4/mov container, no other stream, no side data, chapters, programs, thumbnails."""
    fails: list[str] = []
    warns: list[str] = []
    j = ffprobe_json(out)
    vids = [s for s in j["streams"] if s["codec_type"] == "video"]
    auds = [s for s in j["streams"] if s["codec_type"] == "audio"]
    others = [s for s in j["streams"] if s["codec_type"] not in ("video", "audio")]
    if len(vids) != 1:
        fails.append(f"expected exactly 1 video stream, found {len(vids)}")
    for s in others:
        fails.append(f"non-whitelisted stream #{s['index']} type={s['codec_type']} codec={s.get('codec_name')}")
    for s in j["streams"]:
        if (s.get("disposition") or {}).get("attached_pic"):
            fails.append(f"attached_pic stream #{s['index']}")
        for k, v in (s.get("tags") or {}).items():
            if k not in ALLOWED_STREAM_TAGS or v not in ALLOWED_STREAM_TAGS[k]:
                fails.append(f"stream #{s['index']} tag '{k}' present")
        for sd in s.get("side_data_list", []) or []:
            fails.append(f"stream #{s['index']} side data: {sd.get('side_data_type')}")
        if s["codec_type"] == "video" and int(s.get("rotation", 0) or 0):
            fails.append("rotation tag present (must be baked into pixels)")
    if j.get("chapters"):
        fails.append(f"{len(j['chapters'])} chapters present")
    if j.get("programs"):
        fails.append("programs present")
    for k in (j["format"].get("tags") or {}):
        if k not in ALLOWED_FMT_TAGS:
            fails.append(f"format tag '{k}' present")
    if "mp4" not in j["format"].get("format_name", ""):
        fails.append("container is not mov/mp4")
    sv, ov = _video_stream(src_probe), (vids[0] if vids else None)
    if ov is not None and expect_dims is not None:
        if (int(ov["width"]), int(ov["height"])) != tuple(expect_dims):
            fails.append(f"output dimensions {ov['width']}x{ov['height']} != expected {expect_dims[0]}x{expect_dims[1]}")
    if ov is not None and sv is not None:
        for k in ("color_range", "color_space", "color_transfer", "color_primaries"):
            a, b = sv.get(k), ov.get(k)
            if a not in (None, "unknown") and a != b:
                warns.append(f"{k}: source {a} -> output {b}")
        if sv.get("pix_fmt") and ("10" in sv["pix_fmt"]) != ("10" in str(ov.get("pix_fmt"))):
            fails.append(f"bit depth changed: {sv.get('pix_fmt')} -> {ov.get('pix_fmt')}")
        if src is not None and has_hdr10_metadata(src, src_probe):
            warns.append("HDR10 static metadata (mastering display / MaxCLL) is not carried into the output")
    return fails, warns, j


def exiftool_check(out: Path) -> tuple[list[str], int]:
    fails: list[str] = []
    try:
        ex = subprocess.run([tool("exiftool"), "-a", "-G1", "-s", "-ee", str(out)], capture_output=True, text=True,
                            timeout=120).stdout
    except (FileNotFoundError, subprocess.TimeoutExpired) as e:
        return [f"exiftool unavailable: {e.__class__.__name__}"], 0
    lines = [l for l in ex.splitlines() if not l.startswith("[System]") and not l.startswith("[ExifTool]")]
    for l in lines:
        key = l.split(":")[0]
        if FORBIDDEN_EXIF.search(key) and not OK_EXIF_LINE.search(l):
            fails.append("exiftool tag: " + key.strip())
        if re.search(r"(Create|Modify)Date", key) and not ZERO_DATE.search(l):
            fails.append("exiftool date set: " + key.strip())
    return fails, len(lines)


def source_needles(src_probe: dict, names: list[str]) -> list[bytes]:
    vals: set[str] = set()
    tagsets = [src_probe.get("format", {}).get("tags", {})] + [s.get("tags", {}) for s in src_probe.get("streams", [])] \
        + [c.get("tags", {}) for c in src_probe.get("chapters", [])]
    for t in tagsets:
        for k, v in (t or {}).items():
            if len(str(v)) >= 5 and k.lower() not in IGNORED_SRC_TAG_KEYS:   # Matroska tags are upper case
                vals.add(str(v))
    for nm in names:
        if len(nm) >= 5:
            vals.add(nm)
    return [v.encode() for v in sorted(vals)]


def bytescan(out: Path, extra_needles: list[bytes]) -> list[str]:
    """Raw byte scan of the whole file. Reports only the *kind* of hit, never the matched source value."""
    fails: list[str] = []
    with open(out, "rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as mm:
        for nd in NEEDLES:
            if mm.find(nd) >= 0:
                fails.append(f"raw bytes contain encoder/vendor signature {nd.decode('latin-1')!r}")
        for i, nd in enumerate(extra_needles):
            if mm.find(nd) >= 0:
                fails.append(f"raw bytes contain a source-derived string (#{i}: tag value / file or volume name)")
        if GPS_RE.search(mm):
            fails.append("ISO6709-like GPS string in bytes")
    return fails


# ------------------------------------------------------------------------------------------------ audio
AR = 8000


def _audio_pcm(path: Path) -> tuple[np.ndarray, float]:
    """(mono float32 at 8 kHz, stream start relative to the file's video start in seconds) via the ffmpeg CLI."""
    j = ffprobe_json(path)
    a = next((s for s in j["streams"] if s["codec_type"] == "audio"), None)
    v = _video_stream(j)
    a_start = float(a.get("start_time") or 0.0) if a else 0.0
    v_start = float(v.get("start_time") or 0.0) if v else 0.0
    raw = subprocess.run([tool("ffmpeg"), "-v", "error", "-i", str(path), "-map", "0:a:0", "-ac", "1", "-ar", str(AR),
                          "-f", "f32le", "-"], capture_output=True, timeout=600).stdout
    return np.frombuffer(raw, dtype=np.float32), a_start - v_start


def _packet_hashes(path: Path, limit: int = 40) -> set[str]:
    import av
    hs: set[str] = set()
    with av.open(str(path)) as c:
        if not c.streams.audio:
            return hs
        for i, p in enumerate(c.demux(c.streams.audio[0])):
            if p.size:
                hs.add(hashlib.sha256(bytes(p)).hexdigest())
            if len(hs) >= limit:
                break
    return hs


def audio_check(src: Path, out: Path, src_probe: dict, out_probe: dict, mode: str,
                mute: list[tuple[float, float]]) -> tuple[list[str], list[str], dict]:
    """Audio policy: drop = no audio stream; keep = exactly one AAC stream that is a re-encode (no packet identical to
    the source), duration and level preserved outside the mute ranges, silence inside them (seconds relative to
    the first video frame)."""
    fails: list[str] = []
    warns: list[str] = []
    info: dict = {}
    s_aud = [s for s in src_probe["streams"] if s["codec_type"] == "audio"]
    o_aud = [s for s in out_probe["streams"] if s["codec_type"] == "audio"]
    if mode == "drop" or not s_aud:
        if o_aud:
            fails.append(f"{len(o_aud)} audio stream(s) present but the policy is "
                         f"{'drop' if mode == 'drop' else 'no source audio'}")
        return fails, warns, info
    if len(o_aud) != 1:
        return [f"expected exactly 1 audio stream, found {len(o_aud)}"], warns, info
    if o_aud[0].get("codec_name") != "aac":
        fails.append(f"audio codec is {o_aud[0].get('codec_name')}, expected aac (re-encode)")
    same = _packet_hashes(src) & _packet_hashes(out)
    if same:
        fails.append(f"{len(same)} audio packets are byte-identical to the source (stream copy)")
    try:
        sa, s_off = _audio_pcm(src)
        oa, o_off = _audio_pcm(out)
    except Exception as e:  # noqa: BLE001
        return fails + [f"audio decode failed: {e.__class__.__name__}"], warns, info
    s_dur, o_dur = len(sa) / AR, len(oa) / AR
    info.update(src_dur=round(s_dur, 3), out_dur=round(o_dur, 3))
    if abs(s_dur - o_dur) > 0.15:
        fails.append(f"audio duration {o_dur:.2f}s vs source {s_dur:.2f}s")
    if abs(s_off - o_off) > 0.1:
        warns.append(f"audio start moved by {o_off - s_off:+.3f}s relative to the video")
    # silence inside mute ranges, level preserved elsewhere
    t_o = o_off + np.arange(len(oa)) / AR
    t_s = s_off + np.arange(len(sa)) / AR
    in_mute_o = np.zeros(len(oa), bool)
    in_mute_s = np.zeros(len(sa), bool)
    for (a, b) in mute:
        lo, hi = a + 0.03, b - 0.03                # AAC edge guard; the renderer pads the range by 150 ms
        m = (t_o >= lo) & (t_o < hi)
        if m.any():
            pk = float(np.abs(oa[m]).max())
            if pk > 1e-3:
                fails.append(f"audio not silent in mute range {a:.2f}-{b:.2f}s (peak {pk:.4f})")
        in_mute_o |= (t_o >= a - 0.2) & (t_o < b + 0.2)
        in_mute_s |= (t_s >= a - 0.2) & (t_s < b + 0.2)
    so, oo = sa[~in_mute_s], oa[~in_mute_o]
    if len(so) and len(oo):
        rs, ro = float(np.sqrt((so ** 2).mean())), float(np.sqrt((oo ** 2).mean()))
        info.update(rms_src=round(rs, 5), rms_out=round(ro, 5))
        if rs > 1e-3 and not (0.5 < ro / rs < 2.0):
            fails.append(f"audio level changed outside mute ranges (RMS {rs:.4f} -> {ro:.4f})")
    return fails, warns, info
