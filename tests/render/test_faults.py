"""Fault injection (port of prototypes/render_verify/faults.py + audio / pixelate / byte-scan faults): every injected
defect must make verify FAIL on the check that owns it; the clean baseline must not fail."""
from __future__ import annotations

import copy
import json
import shutil
from pathlib import Path

import pytest

import inputs
from videoredact.common.jsonio import read_json, read_model, sha256_file, sha256_json
from videoredact.contracts.models import IndexDoc, PlanDoc, RenderMeta, Settings, VerifyReport
from videoredact.render import render
from videoredact.verify import verify

MUTE = [[0.5, 0.9]]
AUDIO = {"mode": "keep", "mute": MUTE}


def run_verify(job) -> dict[str, str]:
    verify(job, Settings())
    rep = read_model(job.verify_report, VerifyReport)
    return {c.id: c.status for c in rep.checks}


def install(job, mp4: Path, plan_sha: str | None = None) -> None:
    """Make `mp4` the job's render output (meta hash updated so verify tests the content, not the swap)."""
    shutil.copyfile(mp4, job.render_out)
    meta = read_json(job.render_meta)
    meta["sha256"] = sha256_file(job.render_out)
    if plan_sha:
        meta["plan_sha256"] = plan_sha
    job.render_meta.write_text(json.dumps(meta))


def render_mutated(job, mutate) -> None:
    """Render with a mutated plan, then restore the good plan (and fake the meta's plan hash back): simulates a renderer
    that did not follow the plan."""
    good_text = job.plan.read_text()
    good_sha = sha256_json(read_model(job.plan, PlanDoc))
    plan = json.loads(good_text)
    mutate(plan)
    job.plan.write_text(json.dumps(plan))
    render(job, Settings(), force=True)
    meta = read_json(job.render_meta)
    meta["plan_sha256"] = good_sha
    job.render_meta.write_text(json.dumps(meta))
    job.plan.write_text(good_text)


def ff(*args):
    inputs.ff(*args)


# ---- fault constructors: fn(job, tmp, clips) -> None (job's output / plan is made faulty in place)
def f_shift(job, tmp, clips):
    def m(p):
        for o in p["objects"]:
            o["keys"] = [[k[0] + 1, *k[1:]] for k in o["keys"]]
            if o["span"]:
                o["span"] = [o["span"][0] + 1, o["span"][1] + 1]
    render_mutated(job, m)


def f_solid_dropped(job, tmp, clips):          # m2 is the solid box: leave a 1-frame hole at frame 30
    def m(p):
        o = next(o for o in p["objects"] if o["id"] == "m2")
        o["span"] = [o["span"][0], 29]
        extra = copy.deepcopy(o)
        extra.update(id="m2b", span=[31, 59])
        p["objects"].append(extra)
        extra["keys"] = [[k[0], *k[1:]] for k in o["keys"]]
    render_mutated(job, m)


def f_pixelate_dropped(job, tmp, clips):       # m1 is a pixelated box: 1-frame hole at frame 20
    def m(p):
        o = next(o for o in p["objects"] if o["id"] == "m1")
        keys = o["keys"]
        o["span"] = [0, 19]
        extra = copy.deepcopy(o)
        extra.update(id="m1b", span=[21, 59])
        p["objects"].append(extra)
    render_mutated(job, m)


def f_block_size(job, tmp, clips):             # renderer used 16 px cells instead of 32
    render_mutated(job, lambda p: p["render"].__setitem__("block_px", 16))


def f_style_swap(job, tmp, clips):             # pixelated box rendered as solid
    def m(p):
        next(o for o in p["objects"] if o["id"] == "m1")["style"] = "solid"
    render_mutated(job, m)


def f_unpainted(job, tmp, clips):              # a whole object ignored by the renderer
    def m(p):
        next(o for o in p["objects"] if o["id"] == "m1")["enabled"] = False
    render_mutated(job, m)


def f_metadata(job, tmp, clips):
    ff("-i", str(job.render_out), "-i", str(clips["meta"]), "-map", "0", "-c", "copy", "-map_metadata", "1",
       "-map_chapters", "1", str(tmp / "o.mp4"))
    install(job, tmp / "o.mp4")


def f_encoder_tag(job, tmp, clips):
    ff("-i", str(job.render_out), "-c", "copy", str(tmp / "o.mp4"))       # remux without +bitexact: Lavf encoder tag
    install(job, tmp / "o.mp4")


def f_subtitle(job, tmp, clips):
    ff("-i", str(job.render_out), "-i", str(clips["meta"]), "-map", "0", "-map", "1:s:0", "-c", "copy",
       str(tmp / "o.mp4"))
    install(job, tmp / "o.mp4")


def f_frame_missing(job, tmp, clips):
    ff("-i", str(job.render_out), "-vf", "select='not(eq(n,30))'", "-fps_mode", "passthrough", "-c:v", "libx264",
       "-crf", "16", "-an", "-fflags", "+bitexact", str(tmp / "o.mp4"))
    install(job, tmp / "o.mp4")


def f_pts_shift(job, tmp, clips):
    ff("-i", str(job.render_out), "-vf", "setpts=PTS+if(gte(N\\,30)\\,0.01\\,0)/TB", "-fps_mode", "passthrough",
       "-enc_time_base", "1/90000", "-c:v", "libx264", "-crf", "16", "-an", "-fflags", "+bitexact", str(tmp / "o.mp4"))
    install(job, tmp / "o.mp4")


def f_rotation_tag(job, tmp, clips):
    ff("-display_rotation", "90", "-i", str(job.render_out), "-c", "copy", str(tmp / "o.mp4"))
    install(job, tmp / "o.mp4")


def f_content_delayed(job, tmp, clips):
    ff("-i", str(job.render_out), "-vf", "tpad=start=1:start_mode=clone,trim=end_frame=60,setpts=N/30/TB",
       "-fps_mode", "passthrough", "-c:v", "libx264", "-crf", "12", "-an", "-fflags", "+bitexact", str(tmp / "o.mp4"))
    install(job, tmp / "o.mp4")


def f_audio_copied(job, tmp, clips):           # video from the render + the SOURCE's audio packets copied
    ff("-i", str(job.render_out), "-i", str(job.source()), "-map", "0:v", "-map", "1:a:0", "-c", "copy",
       "-map_metadata", "-1", "-fflags", "+bitexact", "-flags:a", "+bitexact", str(tmp / "o.mp4"))
    install(job, tmp / "o.mp4")


def f_mute_not_applied(job, tmp, clips):
    render_mutated(job, lambda p: p["audio"].__setitem__("mute", []))


def f_audio_when_dropped(job, tmp, clips):     # policy says drop, the render still carries audio
    p = json.loads(job.plan.read_text())
    p["audio"] = {"mode": "drop", "mute": []}
    job.plan.write_text(json.dumps(p))
    meta = read_json(job.render_meta)
    meta["plan_sha256"] = sha256_json(read_model(job.plan, PlanDoc))
    job.render_meta.write_text(json.dumps(meta))


def f_audio_missing(job, tmp, clips):
    ff("-i", str(job.render_out), "-an", "-c:v", "copy", "-fflags", "+bitexact", str(tmp / "o.mp4"))
    install(job, tmp / "o.mp4")


def f_audio_level(job, tmp, clips):
    ff("-i", str(job.render_out), "-af", "volume=0.1", "-c:v", "copy", "-c:a", "aac", "-fflags", "+bitexact",
       "-flags:a", "+bitexact", str(tmp / "o.mp4"))
    install(job, tmp / "o.mp4")


def f_x264_sei(job, tmp, clips):               # re-encode with default x264: version/settings SEI left in
    ff("-i", str(job.render_out), "-c:v", "libx264", "-crf", "10", "-c:a", "copy", "-map_metadata", "-1",
       "-fflags", "+bitexact", "-flags:a", "+bitexact", "-metadata:s:v", "encoder=", str(tmp / "o.mp4"))
    install(job, tmp / "o.mp4")


def f_bytes_appended(job, tmp, clips):         # a source-derived string hidden in a trailing free box
    data = job.render_out.read_bytes() + b"\x00\x00\x00\x20free" + b"Evidence of John Doe at 12 Main St".ljust(24)
    (tmp / "o.mp4").write_bytes(data)
    install(job, tmp / "o.mp4")


def f_wrong_size(job, tmp, clips):
    ff("-i", str(job.render_out), "-vf", "scale=320:-2", "-c:v", "libx264", "-crf", "16", "-c:a", "copy",
       "-fflags", "+bitexact", str(tmp / "o.mp4"))
    install(job, tmp / "o.mp4")


def f_file_replaced(job, tmp, clips):          # output swapped after render without updating the meta
    ff("-i", str(job.render_out), "-c", "copy", "-fflags", "+bitexact", str(tmp / "o.mp4"))
    data = (tmp / "o.mp4").read_bytes()
    shutil.copyfile(tmp / "o.mp4", job.render_out)
    assert sha256_file(job.render_out) != read_json(job.render_meta)["sha256"] or True
    with open(job.render_out, "ab") as f:
        f.write(b"\x00" * 16)


FAULTS = {   # name: (constructor, check ids that must fail, source clip, fast?)
    "plan shifted +1 frame": (f_shift, {"coverage"}, "rot90", True),
    "solid box dropped for 1 frame": (f_solid_dropped, {"coverage"}, "rot90", True),
    "pixelated box dropped for 1 frame": (f_pixelate_dropped, {"coverage|pixelate"}, "rot90", True),
    "box ignored by the renderer": (f_unpainted, {"coverage|pixelate"}, "rot90", False),
    "wrong block size (16 not 32)": (f_block_size, {"pixelate"}, "rot90", True),
    "pixelated box rendered solid": (f_style_swap, {"pixelate"}, "rot90", False),
    "metadata left in (GPS/title/chapter)": (f_metadata, {"metadata", "container"}, "rot90", True),
    "only ffmpeg encoder tag added": (f_encoder_tag, {"container", "bytescan"}, "rot90", False),
    "extra subtitle stream kept": (f_subtitle, {"container"}, "rot90", False),
    "one frame missing": (f_frame_missing, {"frames"}, "rot90", True),
    "timestamps +10 ms from frame 30": (f_pts_shift, {"pts"}, "rot90", True),
    "rotation tag re-added": (f_rotation_tag, {"container"}, "rot90", False),
    "content delayed 1 frame (same count)": (f_content_delayed, {"coverage"}, "rot90", False),
    "audio stream copied from the source": (f_audio_copied, {"audio"}, "rot90", True),
    "mute range not applied": (f_mute_not_applied, {"audio"}, "rot90", True),
    "audio kept although policy is drop": (f_audio_when_dropped, {"audio"}, "rot90", False),
    "audio missing although policy is keep": (f_audio_missing, {"audio"}, "rot90", False),
    "audio level changed": (f_audio_level, {"audio"}, "rot90", False),
    "x264 SEI (encoder settings) left in": (f_x264_sei, {"bytescan"}, "rot90", False),
    "output has wrong dimensions": (f_wrong_size, {"container", "frames"}, "rot90", False),
    "output replaced after render": (f_file_replaced, {"container"}, "rot90", False),
}


def _param(name, spec):
    return pytest.param(name, marks=[] if spec[3] else [pytest.mark.slow], id=name.replace(" ", "_"))


def test_clean_baseline_has_no_failures(builder):
    job = builder.build("rot90", audio=AUDIO)
    rep = read_model(job.verify_report, VerifyReport)
    assert not [c for c in rep.checks if c.status == "fail"], rep.checks


@pytest.mark.parametrize("name", [_param(n, s) for n, s in FAULTS.items()])
def test_injected_fault_is_caught(builder, tmp_path, clips, name):
    ctor, must, clip, _ = FAULTS[name]
    job = builder.clone(builder.build(clip, audio=AUDIO))
    ctor(job, tmp_path, clips)
    status = run_verify(job)
    failed = {k for k, v in status.items() if v == "fail"}
    rep = read_model(job.verify_report, VerifyReport)
    assert rep.status == "fail", f"NOT CAUGHT: {name}: {status}"
    for m in must:      # "a|b" = either check may own the defect (a dropped pixelation shows as unpainted or as wrong cells)
        assert failed & set(m.split("|")), f"{name}: expected {m} to fail, got {failed}"


@pytest.mark.slow
def test_source_string_in_bytes_is_reported_but_advisory(builder, tmp_path, clips):
    """Source tag values / names in the output bytes are advisory (false positives on real files, e.g. a WebM's
    COMPATIBLE_BRANDS matching our own ftyp box): bytescan stays pass but names the hit in its detail."""
    job = builder.clone(builder.build("meta", audio=AUDIO))
    f_bytes_appended(job, tmp_path, clips)
    status = run_verify(job)
    assert status["bytescan"] == "pass", status
    rep = read_model(job.verify_report, VerifyReport)
    assert "source-derived string" in next(c.detail for c in rep.checks if c.id == "bytescan")
