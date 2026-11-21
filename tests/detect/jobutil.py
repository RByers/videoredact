"""Test helper (WS-DETECT): turn a real clip into a minimal job directory (source + index.json) without the ingest
stage (WS-RENDER). Optionally trims to the first `seconds` with ffmpeg (stream copy is not frame exact, so the clip
is re-encoded with libx264 when trimming)."""
from __future__ import annotations

import shutil
import subprocess
from fractions import Fraction
from pathlib import Path

from videoredact.common.jobs import create_job
from videoredact.common.jsonio import atomic_write_json
from videoredact.common.paths import JobPaths, tool
from videoredact.common.video import display_size, ffprobe_json, stream_rotation
from videoredact.contracts.models import AudioInfo, IndexDoc, ProxyInfo, Settings


def build_index(src: Path) -> IndexDoc:
    import av
    j = ffprobe_json(src)
    vstream = next(s for s in j["streams"] if s.get("codec_type") == "video")
    rot = stream_rotation(vstream)
    with av.open(str(src)) as c:
        vs = c.streams.video[0]
        pts, keys, pix = [], [], None
        for i, fr in enumerate(c.decode(vs)):
            pts.append(int(fr.pts) if fr.pts is not None else i)
            if fr.key_frame:
                keys.append(i)
            pix = fr.format.name
        tb = vs.time_base
        rate = Fraction(vs.average_rate) if vs.average_rate else Fraction(30)
        cc = vs.codec_context
        sar = vs.sample_aspect_ratio or Fraction(1)
        sar_t = (sar.numerator, sar.denominator) if sar else (1, 1)
        w, h = display_size(cc.width, cc.height, sar_t, rot)
    return IndexDoc(n_frames=len(pts), time_base=(tb.numerator, tb.denominator), pts=pts, keyframes=keys or [0],
                    fps=(rate.numerator, rate.denominator), duration_s=len(pts) / float(rate), width=w, height=h,
                    coded_width=cc.width, coded_height=cc.height, rotation=rot, sar=sar_t, pix_fmt=pix or "yuv420p",
                    bit_depth=8, color={}, hdr=False, codec=cc.name, proxy=ProxyInfo(width=w, height=h, fps=(30, 1)),
                    audio=AudioInfo(present=False))


def job_from_clip(src: str | Path, work: Path, seconds: float | None = None, settings: Settings | None = None,
                  start: float = 0.0, job_id: str | None = None) -> JobPaths:
    src = Path(src)
    job = create_job(src, settings or Settings(), work=work, job_id=job_id)
    job.source_dir.mkdir(exist_ok=True)
    if seconds:
        dst = job.source_dir / "src.mp4"
        subprocess.run([tool("ffmpeg"), "-hide_banner", "-loglevel", "error", "-y", "-ss", str(start), "-i", str(src),
                        "-t", str(seconds), "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
                        "-pix_fmt", "yuv420p", str(dst)], check=True)
    else:
        dst = job.source_dir / f"src{src.suffix}"
        shutil.copyfile(src, dst)
    atomic_write_json(job.index, build_index(dst), indent=None)
    return job
