"""Nasty-input generator (port of prototypes/render_verify/make_inputs.sh, synthetic lavfi sources so no sample
clip is needed) and job/plan helpers for the WS-RENDER tests. 640x360, 2-3 s per clip: fast enough for the default
suite. Every clip carries a sine audio track (except the VFR one)."""
from __future__ import annotations

import subprocess
from pathlib import Path

from videoredact.common import presets
from videoredact.common.jobs import create_job
from videoredact.common.jsonio import atomic_write_json
from videoredact.common.paths import JobPaths, tool
from videoredact.common.plan import empty_plan
from videoredact.contracts.models import IndexDoc, Settings

W, H = 640, 360
Q = ["-hide_banner", "-loglevel", "error", "-y"]
VSRC = f"testsrc2=size={W}x{H}:rate=30"


def ff(*args: str) -> None:
    subprocess.run([tool("ffmpeg"), *Q, *args], check=True)


def _sine(freq: int, t: float) -> list[str]:
    return ["-f", "lavfi", "-t", str(t), "-i", f"sine=frequency={freq}:sample_rate=44100"]


def make_base(d: Path, t: float = 2.0) -> Path:
    p = d / "base.mp4"
    ff("-f", "lavfi", "-t", str(t), "-i", VSRC, *_sine(440, t), "-c:v", "libx264", "-crf", "18", "-pix_fmt", "yuv420p",
       "-c:a", "aac", "-shortest", str(p))
    return p


def make_inputs(d: Path, which: set[str] | None = None) -> dict[str, Path]:
    """name -> path. which=None builds all."""
    d.mkdir(parents=True, exist_ok=True)
    out: dict[str, Path] = {}

    def want(k):
        return which is None or k in which

    base = make_base(d)
    out["base"] = base
    if want("rot90"):          # display matrix rotation 90 (portrait phone clip) + AAC
        ff("-display_rotation", "90", "-i", str(base), "-c", "copy", str(d / "rot90.mp4"))
        out["rot90"] = d / "rot90.mp4"
    if want("rot270"):
        ff("-display_rotation", "270", "-i", str(base), "-c", "copy", str(d / "rot270.mp4"))
        out["rot270"] = d / "rot270.mp4"
    if want("vfr"):            # truly VFR: random drops keep the gappy pts, plus sub-frame jitter
        ff("-f", "lavfi", "-t", "3", "-i", VSRC, "-vf",
           "select='lt(mod(n,30),12)+gt(random(1),0.6)',settb=1/90000,setpts=PTS+0.004*sin(N*1.7)/TB", "-fps_mode", "passthrough",
           "-enc_time_base", "1/90000", "-c:v", "libx264", "-crf", "20", "-an", str(d / "vfr.mp4"))
        out["vfr"] = d / "vfr.mp4"
    if want("hevc10"):         # HEVC Main10 bt2020 / PQ in MOV
        ff("-f", "lavfi", "-t", "2", "-i", VSRC, *_sine(500, 2), "-vf",
           "format=yuv420p10le,setparams=color_primaries=bt2020:color_trc=smpte2084:colorspace=bt2020nc",
           "-c:v", "libx265", "-crf", "22", "-preset", "ultrafast", "-tag:v", "hvc1", "-x265-params", "log-level=error",
           "-c:a", "aac", "-shortest", str(d / "hevc10.mov"))
        out["hevc10"] = d / "hevc10.mov"
    if want("hlg8"):           # 8-bit h264 yuv420p tagged HLG / BT.2020 (audit: used to be forced to Main10)
        ff("-i", str(base), "-vf", "setparams=color_primaries=bt2020:color_trc=arib-std-b67:colorspace=bt2020nc",
           "-c:v", "libx264", "-crf", "18", "-pix_fmt", "yuv420p", "-color_trc", "arib-std-b67",
           "-color_primaries", "bt2020", "-colorspace", "bt2020nc", "-c:a", "copy", str(d / "hlg8.mp4"))
        out["hlg8"] = d / "hlg8.mp4"
    if want("meta"):           # metadata kitchen sink: location, make/model, title/artist, chapter, subtitle, 2nd audio,
        (d / "ch.txt").write_text(";FFMETADATA1\n[CHAPTER]\nTIMEBASE=1/1000\nSTART=0\nEND=2000\ntitle=Secret chapter\n")
        (d / "s.srt").write_text("1\n00:00:00,000 --> 00:00:02,000\nJohn Doe lives at 12 Main St\n")
        ff("-i", str(base), "-frames:v", "1", str(d / "cover.jpg"))
        ff("-i", str(base), "-i", str(d / "cover.jpg"), "-i", str(d / "s.srt"), "-i", str(d / "ch.txt"),
           *_sine(300, 2), "-map", "0:v", "-map", "0:a", "-map", "4:a", "-map", "2:s", "-map", "1:v",
           "-c:v", "libx264", "-crf", "22", "-c:a", "aac", "-c:s", "mov_text", "-c:v:1", "mjpeg",
           "-disposition:v:1", "attached_pic", "-map_metadata", "3", "-timecode", "01:02:03:04",
           "-metadata", "location=+37.7749-122.4194/", "-metadata", "location-eng=+37.7749-122.4194/",
           "-metadata", "com.apple.quicktime.make=Apple", "-metadata", "com.apple.quicktime.model=iPhone 15 Pro",
           "-metadata", "creation_time=2023-05-17T14:03:22Z", "-metadata", "title=Evidence of John Doe",
           "-metadata", "artist=Officer Smith", "-metadata", "comment=serial ABC123",
           "-metadata:s:v:0", "handler_name=SecretHandler", "-movflags", "+use_metadata_tags",
           str(d / "kitchen_sink.mp4"))
        out["meta"] = d / "kitchen_sink.mp4"
    if want("bframes"):        # B-frames and a 2.5 s start offset (edit list)
        ff("-f", "lavfi", "-t", "2", "-i", VSRC, *_sine(600, 2), "-c:v", "libx264", "-bf", "3", "-b_strategy", "2",
           "-crf", "20", "-output_ts_offset", "2.5", "-c:a", "aac", "-shortest", str(d / "bframes_offset.mp4"))
        out["bframes"] = d / "bframes_offset.mp4"
    if want("hdr10"):          # HDR10 with mastering-display + MaxCLL static metadata (not carried: verify must WARN)
        ff("-f", "lavfi", "-t", "2", "-i", VSRC, "-vf",
           "format=yuv420p10le,setparams=color_primaries=bt2020:color_trc=smpte2084:colorspace=bt2020nc",
           "-c:v", "libx265", "-crf", "22", "-preset", "ultrafast", "-tag:v", "hvc1", "-an",
           "-x265-params", "log-level=error:hdr10=1:repeat-headers=1:colorprim=bt2020:transfer=smpte2084:colormatrix=bt2020nc:"
           "master-display=G(13250,34500)B(7500,3000)R(34000,16000)WP(15635,16450)L(10000000,1):max-cll=1000,400",
           str(d / "hdr10.mp4"))
        out["hdr10"] = d / "hdr10.mp4"
    if want("fullrange"):      # full-range (yuvj420p style) 8-bit
        ff("-f", "lavfi", "-t", "2", "-i", VSRC, "-vf", "scale=out_range=full,format=yuvj420p", "-c:v", "libx264",
           "-crf", "18", "-color_range", "pc", "-an", str(d / "fullrange.mp4"))
        out["fullrange"] = d / "fullrange.mp4"
    if want("sar"):            # anamorphic 4:3 pixels on a 640x360 frame
        ff("-f", "lavfi", "-t", "2", "-i", VSRC, "-vf", "setsar=4/3", "-c:v", "libx264", "-crf", "18", "-an",
           str(d / "sar.mp4"))
        out["sar"] = d / "sar.mp4"
    if want("flip"):           # mirrored display matrix -> must be refused
        ff("-i", str(base), "-vf", "hflip", "-c:v", "libx264", "-crf", "20", "-an", str(d / "_flipped.mp4"))
        out["flip"] = d / "_flipped.mp4"
    return out


def new_job(work: Path, src: Path, settings: Settings | None = None, job_id: str | None = None) -> JobPaths:
    work = Path(work)
    (work / "jobs").mkdir(parents=True, exist_ok=True)
    (work / "batches").mkdir(exist_ok=True)
    return create_job(src, settings or Settings(), work=work, job_id=job_id)


def box_obj(oid: str, key_boxes: dict[int, tuple], cls: str = "region", style: str | None = None, follow: str = "none",
            span: tuple[int, int] | None = None) -> dict:
    keys = [[int(n), float(b[0]), float(b[1]), float(b[2]), float(b[3]), "manual", 0.0] for n, b in sorted(key_boxes.items())]
    return {"id": oid, "cls": cls, "origin": "manual", "enabled": True, "style": style, "keys": keys,
            "span": list(span) if span else None, "follow": follow, "flags": [], "label": "", "track": None}


def write_plan(job: JobPaths, index: IndexDoc, objects: list[dict], settings: Settings | None = None,
               audio: dict | None = None, style: str | None = None) -> dict:
    s = settings or Settings()
    plan = empty_plan(index.width, index.height, index.n_frames, index.fps, s)
    plan["objects"] = objects
    if audio is not None:
        plan["audio"] = audio
    if style:
        plan["render"]["style"] = style
    atomic_write_json(job.plan, plan)
    return plan


def default_objects(index: IndexDoc) -> list[dict]:
    """Two moving regions (pixelate default style) + a static solid one: exercises both styles on any clip."""
    w, h, n = index.width, index.height, index.n_frames
    a = (w * 0.10, h * 0.12, w * 0.10 + 90, h * 0.12 + 100)
    b = (w * 0.55, h * 0.45, w * 0.55 + 80, h * 0.45 + 80)
    a2 = (a[0] + 60, a[1] + 40, a[2] + 60, a[3] + 40)
    return [box_obj("m1", {0: a, n - 1: a2}, span=(0, n - 1)),
            box_obj("m2", {n // 4: b}, style="solid", span=(n // 4, n - 1)),
            box_obj("m3", {0: (w * 0.7, 6, w * 0.7 + 40, 34)}, span=(0, n // 2))]
