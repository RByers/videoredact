"""Ingest: copy + hash, ffprobe, frame index <-> pts, browser proxy, refusals, resume, cancel."""
from __future__ import annotations

import json
import shutil
import subprocess
import threading
from fractions import Fraction
from pathlib import Path

import pytest

import inputs
from videoredact.common.jsonio import read_json, read_model, sha256_file
from videoredact.common.paths import tool
from videoredact.common.progress import Cancelled, IntegrityError, StageError, UnsupportedInput
from videoredact.common.video import FrameReader, frame_planes
from videoredact.contracts import validate_file
from videoredact.contracts.models import IndexDoc, Settings
from videoredact.ingest import ingest


def _ffprobe_pts(path: Path) -> list[Fraction]:
    j = json.loads(subprocess.check_output([tool("ffprobe"), "-v", "error", "-select_streams", "v:0", "-show_entries",
                                            "frame=pts:stream=time_base", "-of", "json", str(path)]))
    tb = Fraction(j["streams"][0]["time_base"])
    return [int(f["pts"]) * tb for f in j["frames"]]


def _proxy_facts(path: Path) -> dict:
    j = json.loads(subprocess.check_output([tool("ffprobe"), "-v", "error", "-show_streams", "-show_entries",
                                            "frame=key_frame,pts", "-of", "json", str(path)]))
    v = next(s for s in j["streams"] if s["codec_type"] == "video")
    return {"w": v["width"], "h": v["height"], "n": len(j["frames"]) if "frames" in j else None, "v": v,
            "streams": [s["codec_type"] for s in j["streams"]],
            "keys": [i for i, f in enumerate(j.get("frames", [])) if f.get("key_frame") == 1]}


def _proxy_keys(path: Path) -> tuple[int, list[int]]:
    out = subprocess.check_output([tool("ffprobe"), "-v", "error", "-select_streams", "v:0", "-show_entries",
                                   "frame=key_frame", "-of", "csv=p=0", str(path)], text=True).split()
    keys = [i for i, l in enumerate(out) if l.startswith("1")]
    return len(out), keys


def test_ingest_rotated_clip(builder, clips):
    job = builder.build("rot90", render=False)
    ix = read_model(job.index, IndexDoc)
    assert (ix.rotation, ix.width, ix.height, ix.coded_width, ix.coded_height) == (90, 360, 640, 640, 360)
    pts = _ffprobe_pts(job.source())
    assert ix.n_frames == len(pts) == 60
    tb = Fraction(*ix.time_base)
    assert [p * tb for p in ix.pts] == pts
    assert ix.audio.present and ix.audio.codec == "aac" and ix.proxy.fps == (30, 1)
    # working copy: byte-identical, read-only, hash recorded
    assert sha256_file(job.source()) == sha256_file(clips["rot90"])
    assert (job.source().stat().st_mode & 0o222) == 0
    assert read_json(job.source_dir / "ingest.json")["sha256"] == sha256_file(clips["rot90"])
    assert validate_file(job.index) is not None and job.probe.exists()
    # proxy: one proxy frame per source frame, rotation baked (portrait), short GOP, AAC audio
    n, keys = _proxy_keys(job.proxy)
    assert n == ix.n_frames
    f = _proxy_facts(job.proxy)
    assert (f["w"], f["h"]) == (ix.proxy.width, ix.proxy.height) == (360, 640)
    assert f["streams"] == ["video", "audio"] and f["v"]["codec_name"] == "h264"
    assert max(b - a for a, b in zip(keys, keys[1:] + [n])) <= 12
    assert not (f["v"].get("side_data_list"))
    assert job.proxy.stat().st_size > 10_000


def test_ingest_vfr_and_offset_indexes(builder):
    vfr = builder.build("vfr", render=False)
    ix = read_model(vfr.index, IndexDoc)
    d = {b - a for a, b in zip(ix.pts, ix.pts[1:])}
    assert len(d) > 5                                         # truly variable frame rate
    assert _proxy_keys(vfr.proxy)[0] == ix.n_frames          # still one proxy frame per source frame (CFR proxy)
    off = builder.build("bframes", render=False)
    ixo = read_model(off.index, IndexDoc)
    assert float(ixo.pts[0] * Fraction(*ixo.time_base)) == pytest.approx(2.5, abs=0.001)
    with FrameReader(off.source(), ixo) as r:                  # B-frames + offset: random access still exact
        for n in (45, 3, 59, 0, 30):
            fr = r.get(n)
            assert fr.pts == ixo.pts[n]
    assert frame_planes is not None


def test_ingest_hevc10_facts(builder):
    job = builder.build("hevc10", render=False)
    ix = read_model(job.index, IndexDoc)
    assert (ix.bit_depth, ix.hdr, ix.pix_fmt, ix.codec) == (10, True, "yuv420p10le", "hevc")
    assert (ix.width, ix.height) == (640, 360)                # decoded size, not the codec-aligned 368
    assert ix.color["trc"] == "smpte2084"
    f = _proxy_facts(job.proxy)
    assert f["v"]["pix_fmt"] == "yuv420p"                     # proxy is always 8-bit SDR for the browser


def test_ingest_sar_display_size(builder):
    ix = read_model(builder.build("sar", render=False).index, IndexDoc)
    assert (ix.width, ix.height, ix.sar) == (854, 360, (4, 3))


def test_ingest_refuses_flip_and_two_video_streams(builder, clips, tmp_path):
    job = inputs.new_job(builder.work(), _mirrored(clips, tmp_path))
    with pytest.raises(UnsupportedInput, match="mirror|flip"):
        ingest(job, Settings())
    two = tmp_path / "two.mkv"
    inputs.ff("-i", str(clips["base"]), "-i", str(clips["base"]), "-map", "0:v", "-map", "1:v", "-c:v", "libx264",
              "-an", str(two))
    job2 = inputs.new_job(builder.work(), two)
    with pytest.raises(UnsupportedInput, match="video streams"):
        ingest(job2, Settings())


def _mirrored(clips, tmp_path) -> Path:
    """mp4 whose tkhd matrix mirrors horizontally (a = -1.0): a flip, which the pipeline must refuse."""
    import struct
    out = tmp_path / "mirror.mp4"
    b = bytearray(clips["base"].read_bytes())
    for i in range(len(b) - 4):                               # first tkhd = the video track
        if b[i:i + 4] == b"tkhd":
            m = i + 4 + (40 if b[i + 4] == 0 else 52)
            struct.pack_into(">i", b, m, -0x10000)
            break
    out.write_bytes(bytes(b))
    return out


def test_ingest_odd_rotation_refused(builder, clips, tmp_path):
    out = tmp_path / "rot45.mp4"
    inputs.ff("-display_rotation", "45", "-i", str(clips["base"]), "-c", "copy", str(out))     # not a multiple of 90
    with pytest.raises(UnsupportedInput, match="multiple of 90"):
        ingest(inputs.new_job(builder.work(), out), Settings())


def test_ingest_free_space_check(builder, clips, monkeypatch):
    import shutil as sh
    job = inputs.new_job(builder.work(), clips["base"])
    real = sh.disk_usage
    monkeypatch.setattr(sh, "disk_usage", lambda p: type(real(p))(100, 99, 1_000))
    with pytest.raises(StageError, match="free space"):
        ingest(job, Settings())
    assert not list(job.source_dir.glob("src.*"))


def test_ingest_missing_source(builder, clips, tmp_path):
    src = tmp_path / "gone.mp4"
    shutil.copy(clips["base"], src)
    job = inputs.new_job(builder.work(), src)
    src.unlink()
    with pytest.raises(StageError, match="source not found"):
        ingest(job, Settings())


def test_ingest_resumes_partial_copy_and_is_idempotent(builder, clips, tmp_path):
    src = tmp_path / "clip.mp4"
    shutil.copy(clips["base"], src)
    job = inputs.new_job(builder.work(), src)
    job.source_dir.mkdir(parents=True)
    data = src.read_bytes()
    (job.source_dir / "src.mp4.part").write_bytes(data[: len(data) // 2])      # crashed half way
    res = ingest(job, Settings())
    assert res.stats["sha256"] == sha256_file(src) and not list(job.source_dir.glob("*.part"))
    again = ingest(job, Settings())                                             # finished ingest is reused
    assert again.stats["sha256"] == res.stats["sha256"]
    # a corrupt partial (wrong prefix) is detected and the copy restarts: the result is still byte-identical
    job2 = inputs.new_job(builder.work(), src)
    job2.source_dir.mkdir(parents=True)
    bad = bytearray(data[: len(data) // 2])
    bad[100] ^= 0xFF
    (job2.source_dir / "src.mp4.part").write_bytes(bytes(bad))
    assert ingest(job2, Settings()).stats["sha256"] == sha256_file(src)
    assert sha256_file(job2.source()) == sha256_file(src)


def test_ingest_cancel_leaves_no_final_outputs(builder, clips):
    job = inputs.new_job(builder.work(), clips["base"])
    ev = threading.Event()
    ev.set()
    with pytest.raises(Cancelled):
        ingest(job, Settings(), cancel=ev)
    assert not job.index.exists() and not job.proxy.exists() and not (job.source_dir / "src.mp4").exists()
    # cancel during the decode pass
    job2 = inputs.new_job(builder.work(), clips["base"])
    calls = {"n": 0}

    class LateCancel:
        def is_set(self):
            calls["n"] += 1
            return calls["n"] > 12
    with pytest.raises(Cancelled):
        ingest(job2, Settings(), cancel=LateCancel())
    assert not job2.index.exists() and not job2.proxy.exists()


def test_ingest_progress_reports_monotonic(builder, clips):
    job = inputs.new_job(builder.work(), clips["base"])
    seen = []
    ingest(job, Settings(), progress=lambda d, t, m="": seen.append(d / t))
    assert seen[-1] == 1.0 and all(b >= a - 1e-9 for a, b in zip(seen, seen[1:]))
