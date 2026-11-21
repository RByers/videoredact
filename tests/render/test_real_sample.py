"""Real footage (slow, needs $VIDEOREDACT_ROOT/samples): hand-written plan over a talking head -> ingest -> render ->
verify finds no uncovered face; the same render with the box moved away is caught by the independent re-detection and
closes the export gate."""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import numpy as np
import pytest

import inputs
from videoredact import export as E
from videoredact.common.jobs import update_job
from videoredact.common.jsonio import read_model
from videoredact.common.paths import install_root, model_path
from videoredact.common.progress import StageError
from videoredact.common.video import FrameReader, to_display_bgr
from videoredact.contracts.models import IndexDoc, Settings, VerifyReport
from videoredact.ingest import ingest
from videoredact.render import render
from videoredact.verify import residual_clusters, verify

SAMPLE = install_root() / "samples" / "interview_mabille_720p.webm"
pytestmark = [pytest.mark.slow, pytest.mark.skipif(not SAMPLE.exists(), reason="sample clip not available")]


def _faces(job, ix, frames):
    import cv2
    det = cv2.FaceDetectorYN.create(str(model_path("face_detection_yunet_2023mar.onnx")), "", (ix.width, ix.height), 0.6)
    out = {}
    with FrameReader(job.source(), ix) as rd:
        for n in frames:
            _, f = det.detect(to_display_bgr(rd.get(n), ix))
            assert f is not None, f"no face on frame {n}"
            x, y, w, h = [float(v) for v in f[0][:4]]
            out[n] = (x, y, x + w, y + h)
    return out


def test_real_footage_redaction_and_residual_catch(builder, tmp_path):
    clip = tmp_path / "talk.webm"
    inputs.ff("-ss", "25.5", "-t", "2", "-i", str(SAMPLE), "-c", "copy", str(clip))
    job = inputs.new_job(builder.work(), clip)
    res = ingest(job, Settings())
    update_job(job, lambda d: setattr(d.source, "sha256", res.stats["sha256"]))
    ix = read_model(job.index, IndexDoc)
    last = ix.n_frames - 1
    faces = _faces(job, ix, [0, last // 2, last])
    objs = [inputs.box_obj("m1", faces, cls="face", span=(0, last))]
    inputs.write_plan(job, ix, objs)
    render(job, Settings())
    verify(job, Settings())
    rep = read_model(job.verify_report, VerifyReport)
    hard = [c for c in rep.checks if c.status == "fail"]
    assert not hard, hard
    face_res = [r for r in rep.residuals if r.score >= 0.6]
    assert not face_res, f"a confident face is still visible: {face_res[:3]}"

    # the same video with the box moved 400 px away: the faces are visible, the validator must say so
    bad = builder.clone(job)
    moved = {n: (b[0] + 400, b[1], b[2] + 400, b[3]) for n, b in faces.items()}
    inputs.write_plan(bad, ix, [inputs.box_obj("m1", moved, cls="face", span=(0, last))])
    render(bad, Settings())
    verify(bad, Settings())
    rep2 = read_model(bad.verify_report, VerifyReport)
    assert rep2.status == "warn" and any(c.id == "redetect" and c.status == "warn" for c in rep2.checks)
    conf = [r for r in rep2.residuals if r.score >= 0.6 and r.covered < 0.1]
    assert len({r.n for r in conf}) >= last // 2, "the uncovered face must be reported on most frames"
    clusters = residual_clusters(rep2.residuals)
    assert 0 < len(clusters) < len(rep2.residuals)                        # one item per visible face, not per frame
    with pytest.raises(StageError) as e:
        E.export(bad, Settings(), dest_dir=str(tmp_path))
    assert e.value.code == 3 and "residual" in str(e.value)
