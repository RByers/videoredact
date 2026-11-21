"""Media-backed tests on the synthetic fixture job (needs vendored ffmpeg via VIDEOREDACT_ROOT)."""
import json

import numpy as np
import pytest

from videoredact.common.jobs import create_job, load_job
from videoredact.common.paint import cell_grid
from videoredact.common.plan import materialise, motion_context
from videoredact.common.progress import StageError
from videoredact.common.video import FrameReader, display_size, frame_planes, iter_frames, quick_probe
from videoredact.contracts.models import IndexDoc, Settings
from videoredact.pipeline import run_stage

pytestmark = pytest.mark.media


def test_display_size():
    assert display_size(1920, 1080, (1, 1), 90) == (1080, 1920)
    assert display_size(1920, 1080, (19, 60), 0) == (608, 1080)
    assert display_size(1919, 1079, (1, 1), 0) == (1920, 1080)


def test_quick_probe(fixture_job):
    p = quick_probe(fixture_job.source())
    assert p.ok and (p.width, p.height, p.n_frames, p.has_audio) == (640, 360, 90, True) and p.fps == 30
    bad = quick_probe(fixture_job.plan)
    assert not bad.ok


def test_frame_reader_random_access_matches_sequential(fixture_job):
    ix = IndexDoc.model_validate_json(fixture_job.index.read_text())
    seq = {n: frame_planes(f)[0][0].copy() for n, f in iter_frames(fixture_job.source()) if n in (0, 29, 30, 61, 89)}
    with FrameReader(fixture_job.source(), ix) as r:
        for n in (61, 0, 89, 29, 30, 31):
            y = frame_planes(r.get(n))[0][0]
            if n in seq:
                assert (y == seq[n]).all(), n
            bits = sum(1 << i for i in range(12) if y[-4, 8 * i + 4] > 128)
            assert bits == n          # barcode stamped into the fixture


def test_fixture_plan_covers_ground_truth(fixture_job):
    from make_fixture_job import face_box
    plan = json.loads(fixture_job.plan.read_text())
    ctx = motion_context(json.loads(fixture_job.motion.read_text()))
    for n in range(90):
        boxes = materialise(plan, n, ctx)
        for name in "ABC":
            b = face_box(name, n)
            if b is None:
                continue
            assert any(x0 <= b[0] and y0 <= b[1] and x1 >= b[2] and y1 >= b[3] for x0, y0, x1, y1, *_ in boxes), (n, name)


def test_fixture_render_is_painted(fixture_job):
    import av
    with av.open(str(fixture_job.render_out)) as c:
        frames = [f for f in c.decode(video=0)]
    assert len(frames) == 90
    plan = json.loads(fixture_job.plan.read_text())
    (x0, y0, x1, y1, style, oid), = [b for b in materialise(plan, 70) if b[5] == "t4"]
    xs, ys = cell_grid(x0, y0, x1, y1, plan["render"]["block_px"])
    y = frames[70].to_ndarray(format="gray")
    for j in range(len(ys) - 1):
        for i in range(len(xs) - 1):
            cell = y[ys[j] + 2:ys[j + 1] - 2, xs[i] + 2:xs[i + 1] - 2].astype(float)
            assert cell.std() < 3, (i, j)     # each pixelation cell is flat (codec noise only)


def test_run_stage_bookkeeping(fixture_job):
    job = create_job(fixture_job.source(), Settings())
    with pytest.raises(StageError):
        run_stage(job, "detect")
    from videoredact.pipeline import registry

    def boom(*a, **k):
        raise NotImplementedError("forced failure")
    with registry.override(ingest=boom), pytest.raises(NotImplementedError):
        run_stage(job, "ingest")
    d = load_job(job)
    assert d.stages["ingest"].state == "failed" and "NotImplementedError" in d.stages["ingest"].error
    assert d.status == "failed" and job.log("ingest").exists()


def test_manual_only_fixture(manual_job):
    from videoredact.contracts import validate_file
    d = load_job(manual_job)
    assert {k: v.state for k, v in d.stages.items() if v.state == "skipped"} == \
        {"motion": "skipped", "detect": "skipped", "track": "skipped"}
    assert d.status == "verified" and not manual_job.motion.exists() and not manual_job.tracks.exists()
    for p in (manual_job.job_json, manual_job.plan, manual_job.review, manual_job.index):
        validate_file(p)
    plan = json.loads(manual_job.plan.read_text())
    assert [b[5] for b in materialise(plan, 45)] == ["m1", "m2"]
    assert materialise(plan, 45)[0][:4] == (292, 112, 388, 208)            # operator keyframe + 8 px min margin
    assert [b[5] for b in materialise(plan, 85)] == ["m2"]                   # m1 span ends at 80


def test_skipped_deps_are_satisfied(manual_job):
    job = create_job(manual_job.source(), load_job(manual_job).settings)
    assert load_job(job).stages["detect"].state == "skipped"
    with pytest.raises(StageError):        # plan still needs ingest
        run_stage(job, "plan")
    from videoredact.common.jobs import update_job

    def ingest_done(d):
        d.stages["ingest"].state = "done"
    update_job(job, ingest_done)
    from videoredact.pipeline import registry

    def reached(*a, **k):
        raise NotImplementedError("reached")
    with registry.override(plan=reached), pytest.raises(NotImplementedError):   # deps satisfied (skipped track)
        run_stage(job, "plan")
