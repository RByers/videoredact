"""REST API: security, discovery, ETA, batches / job lifecycle, SSE + polling."""
from __future__ import annotations

import datetime as dt
import json
import os
from pathlib import Path
import shutil

import pytest
from fastapi.testclient import TestClient

import fakestages
from conftest import BASE, TOKEN, make_client
from videoredact import pipeline
from videoredact.common import eta
from videoredact.common.jobs import load_job, update_job
from videoredact.common.jsonio import atomic_write_json
from videoredact.common.log import now_iso
from videoredact.common.paths import JobPaths
from videoredact.common.video import quick_probe
from videoredact.contracts.models import ProgressDoc, Settings
from videoredact.pipeline import etasvc, registry

# ------------------------------------------------------------------------------------------------ security


def test_requires_token(work):
    c = make_client(work, cookies=False)
    for path in ("/api/health", "/", "/static/index.html", "/api/jobs"):
        r = c.get(path)
        assert r.status_code == 403 and r.json()["error"] == "no_token", path
    assert c.get("/api/health", headers={"X-VR-Token": "wrong"}).status_code == 403
    assert c.get("/api/health", headers={"X-VR-Token": TOKEN}).status_code == 200


def test_tokenised_url_sets_cookie_and_redirects(work):
    c = make_client(work, cookies=False)
    bad = c.get("/?t=nope", follow_redirects=False)
    assert bad.status_code == 403 and bad.json()["error"] == "bad_token"
    r = c.get(f"/?t={TOKEN}", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/"
    sc = r.headers["set-cookie"]
    assert sc.startswith(f"vr={TOKEN}") and "HttpOnly" in sc and "SameSite=Strict" in sc
    assert c.get("/api/health").status_code == 200           # the cookie jar now authenticates
    page = c.get("/")
    assert page.status_code == 200 and "videoredact" in page.text


def test_dev_mode_skips_token_only(work):
    c = make_client(work, dev=True)
    assert c.get("/api/health").status_code == 200
    assert c.get("/api/health", headers={"Host": "evil.example:8710"}).status_code == 403
    assert c.post("/api/probe", json={"paths": []}, headers={"Origin": "http://evil.example"}).status_code == 403


@pytest.mark.parametrize("host", ["evil.example", "127.0.0.1:9999", "localhost:1", "10.0.0.5:8710", "[::1]:8710",
                                  "127.0.0.1.evil.com:8710"])
def test_bad_host_rejected(work, host):
    c = make_client(work)
    app = c.app
    app.state.ctx.port = 8710
    r = c.get("/api/health", headers={"Host": host})
    assert r.status_code == 403 and r.json()["error"] == "bad_host"


def test_good_hosts(work):
    c = make_client(work)
    c.app.state.ctx.port = 8710
    for h in ("127.0.0.1:8710", "localhost:8710"):
        assert c.get("/api/health", headers={"Host": h}).status_code == 200


@pytest.mark.parametrize("origin", ["http://evil.example", "https://127.0.0.1:8710", "http://localhost:8710.evil.com",
                                    "null", "http://127.0.0.1:9", "http://localhost:8710"])
def test_foreign_origin_rejected_on_post(work, origin):
    c = make_client(work)
    c.app.state.ctx.port = 8710
    r = c.post("/api/probe", json={"paths": []}, headers={"Origin": origin, "Host": "127.0.0.1:8710"})
    assert r.status_code == 403 and r.json()["error"] == "bad_origin"


def test_same_origin_post_allowed(work):
    c = make_client(work)
    r = c.post("/api/probe", json={"paths": [str(work / "stick" / "a.mp4")]}, headers={"Origin": BASE})
    assert r.status_code == 200


def test_response_headers(work):
    c = make_client(work)
    for path in ("/api/health", "/", "/static/index.html", "/api/nope"):
        r = c.get(path)
        assert r.headers["cache-control"] == "no-store", path
        assert r.headers["x-content-type-options"] == "nosniff"
    csp = c.get("/").headers["content-security-policy"]
    assert csp == ("default-src 'self'; img-src 'self' blob: data:; media-src 'self' blob:; object-src 'none'; "
                   "frame-ancestors 'none'")
    assert "content-security-policy" not in c.get("/api/health").headers


def test_error_body_shape(work):
    c = make_client(work)
    r = c.get("/api/jobs/j_nope")
    assert r.status_code == 404 and set(r.json()) == {"error", "detail"} and r.json()["error"] == "no_such_job"
    r = c.post("/api/probe", json={"nope": 1})
    assert r.status_code == 422 and r.json()["error"] == "validation"
    assert c.get("/api/jobs/..%2f..%2fetc").status_code == 404
    assert c.get("/api/does-not-exist").json()["error"] == "not_found"


def test_path_traversal_rejected(work):
    c = make_client(work)
    for bad in ("/etc/passwd", "/etc", str(work / ".." / ".." / "etc" / "passwd"), "/Volumes/../etc",
                str(work) + "/../../../etc", "relative/path.mp4", ""):
        r = c.post("/api/probe", json={"paths": [bad]})
        assert r.status_code in (400, 403), bad
        r = c.get("/api/files", params={"root": bad})
        assert r.status_code in (400, 403, 422), bad
    r = c.post("/api/batches", json={"paths": ["/etc/hosts"], "settings": Settings().model_dump(by_alias=True)})
    assert r.status_code == 403
    r = c.post("/api/jobs/j_x/export", json={"dest_dir": "/etc"})
    assert r.status_code in (403, 404)
    # symlink escaping the roots is resolved before the check
    link = work / "stick" / "escape"
    link.symlink_to("/etc")
    assert c.get("/api/files", params={"root": str(link)}).status_code == 403


def test_static_traversal(work):
    c = make_client(work)
    for p in ("/static/../../pyproject.toml", "/static/%2e%2e/%2e%2e/pyproject.toml", "/static/..%2f..%2fcli.py"):
        r = c.get(p)
        assert r.status_code in (400, 404), p
        assert "videoredact" not in r.text or r.status_code == 404


# ------------------------------------------------------------------------------------------------ system endpoints
def test_health_licenses_presets(work):
    c = make_client(work)
    h = c.get("/api/health").json()
    assert h["ok"] and h["noncommercial"] is True and h["worker"]["alive"] is False
    lic = c.get("/api/licenses").json()
    assert "NON-COMMERCIAL" in lic["notice"] and lic["entries"]
    p = c.get("/api/presets").json()
    assert set(p["presets"]) == {"fast", "balanced", "thorough"} and p["defaults"]["preset"] == "balanced"
    assert {c_["id"] for c_ in p["classes"]} >= {"face", "plate", "text"}


def test_hygiene_uses_registry_real_impl(work):
    c = make_client(work)
    r = c.get("/api/hygiene")
    assert r.status_code == 200 and isinstance(r.json()["checks"], list)          # real export.hygiene_audit
    with registry.override(hygiene_audit=lambda w: {"checks": [{"id": "x", "status": "pass", "detail": str(w == work)}]}):
        assert c.get("/api/hygiene").json() == {"checks": [{"id": "x", "status": "pass", "detail": "True"}]}


def test_volumes_and_files(work):
    c = make_client(work)
    vroot = work / "volumes"
    (vroot / "STICK" / "DCIM" / "100").mkdir(parents=True)
    (vroot / "STICK" / "DCIM" / "100" / "clip1.mp4").write_bytes(b"x" * 100)
    (vroot / "STICK" / "DCIM" / "100" / "._clip1.mp4").write_bytes(b"x")
    (vroot / "STICK" / ".hidden.mp4").write_bytes(b"x")
    (vroot / "STICK" / "notes.txt").write_text("hi")
    (vroot / "STICK" / "deep" / "a" / "b" / "c").mkdir(parents=True)
    (vroot / "STICK" / "deep" / "a" / "b" / "c" / "far.mp4").write_bytes(b"x")
    (vroot / "Macintosh HD").symlink_to("/")
    vols = c.get("/api/volumes").json()
    assert [v["name"] for v in vols if v["name"] not in ("Sample videos", "Local exports (test)")] == ["STICK", "Work disk"]
    sample = [v for v in vols if v["name"] == "Sample videos"]
    assert all(not v["writable"] and not v["removable"] for v in sample)
    assert vols[0]["path"] == str(vroot / "STICK") and vols[0]["writable"] and vols[0]["free_bytes"] > 0
    assert vols[-1]["path"] == str(work)
    ents = c.get("/api/files", params={"root": vols[0]["path"], "depth": 3}).json()
    rels = {e["rel"]: e for e in ents}
    assert set(rels) == {"DCIM/100/clip1.mp4"}            # hidden, ._*, too deep, non-video: skipped
    assert rels["DCIM/100/clip1.mp4"]["video"] is True
    assert rels["DCIM/100/clip1.mp4"]["size"] == 100 and rels["DCIM/100/clip1.mp4"]["path"].startswith(vols[0]["path"])
    deep = c.get("/api/files", params={"root": vols[0]["path"], "depth": 5}).json()
    assert "deep/a/b/c/far.mp4" in {e["rel"] for e in deep}
    assert c.get("/api/files", params={"root": str(vroot / "nope")}).status_code == 404
    assert c.get("/api/files", params={"root": str(vroot / "STICK" / "notes.txt")}).status_code == 400
    assert c.get("/api/files", params={"root": str(vroot / "STICK"), "depth": 0}).status_code == 422


def test_source_preview_stream(work):
    c = make_client(work)
    d = work / "volumes" / "STICK"
    d.mkdir(parents=True)
    body = bytes(range(256)) * 40
    (d / "clip.mp4").write_bytes(body)
    (d / "clip.MOV").write_bytes(b"m" * 10)
    (d / "notes.txt").write_text("hi")
    r = c.get("/api/source", params={"path": str(d / "clip.mp4")})
    assert r.status_code == 200 and r.content == body and r.headers["content-type"] == "video/mp4"
    r = c.get("/api/source", params={"path": str(d / "clip.mp4")}, headers={"Range": "bytes=100-199"})
    assert r.status_code == 206 and r.content == body[100:200]                  # seeking in the <video> element
    assert c.get("/api/source", params={"path": str(d / "clip.MOV")}).headers["content-type"] == "video/quicktime"
    assert c.get("/api/source", params={"path": str(d / "notes.txt")}).json()["error"] == "not_a_video"
    assert c.get("/api/source", params={"path": str(d)}).status_code == 400
    assert c.get("/api/source", params={"path": str(d / "nope.mp4")}).status_code == 404
    for bad in ("/etc/passwd", str(d / ".." / ".." / ".." / "etc" / "hosts"), "relative.mp4"):
        assert c.get("/api/source", params={"path": bad}).status_code in (400, 403), bad
    assert make_client(work, cookies=False).get("/api/source", params={"path": str(d / "clip.mp4")}).status_code == 403


def test_probe(fx_work, work):
    c = make_client(work)
    clip = fx_work / "stick" / "fixture_clip.mp4"
    shutil.copy(clip, work / "stick" / "real.mp4")
    out = c.post("/api/probe", json={"paths": [str(work / "stick" / "real.mp4"), str(work / "stick" / "a.mp4"),
                                               str(work / "stick" / "missing.mp4")]}).json()
    assert out[0]["ok"] and (out[0]["width"], out[0]["height"], out[0]["n_frames"]) == (640, 360, 90)
    assert out[0]["has_audio"] and out[0]["fps"] == 30
    assert not out[1]["ok"] and out[1]["error"]
    assert not out[2]["ok"] and "not found" in out[2]["error"]
    assert c.post("/api/probe", json={"paths": []}).status_code == 422


def _clip(fx_work, work, name="real.mp4"):
    shutil.copy(fx_work / "stick" / "fixture_clip.mp4", work / "stick" / name)
    return str(work / "stick" / name)


def test_estimate_arithmetic(fx_work, work):
    c = make_client(work)
    p1, p2 = _clip(fx_work, work, "one.mp4"), _clip(fx_work, work, "two.mp4")
    s = Settings()
    body = {"paths": [p1, p2], "settings": s.model_dump(by_alias=True), "start_at": "2026-11-21T22:00:00+00:00"}
    est = c.post("/api/estimate", json=body).json()
    probe = quick_probe(p1)
    cal = eta.default_calibration()
    per = {st: eta.stage_seconds(st, probe, s, cal) for st in ("ingest", "motion", "detect", "track", "plan")}
    assert est["stages"] == ["ingest", "motion", "detect", "track", "plan"] and est["basis"] == "default"
    assert [f["n_frames"] for f in est["files"]] == [90, 90]
    for f in est["files"]:
        for st, v in per.items():
            assert f["stages"][st] == pytest.approx(v, abs=0.06), st
        assert f["total_s"] == pytest.approx(sum(per.values()), abs=0.3)
    assert est["total_s"] == pytest.approx(2 * sum(per.values()), abs=0.5)
    start, fin = dt.datetime.fromisoformat(est["start_at"]), dt.datetime.fromisoformat(est["finish_at"])
    assert (fin - start).total_seconds() == pytest.approx(est["total_s"], abs=1.0)
    # presets scale detect cost; switches zero stages
    t = c.post("/api/estimate", json={**body, "settings": {**body["settings"], "preset": "thorough"}}).json()
    assert t["files"][0]["stages"]["detect"] > est["files"][0]["stages"]["detect"] * 1.05   # 90 frames: per-file 5 s dominates
    assert t["total_s"] > est["total_s"]
    off = Settings()
    off.detect.enabled = off.motion.enabled = False
    z = c.post("/api/estimate", json={**body, "settings": off.model_dump(by_alias=True)}).json()
    assert z["files"][0]["stages"]["detect"] == z["files"][0]["stages"]["motion"] == z["files"][0]["stages"]["track"] == 0
    assert z["total_s"] < est["total_s"] / 2
    assert c.post("/api/estimate", json={**body, "start_at": "garbage"}).status_code == 422
    assert c.post("/api/estimate", json={**body, "paths": []}).status_code == 422


def test_estimate_uses_history_and_queue_ahead(fx_work, work, fake_stages):
    c = make_client(work)
    p = _clip(fx_work, work)
    s = Settings()
    body = {"paths": [p], "settings": s.model_dump(by_alias=True)}
    base = c.post("/api/estimate", json=body).json()
    for i in range(3):                                            # detect ran 2x slower than estimated, 3 times
        eta.record_history(work, f"j{i}", "detect", "balanced", 10.0, 10.0, 20.0)
    hist = c.post("/api/estimate", json=body).json()
    assert hist["basis"] == "default" and hist["history_factor"] == pytest.approx(2.0)
    assert hist["files"][0]["stages"]["detect"] == pytest.approx(2 * base["files"][0]["stages"]["detect"], abs=0.2)
    assert hist["files"][0]["stages"]["motion"] == base["files"][0]["stages"]["motion"]
    # default start = now + what is already queued
    r = c.post("/api/batches", json={"paths": [p], "settings": body["settings"], "name": "first"})
    assert r.status_code == 201
    second = c.post("/api/estimate", json=body).json()
    ahead = (dt.datetime.fromisoformat(second["start_at"]) - dt.datetime.now().astimezone()).total_seconds()
    assert ahead == pytest.approx(hist["total_s"], rel=0.05, abs=2)


def test_live_eta_from_progress_and_rescaling(fx_work, work, fake_stages):
    p1, p2 = _clip(fx_work, work, "one.mp4"), _clip(fx_work, work, "two.mp4")
    b = pipeline.create_batch([p1, p2], Settings(), work=work)
    j1, j2 = (JobPaths.for_id(j, work) for j in b.jobs)
    d1 = load_job(j1)
    probe = quick_probe(p1)
    cal = eta.default_calibration()
    est = {s: eta.stage_seconds(s, probe, d1.settings, cal) for s in ("ingest", "motion", "detect", "track", "plan")}

    def running(d):
        d.stages["ingest"].state = d.stages["motion"].state = "done"
        d.stages["detect"].state, d.stages["detect"].worker_pid = "running", os.getpid()
    update_job(j1, running)
    # 25 % done after 10 s -> rate 9 frames/s of 90 -> this stage will take 36 s in total, 26 s remaining
    atomic_write_json(j1.progress, ProgressDoc(job_id=j1.id, stage="detect", state="running", done=22.5, total=90,
                                               fraction=0.25, rate=2.25, updated=now_iso()))
    etas = etasvc.queue_eta(work, pipeline.list_job_docs(work))
    remaining_detect = (90 - 22.5) / 2.25
    ratio = (90 / 2.25) / est["detect"]
    ratio = min(4.0, max(0.25, ratio))
    expect1 = remaining_detect + est["track"] + est["plan"]               # track/plan are other stages: unscaled
    assert etas[j1.id] == pytest.approx(expect1, abs=0.2)
    expect2 = sum(est.values()) - est["detect"] + est["detect"] * ratio    # queued detect is rescaled by what we saw
    assert etas[j2.id] == pytest.approx(expect2, abs=0.5)
    c = make_client(work)
    bs = c.get(f"/api/batches/{b.id}").json()
    assert bs["eta_s"] == pytest.approx(etas[j1.id] + etas[j2.id], abs=0.2)
    j = c.get(f"/api/jobs/{j1.id}").json()
    assert j["summary"]["eta_s"] == pytest.approx(etas[j1.id], abs=0.2) and j["summary"]["finish_at"]
    assert j["progress"]["job_eta_s"] == pytest.approx(etas[j1.id], abs=0.2)
    fin = dt.datetime.fromisoformat(j["summary"]["finish_at"])
    assert (fin - dt.datetime.now().astimezone()).total_seconds() == pytest.approx(etas[j1.id], abs=3)


def test_calibration_endpoints(work):
    c = make_client(work)
    cal = c.get("/api/calibration").json()
    assert cal["source"] == "default" and "balanced" in cal["cost"]
    seen = []

    def fake_calibrate(w, sample, progress, cancel):
        assert w == work and sample is None
        for i in range(3):
            progress(i, 3, "step")
        seen.append(1)
    with registry.override(calibrate=fake_calibrate):
        r = c.post("/api/calibration/run")
        assert r.status_code == 202 and r.json() == {"started": True}
        c.app.state.ctx.bench_thread.join(10)
    assert seen and not (work / "bench.running").exists()
    assert c.app.state.ctx.bench_state["fraction"] == 1.0
    # busy worker -> 409
    b = pipeline.create_batch([str(work / "stick" / "a.mp4")], Settings(), work=work)
    j = JobPaths.for_id(b.jobs[0], work)
    update_job(j, lambda d: setattr(d.stages["ingest"], "state", "running"))
    assert c.post("/api/calibration/run").status_code == 409
    # the worker leaves the queue alone while a calibration marker of a live process exists
    update_job(j, lambda d: setattr(d.stages["ingest"], "state", "queued"))
    (work / "bench.running").write_text(str(os.getpid()))
    assert pipeline.claim_next(work) is None
    (work / "bench.running").unlink()
    assert pipeline.claim_next(work) is not None


def test_calibration_not_implemented_reported_over_state(work):
    c = make_client(work)

    def stub(*a):
        raise NotImplementedError("stub")
    with registry.override(calibrate=stub):
        assert c.post("/api/calibration/run").status_code == 202
        c.app.state.ctx.bench_thread.join(10)
    st = c.app.state.ctx.bench_state
    assert st["done"] and "not implemented" in st["error"]


# ------------------------------------------------------------------------------------------------ batches / jobs
def _settings():
    return Settings().model_dump(by_alias=True)


def test_batch_lifecycle(work, fake_stages):
    c = make_client(work)
    a, b = str(work / "stick" / "a.mp4"), str(work / "stick" / "b.mov")
    r = c.post("/api/batches", json={"name": "night 1", "paths": [a, b], "settings": _settings()})
    assert r.status_code == 201
    bs = r.json()
    assert bs["name"] == "night 1" and bs["state"] == "running" and len(bs["jobs"]) == 2
    assert [j["label"] for j in bs["jobs"]] == ["a.mp4", "b.mov"] and bs["jobs"][0]["status"] == "queued"
    assert bs["jobs"][0]["stages"]["detect"]["state"] == "queued" and bs["jobs"][0]["batch_id"] == bs["id"]
    assert c.get("/api/batches").json()[0]["id"] == bs["id"]
    assert c.get(f"/api/batches/{bs['id']}").json()["jobs"][1]["label"] == "b.mov"
    assert c.get("/api/batches/b_nope").status_code == 404
    jobs = c.get("/api/jobs").json()
    assert [j["label"] for j in jobs] == ["a.mp4", "b.mov"]
    assert c.get("/api/jobs", params={"batch": bs["id"]}).json() == jobs
    assert c.get("/api/jobs", params={"batch": "b_other"}).json() == []
    assert len(c.get("/api/jobs", params={"status": "queued"}).json()) == 2
    pipeline.run_worker(work, drain=True)
    assert c.get("/api/jobs", params={"status": "queued"}).json() == []
    assert {j["status"] for j in c.get("/api/jobs", params={"status": "review"}).json()} == {"review"}
    assert c.get(f"/api/batches/{bs['id']}").json()["state"] == "done"
    # cancel a second batch
    r = c.post("/api/batches", json={"paths": [a], "settings": _settings()}).json()
    r = c.post(f"/api/batches/{r['id']}/cancel")
    assert r.status_code == 200 and r.json()["state"] == "cancelled" and r.json()["jobs"][0]["status"] == "cancelled"
    assert c.post("/api/batches/b_nope/cancel").status_code == 404


def test_batch_not_started_then_start(work, fake_stages):
    c = make_client(work)
    r = c.post("/api/batches", json={"paths": [str(work / "stick" / "a.mp4")], "settings": _settings(), "start": False})
    bs = r.json()
    assert bs["jobs"][0]["stages"]["ingest"]["state"] == "pending"
    assert pipeline.claim_next(work) is None
    bs = c.post(f"/api/batches/{bs['id']}/start").json()
    assert bs["jobs"][0]["stages"]["ingest"]["state"] == "queued"


def test_batch_validation(work):
    c = make_client(work)
    a = str(work / "stick" / "a.mp4")
    (work / "stick" / "notes.txt").write_text("x")
    cases = [({"paths": [], "settings": _settings()}, 422), ({"paths": [a, a], "settings": _settings()}, 422),
             ({"paths": [str(work / "stick" / "notes.txt")], "settings": _settings()}, 422),
             ({"paths": [str(work / "stick")], "settings": _settings()}, 422),
             ({"paths": [str(work / "stick" / "gone.mp4")], "settings": _settings()}, 404),
             ({"paths": [a], "settings": {"threshold": 5}}, 422), ({"paths": [a]}, 422)]
    for body, code in cases:
        assert c.post("/api/batches", json=body).status_code == code, body
    assert c.get("/api/batches").json() == []


def test_delete_batch_removes_all_working_files(work, fake_stages):
    c = make_client(work)
    a, b = str(work / "stick" / "a.mp4"), str(work / "stick" / "b.mov")
    bs = c.post("/api/batches", json={"name": "doomed", "paths": [a, b], "settings": _settings()}).json()
    keep = c.post("/api/batches", json={"name": "kept", "paths": [a], "settings": _settings(), "start": False}).json()
    bid, jids = bs["id"], [j["id"] for j in bs["jobs"]]
    # confirmation required; unknown batch 404; refused (and nothing removed) while jobs are queued
    assert c.delete(f"/api/batches/{bid}").status_code == 400
    assert c.delete(f"/api/batches/{bid}", params={"confirm": "b_other"}).status_code == 400
    assert c.delete("/api/batches/b_nope", params={"confirm": "b_nope"}).status_code == 404
    r = c.delete(f"/api/batches/{bid}", params={"confirm": bid})
    assert r.status_code == 409 and r.json()["error"] == "batch_busy"
    assert all(JobPaths.for_id(j, work).root.exists() for j in jids)
    pipeline.run_worker(work, drain=True)
    assert all(JobPaths.for_id(j, work).log("ingest").exists() for j in jids)
    r = c.delete(f"/api/batches/{bid}", params={"confirm": bid})
    assert r.status_code == 204
    assert not any(JobPaths.for_id(j, work).root.exists() for j in jids)
    assert not (work / "batches" / f"{bid}.json").exists() and not (work / "batches" / f"{bid}.lock").exists()
    assert c.get(f"/api/batches/{bid}").status_code == 404
    assert [x["id"] for x in c.get("/api/batches").json()] == [keep["id"]]
    assert {j["id"] for j in c.get("/api/jobs").json()} == {keep["jobs"][0]["id"]}
    assert JobPaths.for_id(keep["jobs"][0]["id"], work).root.exists()
    assert (work / "stick" / "a.mp4").exists() and (work / "stick" / "b.mov").exists()   # originals untouched
    assert c.delete(f"/api/batches/{bid}", params={"confirm": bid}).status_code == 404


def test_delete_batch_sse_event(work, fake_stages):
    c = make_client(work)
    bs = c.post("/api/batches", json={"paths": [str(work / "stick" / "a.mp4")], "settings": _settings(),
                                      "start": False}).json()
    from videoredact.server.routes_jobs import _Cursor, collect_events
    ctx = c.app.state.ctx
    cur = _Cursor()
    first = b"".join(collect_events(ctx, cur))
    assert b"event: batch\n" in first and b"batch_deleted" not in first
    assert c.delete(f"/api/batches/{bs['id']}", params={"confirm": bs["id"]}).status_code == 204
    after = b"".join(collect_events(ctx, cur))
    assert b"event: batch_deleted\n" in after and bs["id"].encode() in after
    assert b"batch_deleted" not in b"".join(collect_events(ctx, cur))     # reported once


def test_job_detail_run_cancel_retry_purge(work, fake_stages):
    c = make_client(work)
    bs = c.post("/api/batches", json={"paths": [str(work / "stick" / "a.mp4")], "settings": _settings()}).json()
    jid = bs["jobs"][0]["id"]
    d = c.get(f"/api/jobs/{jid}").json()
    assert set(d) == {"job", "summary", "index", "progress"} and d["job"]["schema"] == "videoredact.job/1"
    assert d["index"] is None and d["summary"]["id"] == jid
    # run before overnight stages are done: 409 deps_not_done
    r = c.post(f"/api/jobs/{jid}/run", json={"stages": ["render"]})
    assert r.status_code == 409 and r.json()["error"] == "deps_not_done"
    assert c.post(f"/api/jobs/{jid}/run", json={"stages": ["bogus"]}).status_code == 422
    assert c.post(f"/api/jobs/{jid}/run", json={"stages": []}).status_code == 422
    # purge refused while queued
    assert c.delete(f"/api/jobs/{jid}", params={"confirm": jid}).status_code == 409
    assert c.delete(f"/api/jobs/{jid}").status_code == 400
    # cancel -> cancelled; retry -> queued; drain -> review
    r = c.post(f"/api/jobs/{jid}/cancel")
    assert r.status_code == 200 and r.json()["status"] == "cancelled"
    r = c.post(f"/api/jobs/{jid}/retry", json={})
    assert r.status_code == 200 and r.json()["stages"]["ingest"]["state"] == "queued"
    assert c.post(f"/api/jobs/{jid}/retry", json={"stage": "bogus"}).status_code == 422
    pipeline.run_worker(work, drain=True)
    assert c.get(f"/api/jobs/{jid}").json()["summary"]["status"] == "review"
    assert c.post(f"/api/jobs/{jid}/retry").status_code == 409                 # nothing to retry
    # interactive run: priority 10, deps (none missing)
    r = c.post(f"/api/jobs/{jid}/run", json={"stages": ["render", "verify"], "force": True})
    assert r.status_code == 200
    st = r.json()["stages"]
    assert st["render"]["state"] == st["verify"]["state"] == "queued" and st["render"]["priority"] == 10
    assert r.json()["status"] == "rendering"
    assert load_job(JobPaths.for_id(jid, work)).stages["render"].args == {"force": True}
    pipeline.run_worker(work, drain=True)
    assert c.get(f"/api/jobs/{jid}").json()["summary"]["stages"]["verify"]["state"] == "done"
    # logs + audit
    log = c.get(f"/api/jobs/{jid}/log/render", params={"tail": 2})
    assert log.status_code == 200 and log.headers["content-type"].startswith("text/plain")
    assert len(log.text.strip().splitlines()) == 2 and "done" in log.text
    assert c.get(f"/api/jobs/{jid}/log/export").text == ""
    assert c.get(f"/api/jobs/{jid}/log/nope").status_code == 404
    au = c.get(f"/api/jobs/{jid}/audit").json()
    assert au["ok"] is True and au["bad_seq"] is None and len(au["entries"]) == 7
    assert au["entries"][0]["event"] == "ingest.done" and au["entries"][0]["actor"] == "worker"
    # tampering shows up
    p = JobPaths.for_id(jid, work).audit
    p.write_text(p.read_text().replace("ingest.done", "ingest.edit"))
    au = c.get(f"/api/jobs/{jid}/audit").json()
    assert au["ok"] is False and au["bad_seq"] == 0
    # purge
    r = c.delete(f"/api/jobs/{jid}", params={"confirm": jid})
    assert r.status_code == 204 and not JobPaths.for_id(jid, work).root.exists()
    assert c.get(f"/api/jobs/{jid}").status_code == 404
    assert c.get(f"/api/batches/{bs['id']}").json()["jobs"] == []


def test_run_export_skipped_stage_and_busy(work, fake_stages):
    c = make_client(work)
    s = Settings()
    s.motion.enabled = False
    bs = c.post("/api/batches", json={"paths": [str(work / "stick" / "a.mp4")],
                                      "settings": s.model_dump(by_alias=True)}).json()
    jid = bs["jobs"][0]["id"]
    pipeline.run_worker(work, drain=True)
    r = c.post(f"/api/jobs/{jid}/run", json={"stages": ["motion"]})
    assert r.status_code == 409 and r.json()["error"] == "stage_skipped"
    j = JobPaths.for_id(jid, work)
    update_job(j, lambda d: setattr(d.stages["render"], "state", "running"))
    r = c.post(f"/api/jobs/{jid}/run", json={"stages": ["render"]})
    assert r.status_code == 409 and r.json()["error"] == "busy"


# ------------------------------------------------------------------------------------------------ events
def parse_sse(text: str) -> list[tuple[str, dict]]:
    out = []
    for block in text.split("\n\n"):
        ev = data = None
        for line in block.splitlines():
            if line.startswith("event: "):
                ev = line[7:]
            elif line.startswith("data: "):
                data = json.loads(line[6:])
        if ev:
            out.append((ev, data))
    return out


def iter_sse(lines):
    """(event, data) pairs from an iterator of SSE lines, read as they arrive (blocking)."""
    ev = data = None
    for line in lines:
        if line.startswith("event: "):
            ev = line[7:]
        elif line.startswith("data: "):
            data = json.loads(line[6:])
        elif line == "" and ev:
            yield ev, data
            ev = data = None


def test_sse_snapshot_and_changes(work, fake_stages):
    c = make_client(work)
    bs = c.post("/api/batches", json={"paths": [str(work / "stick" / "a.mp4")], "settings": _settings()}).json()
    jid = bs["jobs"][0]["id"]
    j = JobPaths.for_id(jid, work)
    update_job(j, lambda d: setattr(d.stages["ingest"], "state", "running"))
    atomic_write_json(j.progress, ProgressDoc(job_id=jid, stage="ingest", state="running", done=3, total=10,
                                              fraction=0.3, rate=1.0, msg="copy", updated=now_iso()))
    r = c.get("/api/events", params={"for": 0})                 # for=0: the snapshot only
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
    assert r.headers["cache-control"] == "no-store"
    evs = parse_sse(r.text)
    kinds = [e for e, _ in evs]
    assert kinds.count("worker") == 1 and "job" in kinds and "batch" in kinds and "progress" in kinds
    prog = next(d for e, d in evs if e == "progress")
    assert prog["job_id"] == jid and prog["fraction"] == 0.3 and "job_eta_s" in prog
    job_ev = next(d for e, d in evs if e == "job")
    assert job_ev["id"] == jid and job_ev["stages"]["ingest"]["state"] == "running"
    batch_ev = next(d for e, d in evs if e == "batch")
    assert batch_ev["id"] == bs["id"] and batch_ev["jobs"][0]["id"] == jid
    assert evs[0][0] == "worker"


def test_sse_streams_updates_while_open(work, fake_stages):
    c = make_client(work)
    bs = c.post("/api/batches", json={"paths": [str(work / "stick" / "a.mp4")], "settings": _settings()}).json()
    jid = bs["jobs"][0]["id"]
    j = JobPaths.for_id(jid, work)
    msgs = []
    with c.stream("GET", "/api/events", params={"for": 30}) as r:
        lines = r.iter_lines()
        for ev, d in iter_sse(lines):
            if ev == "job":
                msgs.append(d["stages"]["ingest"]["msg"])
                break                                            # initial snapshot received
        update_job(j, lambda d: setattr(d.stages["ingest"], "msg", "changed-later"))
        for ev, d in iter_sse(lines):                            # the write wakes the stream at once
            if ev == "job":
                msgs.append(d["stages"]["ingest"]["msg"])
                break
    assert msgs == ["", "changed-later"]                         # initial snapshot, then the change


def test_progress_polling_fallback(work, fake_stages):
    c = make_client(work)
    bs = c.post("/api/batches", json={"paths": [str(work / "stick" / "a.mp4")], "settings": _settings()}).json()
    jid = bs["jobs"][0]["id"]
    r = c.get("/api/progress").json()
    assert set(r) == {"jobs", "progress", "worker"} and r["progress"] == [] and r["jobs"][0]["id"] == jid
    j = JobPaths.for_id(jid, work)
    update_job(j, lambda d: setattr(d.stages["ingest"], "state", "running"))
    atomic_write_json(j.progress, ProgressDoc(job_id=jid, stage="ingest", state="running", done=3, total=10,
                                              fraction=0.3, updated=now_iso()))
    r = c.get("/api/progress").json()
    assert r["progress"][0]["fraction"] == 0.3 and r["jobs"][0]["status"] == "processing"
    assert r["worker"]["alive"] is False


def test_real_worker_progress_is_written_during_stage(work, fake_stages, monkeypatch):
    import threading
    from videoredact.common import notify
    from videoredact.pipeline import runner
    monkeypatch.setattr(runner._ProgressWriter, "MIN_INTERVAL_S", 0.0)     # no 1/s throttle: every step lands
    c = make_client(work)
    bs = c.post("/api/batches", json={"paths": [str(work / "stick" / "a.mp4")], "settings": _settings()}).json()
    jid = bs["jobs"][0]["id"]
    fakestages.BEHAVIOUR["ingest"] = {"steps": 3, "gate_from": 1}         # hold ingest after step 1 of 3
    gate = fakestages.gate("ingest")
    t = threading.Thread(target=pipeline.run_worker, args=(work, True), daemon=True)
    t.start()
    seen = []

    def mid_stage():
        p = c.get("/api/progress").json()["progress"]
        seen[:] = [x for x in p if x["stage"] == "ingest" and x["total"] == 3 and x["done"] >= 1]
        return bool(seen)
    try:
        assert notify.wait_for(mid_stage, 10)
    finally:
        gate.set()
        t.join(30)
    assert seen[0]["state"] == "running" and 0 < seen[0]["fraction"] < 1 and seen[0]["msg"].startswith("ingest")
    assert c.get(f"/api/jobs/{jid}").json()["progress"]["stage"] == "plan"       # last stage wrote final doc


def test_home_not_browsable(work):
    c = make_client(work)
    home = str(Path.home())
    assert c.get("/api/files", params={"root": home}).status_code == 403
    assert c.post("/api/probe", json={"paths": [home + "/x.mp4"]}).status_code == 403
