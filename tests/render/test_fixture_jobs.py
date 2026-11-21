"""Both fixture jobs (detector + `--manual`) go ingest -> render -> verify -> export through pipeline.run_stage; the
temp directory stands in for the thumb drive."""
from __future__ import annotations

import json
import shutil

import numpy as np
import pytest

from videoredact.common.jobs import load_job, update_job
from videoredact.common.jsonio import atomic_write_json, read_model, sha256_file
from videoredact.common.paths import JobPaths
from videoredact.common.progress import StageError
from videoredact.contracts.models import IndexDoc, ReviewState, VerifyReport
from videoredact.pipeline import run_stage
from videoredact.render import preview_frame
from videoredact.verify import residual_item_id


def _copy(job, tmp_path) -> JobPaths:
    dst = tmp_path / "work" / "jobs" / job.id
    shutil.copytree(job.root, dst, symlinks=True)
    return JobPaths(dst)


@pytest.mark.parametrize("which", ["fixture_job", "manual_job"])
def test_fixture_job_full_flow(which, request, tmp_path):
    src_job = request.getfixturevalue(which)
    job = _copy(src_job, tmp_path)
    for stale in (job.render_out, job.render_meta, job.verify_report, job.export_manifest, job.index, job.proxy):
        stale.unlink(missing_ok=True)
    manual = which == "manual_job"
    assert manual == (not job.motion.exists())

    ing = run_stage(job, "ingest", actor="cli")
    assert load_job(job).source.sha256 == ing.stats["sha256"] and ing.stats["n_frames"] == 90
    ix = read_model(job.index, IndexDoc)

    def undo_stale(d):          # the fixture's plan is still valid for this source: re-ingest made it "stale"
        for k, st in d.stages.items():
            if st.state == "stale":
                st.state = "done"
    update_job(job, undo_stale)
    assert (ix.width, ix.height, ix.n_frames) == (640, 360, 90) and job.proxy.exists()

    run_stage(job, "render", actor="cli")
    pf = preview_frame(job, 40, "final")
    assert pf.shape == (360, 640, 3)
    assert not np.array_equal(pf, preview_frame(job, 40, "source"))       # redaction visible in the exact preview

    run_stage(job, "verify", actor="cli")
    rep = read_model(job.verify_report, VerifyReport)
    assert rep.validator["independent"]
    bad = [f"{c.id}: {c.detail}" for c in rep.checks if c.status == "fail"]
    assert not bad, bad
    assert [c.id for c in rep.checks if c.status != "pass"] in ([], ["redetect"])

    stick = tmp_path / "stick_out"
    stick.mkdir()
    # gate: P1 review items must be visited (detector job) and residual detections resolved
    state = ReviewState(visited={i.id: "t" for i in __import__("videoredact.contracts.models", fromlist=["x"]).ReviewDoc
                                 .model_validate_json(job.review.read_text()).items if i.prio == "P1"})
    atomic_write_json(job.review_state, state)
    if rep.residuals:
        with pytest.raises(StageError) as e:
            run_stage(job, "export", actor="cli", dest_dir=str(stick))
        assert e.value.code == 3
        state.resolved = {residual_item_id(r.n, r.box): {"resolution": "not_sensitive", "reason": "t"}
                          for r in rep.residuals}
        atomic_write_json(job.review_state, state)
    res = run_stage(job, "export", actor="cli", dest_dir=str(stick), name="evidence_01")
    assert sorted(p.name for p in stick.iterdir()) == ["evidence_01.mp4"]
    assert sha256_file(stick / "evidence_01.mp4") == sha256_file(job.render_out) == res.stats["sha256"]
    assert load_job(job).stages["export"].state == "done"
    assert load_job(job).status == "exported"


def test_fixture_job_gate_blocks_unvisited_p1(fixture_job, tmp_path):
    job = _copy(fixture_job, tmp_path)
    atomic_write_json(job.review_state, ReviewState())
    stick = tmp_path / "stick"
    stick.mkdir()
    with pytest.raises(StageError) as e:
        run_stage(job, "export", actor="cli", dest_dir=str(stick))
    assert e.value.code == 3 and "P1" in str(e.value) and list(stick.iterdir()) == []
