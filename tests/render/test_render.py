"""Renderer: preview == encoder input (bit-exact), lossless round trip, determinism, hygiene, rotation / VFR / HDR /
B-frame offset / audio policy, cancel, caching, plan mismatch."""
from __future__ import annotations

import json
import subprocess
import threading
from fractions import Fraction

import numpy as np
import pytest

import inputs
from videoredact import render as R
from videoredact.common.jsonio import read_json, read_model, sha256_file
from videoredact.common.paths import tool
from videoredact.common.progress import Cancelled, IntegrityError
from videoredact.common.video import iter_frames
from videoredact.contracts.models import IndexDoc, RenderMeta, Settings
from videoredact.render import media, preview_frame, render


def _probe(path):
    return json.loads(subprocess.check_output([tool("ffprobe"), "-v", "error", "-show_format", "-show_streams",
                                               "-show_chapters", "-of", "json", str(path)]))


def _decode_planes(path):
    out = []
    for n, fr in iter_frames(path):
        pl, fmt, full = media.source_planes(fr)
        out.append((pl, fmt))
    return out


def test_preview_is_bit_exact_with_encoder_input(builder):
    job = builder.build("rot90", render=False)
    taps = {}
    R._TAP = lambda n, planes, fmt: taps.__setitem__(n, ([p.copy() for p in planes], fmt))
    try:
        render(job, Settings(), force=True)
    finally:
        R._TAP = None
    ix = read_model(job.index, IndexDoc)
    assert len(taps) == ix.n_frames
    for n in (0, 7, 30, 31, 59):
        planes, fmt = R.preview_planes(job, n)
        assert fmt == taps[n][1]
        for a, b in zip(planes, taps[n][0]):
            assert a.dtype == b.dtype and np.array_equal(a, b), f"frame {n}"
        rgb = preview_frame(job, n, "final")
        assert rgb.shape == (640, 360, 3) and rgb.dtype == np.uint8
        assert np.array_equal(rgb, media.planes_to_rgb(taps[n][0], fmt, media.colour_matrix(ix)))
    # source mode is unredacted: identical outside the boxes, different inside
    src, fin = preview_frame(job, 10, "source"), preview_frame(job, 10, "final")
    assert not np.array_equal(src, fin)
    assert np.array_equal(src[-40:, -40:], fin[-40:, -40:])
    with pytest.raises(ValueError):
        preview_frame(job, 0, "bogus")


def test_lossless_encode_equals_preview_planes(builder, monkeypatch):
    """With a lossless encoder the decoded output equals the planes handed to the encoder, i.e. the preview."""
    job = builder.clone(builder.build("bframes", render=False))
    real = media.choose_encoder

    def lossless(index, quality, br, use_vt=True):
        s = real(index, "archival", br, False)
        s.options["crf"] = "0"
        return s
    monkeypatch.setattr(media, "choose_encoder", lossless)
    render(job, Settings(quality="archival"), force=True)
    out = _decode_planes(job.render_out)
    for n in (0, 1, 17, 59):
        planes, fmt = R.preview_planes(job, n)
        for a, b in zip(planes, out[n][0]):
            assert np.array_equal(a, b), f"frame {n}"


def test_render_is_deterministic(builder):
    for quality in ("archival", "standard"):
        job = builder.clone(builder.build("meta", quality=quality, render=False))
        render(job, Settings(quality=quality), force=True)
        a = sha256_file(job.render_out)
        render(job, Settings(quality=quality), force=True)
        assert sha256_file(job.render_out) == a, quality


def test_render_cache_and_force(builder):
    job = builder.clone(builder.build("base", render=True, verify=False))
    m1 = read_model(job.render_meta, RenderMeta)
    r = render(job, Settings())
    assert r.stats.get("reused") is True
    assert render(job, Settings(), force=True).stats.get("reused") is None
    m2 = read_model(job.render_meta, RenderMeta)
    assert m2.plan_sha256 == m1.plan_sha256 and m2.frames == 60 and m2.sha256 == sha256_file(job.render_out)
    # another quality setting must not be served from the cache
    assert render(job, Settings(quality="archival")).stats.get("reused") is None


def test_hlg_8bit_stays_8bit_encoder(builder):
    """An 8-bit source tagged HLG/BT.2020 (hdr=True) must be encoded 8-bit, not Main10 (audit finding)."""
    ix = read_model(builder.build("base", render=False).index, IndexDoc)
    hlg8 = ix.model_copy(update={"hdr": True, "bit_depth": 8, "color": {"primaries": "bt2020", "trc": "arib-std-b67",
                                                                         "space": "bt2020nc", "range": "tv"}})
    for q, vt in (("standard", True), ("archival", False)):
        s = media.choose_encoder(hlg8, q, None, vt)
        assert not s.tenbit and "10" not in s.pix_fmt
    assert media.choose_encoder(hlg8.model_copy(update={"bit_depth": 10}), "standard", None, True).tenbit


def test_rotation_baked_no_matrix_and_hygiene(builder):
    job = builder.build("rot90")
    j = _probe(job.render_out)
    v = next(s for s in j["streams"] if s["codec_type"] == "video")
    assert (v["width"], v["height"]) == (360, 640) and not v.get("side_data_list") and "rotate" not in v.get("tags", {})
    assert [s["codec_type"] for s in j["streams"]] == ["video", "audio"] and not j.get("chapters")
    assert set(j["format"].get("tags", {})) <= {"major_brand", "minor_version", "compatible_brands"}
    raw = job.render_out.read_bytes()
    assert b"x264" not in raw and b"Lavf" not in raw and b"Lavc" not in raw


def test_metadata_kitchen_sink_is_clean(builder):
    job = builder.build("meta")
    j = _probe(job.render_out)
    assert [s["codec_type"] for s in j["streams"]] == ["video", "audio"]      # 2nd audio, subtitle, cover, tmcd dropped
    raw = job.render_out.read_bytes()
    for needle in (b"John Doe", b"Officer Smith", b"iPhone", b"ABC123", b"Secret chapter", b"SecretHandler", b"37.7749"):
        assert needle not in raw
    assert read_model(job.render_meta, RenderMeta).stats["audio_streams_dropped"] == 1


def test_vfr_and_offset_pts_preserved(builder):
    for name in ("vfr", "bframes"):
        job = builder.build(name)
        ix = read_model(job.index, IndexDoc)
        out = [fr.pts for _, fr in iter_frames(job.render_out)]
        assert len(out) == ix.n_frames
        j = _probe(job.render_out)
        tb = Fraction(next(s for s in j["streams"] if s["codec_type"] == "video")["time_base"])
        assert [p * tb for p in out] == [p * Fraction(*ix.time_base) for p in ix.pts]


def test_hevc10_preserved(builder):
    job = builder.build("hevc10")
    v = next(s for s in _probe(job.render_out)["streams"] if s["codec_type"] == "video")
    assert v["codec_name"] == "hevc" and v["pix_fmt"] == "yuv420p10le" and v["codec_tag_string"] == "hvc1"
    assert (v["color_primaries"], v["color_transfer"], v["color_space"]) == ("bt2020", "smpte2084", "bt2020nc")
    assert read_model(job.render_meta, RenderMeta).codec == "hevc_videotoolbox"


def test_hlg8_stays_8bit_with_tags(builder):
    job = builder.build("hlg8")
    v = next(s for s in _probe(job.render_out)["streams"] if s["codec_type"] == "video")
    assert v["pix_fmt"] == "yuv420p" and v["codec_name"] == "h264"
    assert (v["color_primaries"], v["color_transfer"], v["color_space"]) == ("bt2020", "arib-std-b67", "bt2020nc")


def test_fullrange_and_sar_preserved(builder):
    v = next(s for s in _probe(builder.build("fullrange").render_out)["streams"] if s["codec_type"] == "video")
    assert v["color_range"] == "pc"
    v = next(s for s in _probe(builder.build("sar").render_out)["streams"] if s["codec_type"] == "video")
    assert v["sample_aspect_ratio"] == "4:3"


def test_audio_policy(builder):
    keep = builder.build("rot90", audio={"mode": "keep", "mute": []}, verify=False)
    a = [s for s in _probe(keep.render_out)["streams"] if s["codec_type"] == "audio"]
    assert len(a) == 1 and a[0]["codec_name"] == "aac" and a[0]["channels"] == 1       # source layout kept
    drop = builder.build("rot90", audio={"mode": "drop", "mute": []}, verify=False)
    assert [s["codec_type"] for s in _probe(drop.render_out)["streams"]] == ["video"]


def test_solid_style_and_block_px(builder):
    from videoredact.common.paint import cell_grid
    job = builder.build("base", style="solid", render=True, verify=False)
    n = 10
    rgb = preview_frame(job, n, "final")
    # the first moving box is solid black now: constant block of near-black pixels
    ix = read_model(job.index, IndexDoc)
    assert (rgb[40:60, 70:90].max() < 40)


def test_cancel_leaves_no_output(builder):
    job = builder.clone(builder.build("base", render=False))
    calls = {"n": 0}

    class C:
        def is_set(self):
            calls["n"] += 1
            return calls["n"] > 15
    with pytest.raises(Cancelled):
        render(job, Settings(), cancel=C(), force=True)
    assert not job.render_out.exists() and not job.render_meta.exists()
    assert not list(job.render_dir.glob("*.part*"))


def test_plan_not_matching_video_is_integrity_error(builder):
    job = builder.clone(builder.build("base", render=False))
    p = read_json(job.plan)
    p["video"]["n_frames"] += 1
    (job.plan).write_text(json.dumps(p))
    with pytest.raises(IntegrityError):
        render(job, Settings())


def test_progress_is_reported_every_frame(builder):
    job = builder.clone(builder.build("base", render=False))
    seen = []
    render(job, Settings(), progress=lambda d, t, m="": seen.append((d, t)), force=True)
    assert seen[-1] == (60, 60) and len(seen) >= 60


def test_forget_preview_releases_the_source(builder):
    import shutil
    job = builder.clone(builder.build("base", render=False))
    preview_frame(job, 3)
    assert (str(job.root), "view") in R._PREVIEW
    R.forget_preview(job)
    assert not any(k[0] == str(job.root) for k in R._PREVIEW)
    shutil.rmtree(job.root)                   # purge works; forgetting everything afterwards is harmless
    R.forget_preview()
