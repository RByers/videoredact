"""Integration (slow): detect -> motion -> track -> plan on a short real sample clip, plus detect resume after a
cancel. Needs $VIDEOREDACT_ROOT/models and samples/ (skipped otherwise)."""
from __future__ import annotations

import gzip
import json
from pathlib import Path

import pytest

from videoredact.common.paths import install_root, model_path
from videoredact.common.presets import MODELS
from videoredact.common.progress import Cancelled
from videoredact.contracts import validate_file
from videoredact.contracts.models import Settings

pytestmark = [pytest.mark.slow, pytest.mark.models, pytest.mark.media]

SAMPLE = "interview_mabille_720p.webm"


def _need():
    from videoredact.common.paths import tool
    try:
        tool("ffmpeg"), tool("ffprobe")
    except FileNotFoundError:
        pytest.skip("ffmpeg not found")
    if not all(model_path(m["file"]).exists() for k, m in MODELS.items() if k in ("scrfd10g", "rtmo_m")):
        pytest.skip("models not installed")
    src = install_root() / "samples" / SAMPLE
    if not src.exists():
        pytest.skip(f"sample {SAMPLE} not available")
    return src


def _lines(p: Path) -> list[dict]:
    with gzip.open(p, "rt") as f:
        return [json.loads(x) for x in f if x.strip()]


def test_pipeline_on_real_clip(tmp_path):
    src = _need()
    from jobutil import job_from_clip
    from videoredact.detect import detect
    from videoredact.motion import compute_motion
    from videoredact.track import draft_plan, follow_object, track
    st = Settings.model_validate({"preset": "balanced", "classes": {"face": {"enabled": True, "head_fallback": True}}})
    job = job_from_clip(src, tmp_path, seconds=1.0, start=30.0, settings=st)       # 30 frames: enough to track
    compute_motion(job, st)
    r = detect(job, st)
    assert r.stats["ms_per_frame"] > 0
    meta = validate_file(job.detect_meta)
    assert [d.id for d in meta.detectors] == ["scrfd10g", "rtmo_head"]
    rows = _lines(job.detections("scrfd10g"))
    assert len(rows) == meta.n_frames                     # balanced: SCRFD full pass on every frame
    with_face = sum(1 for row in rows if any(d[4] >= 0.5 for d in row["d"]))
    assert with_face >= 0.8 * len(rows), "interview clip: a face should be found on most frames"
    track(job, st)
    draft_plan(job, st)
    for p in (job.motion, job.tracks, job.plan, job.review):
        validate_file(p)
    plan = json.loads(job.plan.read_text())
    faces = [o for o in plan["objects"] if o["cls"] == "face"]
    assert faces and max(len(o["keys"]) for o in faces) >= 2
    # follow-object from the biggest face box, forward
    best = max((d for row in rows for d in row["d"]), key=lambda d: d[4])
    n0 = next(row["n"] for row in rows if best in row["d"])
    keys, lost, stopped = follow_object(job, n0, tuple(best[:4]), "forward", 1.0)
    assert keys[0][0] == n0 and keys[0][5] == "manual" and set(stopped) == {"forward"}


def test_detect_resumes_after_cancel(tmp_path, monkeypatch):
    src = _need()
    from jobutil import job_from_clip
    import videoredact.detect as det_mod
    from videoredact.detect import detect
    monkeypatch.setattr(det_mod, "CHUNK_FRAMES", 8)      # small checkpoints so a short clip spans several
    CHUNK_FRAMES = det_mod.CHUNK_FRAMES
    st = Settings(preset="fast")
    job = job_from_clip(src, tmp_path, seconds=0.7, start=10.0, settings=st)       # ~21 frames: 2 chunks + tail

    class After:
        def __init__(self, k):
            self.k = k

        def is_set(self):
            self.k -= 1
            return self.k < 0
    with pytest.raises(Cancelled):
        detect(job, st, cancel=After(CHUNK_FRAMES + 4))
    assert not job.detect_meta.exists() and not job.detections("scrfd10g").exists()
    assert (job.detect_dir / "checkpoint.json").exists()
    r = detect(job, st)
    assert r.stats["resumed_at"] == CHUNK_FRAMES
    rows = _lines(job.detections("scrfd10g"))
    assert [row["n"] for row in rows] == list(range(len(rows))) and len(rows) == validate_file(job.index).n_frames
    assert not (job.detect_dir / "checkpoint.json").exists()
    assert not list(job.detect_dir.glob("*.part.jsonl"))
