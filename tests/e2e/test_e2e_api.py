"""End-to-end through the REAL server API and REAL stages (no fakes): manual-only flow on a synthetic clip with audio
and source metadata -> batch -> ingest/plan -> keyframed region via plan ops -> render + verify -> gated export to a
stand-in stick -> the exported file has the frames, audio, no source metadata and pixelation inside the planned box.
Optional second test: detection flow on a short real face clip (needs models + samples)."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

from videoredact.common.paths import install_root, model_path, tool
from videoredact.common.plan import materialise
from videoredact.common.presets import MODELS
from videoredact.contracts.models import Settings
from videoredact.pipeline import run_worker
from videoredact.server import create_app

pytestmark = [pytest.mark.slow, pytest.mark.media]


def _ff():
    try:
        return tool("ffmpeg"), tool("ffprobe")
    except FileNotFoundError:
        pytest.skip("ffmpeg not found")


def _client(work: Path, vols: Path) -> TestClient:
    app = create_app(work, token="t", dev=True)
    app.state.ctx.volumes_root = vols
    return TestClient(app, base_url="http://127.0.0.1:8739", raise_server_exceptions=True)


def _frames(path: Path, ffmpeg) -> np.ndarray:
    out = subprocess.run([str(ffmpeg), "-v", "error", "-i", str(path), "-f", "rawvideo", "-pix_fmt", "gray", "-"],
                         check=True, capture_output=True).stdout
    return np.frombuffer(out, np.uint8).reshape(-1, 360, 640)


def _ok(r):
    assert r.status_code < 300, r.text
    return r.json() if r.content else None


def test_manual_flow_end_to_end(tmp_path):
    ffmpeg, ffprobe = _ff()
    work, vols = tmp_path / "work", tmp_path / "vols"
    stick = vols / "STICK"
    stick.mkdir(parents=True)
    src = stick / "clip.mp4"
    subprocess.run([str(ffmpeg), "-v", "error", "-f", "lavfi", "-i", "smptehdbars=size=640x360:rate=25", "-f", "lavfi",
                    "-i", "sine=frequency=440:sample_rate=48000", "-t", "3", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-metadata", "title=SECRET_TITLE", "-metadata", "location=+40.0-74.0/", str(src)],
                   check=True)
    c = _client(work, vols)
    vol = [v for v in _ok(c.get("/api/volumes")) if v["name"] == "STICK"][0]
    assert vol["removable"] is True
    files = _ok(c.get("/api/files", params={"root": vol["path"]}))
    assert [f["rel"] for f in files if f["video"]] == ["clip.mp4"]
    s = Settings()
    s.detect.enabled = False
    s.motion.enabled = False
    est = _ok(c.post("/api/estimate", json={"paths": [str(src)], "settings": s.model_dump(by_alias=True)}))
    assert est["total_s"] > 0 and est["files"][0]["stages"].get("detect", 0) == 0
    b = _ok(c.post("/api/batches", json={"paths": [str(src)], "settings": s.model_dump(by_alias=True)}))
    jid = b["jobs"][0]["id"]
    run_worker(work, drain=True)
    job = _ok(c.get(f"/api/jobs/{jid}"))["summary"]
    assert {k: v["state"] for k, v in job["stages"].items()} == {
        "ingest": "done", "motion": "skipped", "detect": "skipped", "track": "skipped", "plan": "done",
        "render": "pending", "verify": "pending", "export": "pending"}
    plan = _ok(c.get(f"/api/jobs/{jid}/plan"))
    assert plan["objects"] == []
    obj = {"id": "m1", "cls": "region", "origin": "manual", "enabled": True, "style": None, "flags": [], "label": "",
           "track": None, "span": [0, 74], "follow": "none",
           "keys": [[0, 40.0, 40.0, 140.0, 140.0, "manual", 0.0], [74, 440.0, 200.0, 540.0, 300.0, "manual", 0.0]]}
    r = _ok(c.post(f"/api/jobs/{jid}/plan/ops", json={"base_rev": plan["rev"], "ops": [{"op": "put", "object": obj}]}))
    assert r["rev"] == plan["rev"] + 1
    assert c.get(f"/api/jobs/{jid}/frame/37.png").headers["content-type"] == "image/png"
    _ok(c.post(f"/api/jobs/{jid}/run", json={"stages": ["render", "verify"]}))
    run_worker(work, drain=True)
    rv = c.get(f"/api/jobs/{jid}/verify")
    rep = rv.json()
    assert rv.headers["x-verify-current"] == "1" and rep["status"] in ("pass", "warn") and not rep["residuals"], [
        (ch["id"], ch["status"], ch["detail"]) for ch in rep["checks"] if ch["status"] != "pass"]
    assert _ok(c.get(f"/api/jobs/{jid}/review"))["items"] == []
    _ok(c.post(f"/api/jobs/{jid}/export", json={"dest_dir": str(stick), "name": "clip_redacted"}))
    run_worker(work, drain=True)
    assert _ok(c.get(f"/api/jobs/{jid}"))["summary"]["stages"]["export"]["state"] == "done"
    out = stick / "clip_redacted.mp4"
    assert sorted(p.name for p in stick.iterdir()) == ["clip.mp4", "clip_redacted.mp4"]
    # streams + no source metadata
    pr = json.loads(subprocess.run([str(ffprobe), "-v", "error", "-show_streams", "-show_format", "-of", "json", str(out)],
                                   check=True, capture_output=True).stdout)
    assert sorted(st["codec_type"] for st in pr["streams"]) == ["audio", "video"]
    blob = out.read_bytes()
    assert b"SECRET_TITLE" not in blob and b"+40.0-74.0" not in blob
    # pixelation exactly where the plan puts the box, nothing changed far outside it
    a, o = _frames(src, ffmpeg), _frames(out, ffmpeg)
    assert len(a) == len(o) == 75
    pl = _ok(c.get(f"/api/jobs/{jid}/plan"))
    for n in (0, 37, 74):
        (x0, y0, x1, y1, _st, oid), = materialise(pl, n)
        inside = np.abs(a[n, y0:y1, x0:x1].astype(int) - o[n, y0:y1, x0:x1]).mean()
        mask = np.ones(a[n].shape, bool)
        mask[max(0, y0 - 16):y1 + 16, max(0, x0 - 16):x1 + 16] = False
        outside = np.abs(a[n].astype(int) - o[n])[mask].mean()
        assert inside > 4 * outside and inside > 8, (n, inside, outside)


def test_detect_flow_end_to_end(tmp_path):
    ffmpeg, _ = _ff()
    sample = install_root() / "samples" / "mixkit_4834.mp4"
    if not sample.exists() or not all(model_path(MODELS[k]["file"]).exists() for k in ("scrfd10g", "yunet")):
        pytest.skip("sample clip or models not installed")
    work, vols = tmp_path / "work", tmp_path / "vols"
    stick = vols / "STICK"
    stick.mkdir(parents=True)
    src = stick / "talk.mp4"
    subprocess.run([str(ffmpeg), "-v", "error", "-ss", "3", "-i", str(sample), "-t", "1.5", "-vf", "scale=640:-2",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-an", str(src)], check=True)
    c = _client(work, vols)
    s = Settings(preset="fast")
    b = _ok(c.post("/api/batches", json={"paths": [str(src)], "settings": s.model_dump(by_alias=True)}))
    jid = b["jobs"][0]["id"]
    run_worker(work, drain=True)
    plan = _ok(c.get(f"/api/jobs/{jid}/plan"))
    faces = [o for o in plan["objects"] if o["cls"] == "face" and o["enabled"]]
    assert faces, "no face detected on a talking-head clip"
    _ok(c.post(f"/api/jobs/{jid}/run", json={"stages": ["render", "verify"]}))
    run_worker(work, drain=True)
    rep = c.get(f"/api/jobs/{jid}/verify").json()
    assert rep["status"] in ("pass", "warn")
    assert not [r for r in rep["residuals"] if r["score"] >= 0.6], "a confident face is left uncovered"
