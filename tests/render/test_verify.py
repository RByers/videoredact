"""Verify: clean renders pass on every nasty input; independence from render/detect; report validity; incremental
re-detection; works for jobs without detections or motion data."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

import inputs
from videoredact.common.jsonio import read_json, read_model, sha256_file, sha256_json
from videoredact.contracts import validate_file
from videoredact.contracts.models import IndexDoc, PlanDoc, Settings, VerifyReport
from videoredact.verify import verify

REPO = Path(__file__).resolve().parents[2]


def report(job) -> VerifyReport:
    return read_model(job.verify_report, VerifyReport)


def hard_failures(rep: VerifyReport) -> list[str]:
    return [f"{c.id}: {c.detail}" for c in rep.checks if c.status == "fail"]


def non_redetect_clean(rep: VerifyReport) -> None:
    """The synthetic test pattern can trigger YuNet false positives (a *warn* + residuals by design); every other
    check must be a clean pass."""
    bad = [f"{c.id} {c.status}: {c.detail}" for c in rep.checks if c.id != "redetect" and c.status != "pass"]
    assert not bad, bad
    assert [c.id for c in rep.checks] == ["frames", "pts", "coverage", "pixelate", "fidelity", "container",
                                          "metadata", "bytescan", "audio", "redetect"]
    assert rep.status in ("pass", "warn")


@pytest.mark.parametrize("name", ["rot90", "vfr", "hevc10", "hlg8", "meta", "bframes"])
def test_clean_render_passes(builder, name):
    job = builder.build(name, audio={"mode": "keep", "mute": [[0.5, 0.9]]})
    rep = report(job)
    non_redetect_clean(rep)
    assert rep.validator["independent"] and rep.validator["model"].startswith("face_detection_yunet")
    assert rep.validator["backend"] in ("CoreML", "CPU (cv2)")
    assert rep.plan_sha256 == sha256_json(read_model(job.plan, PlanDoc))
    assert rep.render_sha256 == sha256_file(job.render_out)
    validate_file(job.verify_report)


@pytest.mark.slow
@pytest.mark.parametrize("name", ["rot270", "fullrange", "sar", "base"])
@pytest.mark.parametrize("quality", ["standard", "archival"])
def test_clean_render_passes_matrix(builder, name, quality):
    non_redetect_clean(report(builder.build(name, quality=quality, audio={"mode": "keep", "mute": [[0.4, 0.8]]})))


@pytest.mark.slow
@pytest.mark.parametrize("name", ["rot90", "vfr", "hevc10", "meta", "bframes"])
def test_clean_render_passes_archival(builder, name):
    non_redetect_clean(report(builder.build(name, quality="archival")))


def test_verify_does_not_import_render_or_detect():
    code = ("import sys; import videoredact.verify; "
            "bad=[m for m in sys.modules if m.startswith(('videoredact.render','videoredact.detect',"
            "'videoredact.track','videoredact.motion'))]; print(bad); sys.exit(1 if bad else 0)")
    r = subprocess.run([sys.executable, "-c", code], cwd=REPO, capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr


def test_manual_only_job_no_detections_no_motion(builder):
    job = builder.build("base")
    assert not job.motion.exists() and not job.detect_dir.exists() and not job.tracks.exists()
    non_redetect_clean(report(job))


def test_verify_requires_a_render(builder):
    from videoredact.common.progress import StageError
    job = builder.build("base", render=False)
    with pytest.raises(StageError):
        verify(job, Settings())


def test_incremental_redetect_reuses_cache_and_rechecks_shrunk_frames(builder):
    job = builder.clone(builder.build("base"))
    first = report(job)
    assert not first.incremental and first.validator["frames_redetected"] == 60
    verify(job, Settings())                                             # nothing changed: everything inherited
    r2 = report(job)
    assert r2.incremental and r2.validator["frames_redetected"] == 0 and r2.validator["frames_inherited"] == 60
    assert [(r.n, r.covered) for r in r2.residuals] == [(r.n, r.covered) for r in first.residuals]
    verify(job, Settings(), incremental=False)                          # forced full pass
    r3 = report(job)
    assert not r3.incremental and r3.validator["frames_redetected"] == 60
    # drop the first box on frames 0-9 (coverage shrinks there) and re-render: only those frames are re-detected
    from videoredact.render import render
    plan = read_json(job.plan)
    plan["objects"][0]["span"] = [10, 59]
    plan["objects"][0]["keys"] = [k for k in plan["objects"][0]["keys"]]
    plan["rev"] = 1
    job.plan.write_text(json.dumps(plan))
    render(job, Settings())
    verify(job, Settings())
    r4 = report(job)
    assert r4.incremental and 0 < r4.validator["frames_redetected"] <= 12 and r4.plan_rev == 1
    assert r4.validator["frames_inherited"] + r4.validator["frames_redetected"] == 60


def test_report_current_only_for_matching_hashes(builder):
    job = builder.clone(builder.build("base"))
    rep = report(job)
    meta = read_json(job.render_meta)
    assert rep.render_sha256 == meta["sha256"] and rep.plan_sha256 == meta["plan_sha256"]
    plan = read_json(job.plan)
    plan["rev"] = 5
    job.plan.write_text(json.dumps(plan))
    verify(job, Settings())                         # plan changed after the render: verify must refuse to pass it
    rep2 = report(job)
    assert rep2.status == "fail" and any("stale" in c.detail for c in rep2.checks if c.id == "coverage")


def test_residual_clusters_group_a_face_across_frames():
    from videoredact.contracts.models import Residual
    from videoredact.verify import residual_clusters, residual_item_id
    rs = [Residual(n=n, box=(100 + n, 50, 160 + n, 130), score=0.5 + n / 100, covered=0.0) for n in range(10, 16)]
    rs += [Residual(n=40, box=(300, 300, 340, 350), score=0.3, covered=0.2)]
    rs += [Residual(n=12, box=(500, 40, 540, 90), score=0.4, covered=0.0)]
    cl = residual_clusters(rs)
    assert len(cl) == 3
    big = max(cl, key=lambda c: len(c["members"]))
    assert (big["n0"], big["n1"], len(big["members"])) == (10, 15, 6)
    assert big["id"] == residual_item_id(10, (110, 50, 170, 130)) and big["score"] == pytest.approx(0.65)
    assert residual_clusters([]) == []


def test_hdr10_static_metadata_loss_is_a_warning_not_silent(builder):
    job = builder.build("hdr10")
    rep = report(job)
    cont = next(c for c in rep.checks if c.id == "container")
    assert cont.status == "warn" and "HDR10 static metadata" in cont.detail
    assert not hard_failures(rep)
    assert read_model(job.render_meta, __import__("videoredact.contracts.models", fromlist=["x"]).RenderMeta
                      ).stats["hdr_sei_stripped"] is True


def test_source_needles_ignore_structural_tags_case_insensitively():
    """Matroska/WebM sources report tag keys in upper case (COMPATIBLE_BRANDS, ENCODER, ...). A WebM remuxed from an
    MP4 keeps COMPATIBLE_BRANDS=isomiso2avc1mp41, which our own MP4 ftyp box also contains: must not be a needle."""
    from videoredact.verify import hygiene
    probe = {"format": {"tags": {"COMPATIBLE_BRANDS": "isomiso2avc1mp41", "MAJOR_BRAND": "isom",
                                 "ENCODER": "Lavf58.76.100", "TITLE": "Secret Title"}},
             "streams": [{"tags": {"HANDLER_NAME": "Core Media Video", "VENDOR_ID": "[0][0][0][0]"}}]}
    needles = hygiene.source_needles(probe, [])
    assert needles == [b"Secret Title"]
