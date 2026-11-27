import datetime as dt
import json
import os

from videoredact.common import eta
from videoredact.common.jobs import create_job, list_jobs, load_job, update_job
from videoredact.common.log import audit_append, audit_check
from videoredact.common.paths import work_root
from videoredact.contracts.models import ClassToggle, FileProbe, Settings

P1080 = FileProbe(path="/Volumes/X/a.mp4", ok=True, size=600_000_000, duration_s=600, fps=30, n_frames=18000,
                  width=1920, height=1080)


def test_estimate_orders_presets_and_extras():
    t = {p: eta.estimate_cost([P1080], Settings(preset=p)).total_s for p in ("fast", "balanced", "thorough")}
    assert t["fast"] < t["balanced"] < t["thorough"]
    assert 0.25 * 3600 < t["balanced"] < 0.6 * 3600     # 10 min 1080p30 balanced, faces only: ~2 machine-min per video-min
    assert 0.4 * 3600 < t["thorough"] < 1.0 * 3600      # thorough, faces only: ~3 machine-min per video-min
    s = Settings()
    s.classes["plate"] = ClassToggle(enabled=True)
    assert eta.estimate_cost([P1080], s).total_s > t["balanced"]
    s2 = Settings()
    s2.classes["face"] = ClassToggle(enabled=True, head_fallback=True)
    assert 0.5 * 3600 < eta.estimate_cost([P1080], s2).total_s < 1.2 * 3600   # + head fallback: ~4 machine-min per video-min


def test_estimate_finish_time_and_bad_files():
    start = dt.datetime(2026, 11, 21, 20, 0, tzinfo=dt.timezone.utc)
    bad = FileProbe(path="x", ok=False, error="no video stream")
    e = eta.estimate_cost([P1080, bad], Settings(preset="fast"), start_at=start)
    assert e.files[1].total_s == 0
    assert abs((dt.datetime.fromisoformat(e.finish_at) - start).total_seconds() - e.total_s) < 1


def test_history_factor(tmp_path):
    for i in range(5):
        eta.record_history(tmp_path, "j", "detect", "balanced", 100.0, 10.0, 20.0)
    f = eta.history_factors(tmp_path)
    assert f[("detect", "balanced")] == 2.0
    base = eta.estimate_cost([P1080], Settings()).files[0].stages["detect"]
    adj = eta.estimate_cost([P1080], Settings(), factors=f).files[0].stages["detect"]
    assert abs(adj - 2 * base) < 1


def test_calibration_roundtrip(tmp_path):
    c = eta.default_calibration()
    eta.save_calibration(tmp_path, c)
    assert eta.load_calibration(tmp_path) == c


def test_create_and_update_job(tmp_path):
    src = tmp_path / "clip.mp4"
    src.write_bytes(b"x" * 10)
    job = create_job(src, Settings())
    d = load_job(job)
    assert d.status == "queued" and d.source.size == 10 and set(d.stages) >= {"ingest", "export"}
    assert job.root.parent.parent == work_root() and job in list_jobs()

    def mark(doc):
        doc.stages["ingest"].state = "done"
    assert update_job(job, mark).status == "processing"


def test_audit_chain_detects_tampering(tmp_path):
    src = tmp_path / "c.mp4"
    src.write_bytes(b"y")
    job = create_job(src, Settings())
    for i in range(4):
        audit_append(job, "cli", "op", {"i": i})
    assert audit_check(job.audit) == (True, None)
    lines = job.audit.read_text().splitlines()
    e = json.loads(lines[2])
    e["args"]["i"] = 99
    lines[2] = json.dumps(e, separators=(",", ":"))
    job.audit.write_text("\n".join(lines) + "\n")
    assert audit_check(job.audit) == (False, 2)
    assert os.environ["VIDEOREDACT_WORK"] in str(job.root)


def test_skipped_stages_cost_nothing():
    s = Settings()
    s.detect.enabled = False
    s.motion.enabled = False
    e = eta.estimate_cost([P1080], s)
    assert e.files[0].stages["detect"] == e.files[0].stages["motion"] == e.files[0].stages["track"] == 0
    assert e.total_s < 300          # ingest (copy + index + proxy) only


def test_create_job_marks_skipped(tmp_path):
    src = tmp_path / "m.mp4"
    src.write_bytes(b"z")
    s = Settings()
    s.detect.enabled = False
    d = load_job(create_job(src, s))
    assert d.stages["detect"].state == d.stages["track"].state == "skipped" and d.stages["motion"].state == "pending"
