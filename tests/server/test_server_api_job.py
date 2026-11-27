"""REST API on the fixture jobs: media/range, plan edit/undo/redo, detections, frames, follow-*, review, verify, export."""
from __future__ import annotations

import json
import os
from pathlib import Path

import cv2
import numpy as np
import pytest

import fakestages
from conftest import make_client
from videoredact import pipeline
from videoredact.common.jobs import load_job, update_job
from videoredact.common.jsonio import atomic_write_json, read_json
from videoredact.common.log import audit_check
from videoredact.common.paths import JobPaths
from videoredact.pipeline import registry

FJ, MJ = "j_fixture0001", "j_manual0001"


def key_op(oid="t1", n=10, x=100.0):
    return {"op": "key", "id": oid, "key": [n, x, 100.0, x + 40.0, 150.0, "manual", 0.0]}


def strip_rev(p):
    return {k: v for k, v in p.items() if k != "rev"}


# ------------------------------------------------------------------------------------------------ media
def test_proxy_range_requests(fxc, fxw):
    size = (fxw / "jobs" / FJ / "proxy.mp4").stat().st_size
    r = fxc.get(f"/api/jobs/{FJ}/proxy.mp4")
    assert r.status_code == 200 and r.headers["content-type"] == "video/mp4" and len(r.content) == size
    assert r.headers["accept-ranges"] == "bytes" and r.headers["cache-control"] == "no-store"
    assert r.content[4:8] == b"ftyp"
    r = fxc.get(f"/api/jobs/{FJ}/proxy.mp4", headers={"Range": "bytes=0-99"})
    assert r.status_code == 206 and len(r.content) == 100 and r.headers["content-range"] == f"bytes 0-99/{size}"
    r2 = fxc.get(f"/api/jobs/{FJ}/proxy.mp4", headers={"Range": f"bytes={size - 50}-"})
    assert r2.status_code == 206 and len(r2.content) == 50 and r2.headers["content-range"] == f"bytes {size - 50}-{size - 1}/{size}"
    r3 = fxc.get(f"/api/jobs/{FJ}/proxy.mp4", headers={"Range": "bytes=-10"})
    assert r3.status_code == 206 and r3.content == r2.content[-10:]
    full = fxc.get(f"/api/jobs/{FJ}/proxy.mp4").content
    mid = fxc.get(f"/api/jobs/{FJ}/proxy.mp4", headers={"Range": "bytes=1000-1999"})
    assert mid.status_code == 206 and mid.content == full[1000:2000]
    assert fxc.get(f"/api/jobs/{FJ}/proxy.mp4", headers={"Range": f"bytes={size + 10}-"}).status_code == 416
    assert fxc.get(f"/api/jobs/{FJ}/proxy.mp4", headers={"Range": "bytes=abc"}).status_code in (400, 416)


def test_render_video_and_currency_header(fxc):
    r = fxc.get(f"/api/jobs/{FJ}/render.mp4", headers={"Range": "bytes=0-31"})
    assert r.status_code == 206 and r.headers["x-render-current"] == "1" and r.headers["content-type"] == "video/mp4"
    assert fxc.post(f"/api/jobs/{FJ}/plan/ops", json={"base_rev": 0, "ops": [key_op()]}).status_code == 200
    assert fxc.get(f"/api/jobs/{FJ}/render.mp4", headers={"Range": "bytes=0-3"}).headers["x-render-current"] == "0"


def test_missing_media_404(work, fake_stages):
    c = make_client(work)
    bs = c.post("/api/batches", json={"paths": [str(work / "stick" / "a.mp4")],
                                      "settings": {}}).json()
    jid = bs["jobs"][0]["id"]
    for p in ("proxy.mp4", "render.mp4", "index", "motion", "plan", "verify", "review"):
        r = c.get(f"/api/jobs/{jid}/{p}")
        if p == "review":
            assert r.json() == {"items": []}
        else:
            assert r.status_code == 404 and r.json()["error"], p
    assert c.get(f"/api/jobs/{jid}/detections").json() == {"frames": {}}
    assert c.post(f"/api/jobs/{jid}/plan/ops", json={"base_rev": 0, "ops": [key_op()]}).status_code == 404


def test_index_and_motion(fxc):
    ix = fxc.get(f"/api/jobs/{FJ}/index").json()
    assert ix["schema"] == "videoredact.index/1" and ix["n_frames"] == 90 and len(ix["pts"]) == 90
    mo = fxc.get(f"/api/jobs/{FJ}/motion").json()
    assert mo["schema"] == "videoredact.motion/1" and len(mo["T"]) == 90 and mo["cuts"] == [60]
    assert fxc.get(f"/api/jobs/{MJ}/index").status_code == 200
    r = fxc.get(f"/api/jobs/{MJ}/motion")
    assert r.status_code == 404 and r.json()["error"] == "no_motion"          # motion skipped
    d = fxc.get(f"/api/jobs/{MJ}").json()
    assert d["summary"]["stages"]["motion"]["state"] == "skipped" and d["index"]["n_frames"] == 90
    assert d["summary"]["n_frames"] == 90 and d["summary"]["plan_rev"] == 0 and d["summary"]["verify_status"] == "pass"


# ------------------------------------------------------------------------------------------------ plan edits
def test_plan_get_etag(fxc):
    r = fxc.get(f"/api/jobs/{FJ}/plan")
    assert r.status_code == 200 and r.headers["etag"] == '"rev-0"'
    assert r.json()["schema"] == "videoredact.plan/1" and r.json()["rev"] == 0
    assert r.headers["x-can-undo"] == "0" and r.headers["x-can-redo"] == "0"
    assert {o["id"] for o in r.json()["objects"]} >= {"t1", "m1", "m2", "m3"}
    r2 = fxc.get(f"/api/jobs/{FJ}/plan", headers={"If-None-Match": '"rev-0"'})
    assert r2.status_code == 304 and r2.content == b""
    fxc.post(f"/api/jobs/{FJ}/plan/ops", json={"base_rev": 0, "ops": [key_op()]})
    r3 = fxc.get(f"/api/jobs/{FJ}/plan", headers={"If-None-Match": '"rev-0"'})
    assert r3.status_code == 200 and r3.headers["etag"] == '"rev-1"' and r3.headers["x-can-undo"] == "1"


def test_plan_ops_undo_redo_cycle(fxc, fxw):
    job = JobPaths.for_id(FJ, fxw)
    p0 = fxc.get(f"/api/jobs/{FJ}/plan").json()
    r = fxc.post(f"/api/jobs/{FJ}/plan/ops", json={"base_rev": 0, "ops": [key_op(), {"op": "set", "id": "t1", "label": "A"}],
                                                   "actor_note": "drag"})
    assert r.status_code == 200
    b = r.json()
    assert b["rev"] == 1 and b["changed"] == ["t1"] and b["can_undo"] and not b["can_redo"] and len(b["plan_sha256"]) == 64
    p1 = fxc.get(f"/api/jobs/{FJ}/plan").json()
    t1 = next(o for o in p1["objects"] if o["id"] == "t1")
    assert p1["rev"] == 1 and t1["label"] == "A" and [10, 100.0, 100.0, 140.0, 150.0, "manual", 0.0] in t1["keys"]
    from videoredact.common.jsonio import sha256_json
    assert sha256_json(p1) == b["plan_sha256"]
    # second edit, then undo twice, redo once, new edit kills redo
    r = fxc.post(f"/api/jobs/{FJ}/plan/ops", json={"base_rev": 1, "ops": [{"op": "bulk_set", "ids": ["t1", "t2"], "enabled": False}]})
    assert r.json()["rev"] == 2
    u = fxc.post(f"/api/jobs/{FJ}/plan/undo", json={"base_rev": 2}).json()
    assert u["rev"] == 3 and u["can_undo"] and u["can_redo"]
    assert strip_rev(fxc.get(f"/api/jobs/{FJ}/plan").json()) == strip_rev(p1)
    u = fxc.post(f"/api/jobs/{FJ}/plan/undo", json={"base_rev": 3}).json()
    assert u["rev"] == 4 and not u["can_undo"] and u["can_redo"]
    assert strip_rev(fxc.get(f"/api/jobs/{FJ}/plan").json()) == strip_rev(p0)         # exact restoration
    assert fxc.post(f"/api/jobs/{FJ}/plan/undo", json={"base_rev": 4}).json() == {
        "error": "nothing_to_undo", "detail": ""}
    rd = fxc.post(f"/api/jobs/{FJ}/plan/redo", json={"base_rev": 4}).json()
    assert rd["rev"] == 5 and rd["can_undo"] and rd["can_redo"]
    assert strip_rev(fxc.get(f"/api/jobs/{FJ}/plan").json()) == strip_rev(p1)
    # undo after redo goes back again
    assert fxc.post(f"/api/jobs/{FJ}/plan/undo", json={"base_rev": 5}).json()["rev"] == 6
    assert strip_rev(fxc.get(f"/api/jobs/{FJ}/plan").json()) == strip_rev(p0)
    r = fxc.post(f"/api/jobs/{FJ}/plan/redo", json={"base_rev": 6}).json()
    assert r["rev"] == 7
    r = fxc.post(f"/api/jobs/{FJ}/plan/ops", json={"base_rev": 7, "ops": [{"op": "set", "id": "t2", "label": "new"}]}).json()
    assert r["rev"] == 8 and r["can_undo"] and not r["can_redo"]
    assert fxc.post(f"/api/jobs/{FJ}/plan/redo", json={"base_rev": 8}).json()["error"] == "nothing_to_redo"
    # log + audit
    lines = [json.loads(x) for x in job.plan_ops.read_text().splitlines()]
    assert [e["rev"] for e in lines] == list(range(1, 9)) and lines[0]["actor"] == "ui" and lines[0]["note"] == "drag"
    assert lines[2]["undone_of"] == 2 and lines[4]["redone_of"] == 4 and "inverse" in lines[0] and "t" in lines[0]
    ok, _ = audit_check(job.audit)
    ev = [json.loads(x)["event"] for x in job.audit.read_text().splitlines()]
    assert ok and ev.count("plan.ops") == 3 and ev.count("plan.undo") == 5
    # undo history survives a server restart (replayed from plan.ops.jsonl)
    fresh = make_client(fxw)
    h = fresh.get(f"/api/jobs/{FJ}/plan")
    assert h.headers["x-can-undo"] == "1" and h.headers["x-can-redo"] == "0"
    assert fresh.post(f"/api/jobs/{FJ}/plan/undo", json={"base_rev": 8}).json()["rev"] == 9


def test_plan_revision_conflict(fxc):
    assert fxc.post(f"/api/jobs/{FJ}/plan/ops", json={"base_rev": 0, "ops": [key_op()]}).status_code == 200
    r = fxc.post(f"/api/jobs/{FJ}/plan/ops", json={"base_rev": 0, "ops": [key_op(n=11)]})
    assert r.status_code == 409 and r.json() == {"error": "stale_rev", "detail": "1"}
    assert fxc.post(f"/api/jobs/{FJ}/plan/undo", json={"base_rev": 0}).status_code == 409
    assert fxc.post(f"/api/jobs/{FJ}/plan/redo", json={"base_rev": 5}).json()["error"] == "stale_rev"
    assert fxc.get(f"/api/jobs/{FJ}/plan").json()["rev"] == 1                       # rejected edit changed nothing


def test_plan_ops_validation(fxc):
    bad = [
        {"op": "key", "id": "nope", "key": [10, 1.0, 1.0, 5.0, 5.0, "manual", 0.0]},                  # unknown object
        {"op": "key", "id": "t1", "key": [500, 1.0, 1.0, 5.0, 5.0, "manual", 0.0]},                  # frame outside
        {"op": "key", "id": "t1", "key": [10, 9.0, 9.0, 5.0, 5.0, "manual", 0.0]},                   # empty box
        {"op": "del_key", "id": "m1", "n": 5},                                                       # last key
        {"op": "span", "id": "t1", "n0": 50, "n1": 10},
        {"op": "split", "id": "t1", "n": 5000, "new_id": "t99"},
    ]
    for op in bad:
        r = fxc.post(f"/api/jobs/{FJ}/plan/ops", json={"base_rev": 0, "ops": [op]})
        assert r.status_code == 422 and r.json()["error"] in ("invalid_op", "validation"), op
    assert fxc.post(f"/api/jobs/{FJ}/plan/ops", json={"base_rev": 0, "ops": [{"op": "frobnicate"}]}).status_code == 422
    assert fxc.post(f"/api/jobs/{FJ}/plan/ops", json={"base_rev": 0, "ops": []}).status_code == 422
    assert fxc.post(f"/api/jobs/{FJ}/plan/ops", json={"ops": [key_op()]}).status_code == 422
    # atomic: one bad op in a batch rejects all of them
    r = fxc.post(f"/api/jobs/{FJ}/plan/ops", json={"base_rev": 0, "ops": [key_op(), bad[0]]})
    assert r.status_code == 422 and fxc.get(f"/api/jobs/{FJ}/plan").json()["rev"] == 0


def test_plan_ops_new_region_with_server_allocated_id(fxc):
    obj = {"id": "m?", "cls": "region", "origin": "manual", "keys": [[5, 10.0, 10.0, 60.0, 60.0, "manual", 0.0]],
           "span": [0, 30], "follow": "none", "label": "new"}
    r = fxc.post(f"/api/jobs/{FJ}/plan/ops", json={"base_rev": 0, "ops": [{"op": "put", "object": obj}]}).json()
    assert r["changed"] == ["m4"]                                  # existing m1..m3 -> m4
    r = fxc.post(f"/api/jobs/{FJ}/plan/ops", json={"base_rev": 1, "ops": [{"op": "put", "object": obj}]}).json()
    assert r["changed"] == ["m5"]
    plan = fxc.get(f"/api/jobs/{FJ}/plan").json()
    assert [o["id"] for o in plan["objects"]][-2:] == ["m4", "m5"]
    r = fxc.post(f"/api/jobs/{FJ}/plan/undo", json={"base_rev": 2}).json()
    assert [o["id"] for o in fxc.get(f"/api/jobs/{FJ}/plan").json()["objects"]][-1] == "m4"
    # follow-scene responses allocate beyond what was handed out
    r1 = fxc.post(f"/api/jobs/{FJ}/follow-scene", json={"n": 10, "box": [10, 10, 50, 50]}).json()
    r2 = fxc.post(f"/api/jobs/{FJ}/follow-scene", json={"n": 10, "box": [10, 10, 50, 50]}).json()
    assert r1["object"]["id"] != r2["object"]["id"] and r1["object"]["id"] not in ("m1", "m2", "m3", "m4")


def test_ops_make_downstream_stale(fxc, fxw):
    job = JobPaths.for_id(FJ, fxw)
    assert load_job(job).status == "verified"
    s = fxc.get(f"/api/jobs/{FJ}").json()["summary"]
    assert s["verify_status"] == "pass" and s["plan_rev"] == 0
    fxc.post(f"/api/jobs/{FJ}/plan/ops", json={"base_rev": 0, "ops": [key_op()]})
    d = load_job(job)
    assert d.stages["render"].state == d.stages["verify"].state == "stale" and d.status == "review"
    s = fxc.get(f"/api/jobs/{FJ}").json()["summary"]
    assert s["plan_rev"] == 1 and s["verify_status"] == "stale"
    r = fxc.get(f"/api/jobs/{FJ}/verify")
    assert r.status_code == 200 and r.headers["x-verify-current"] == "0"


def test_split_and_span_ops_roundtrip(fxc):
    p0 = fxc.get(f"/api/jobs/{FJ}/plan").json()
    r = fxc.post(f"/api/jobs/{FJ}/plan/ops", json={"base_rev": 0, "ops": [
        {"op": "split", "id": "t1", "n": 20, "new_id": "t1b"}, {"op": "span", "id": "t3", "n0": 62, "n1": 80}]})
    assert r.status_code == 200 and "t1b" in r.json()["changed"]
    assert "t1b" in [o["id"] for o in fxc.get(f"/api/jobs/{FJ}/plan").json()["objects"]]
    fxc.post(f"/api/jobs/{FJ}/plan/undo", json={"base_rev": 1})
    assert strip_rev(fxc.get(f"/api/jobs/{FJ}/plan").json()) == strip_rev(p0)


# ------------------------------------------------------------------------------------------------ detections
def test_detections(fxc):
    d = fxc.get(f"/api/jobs/{FJ}/detections").json()["frames"]
    assert d and all(isinstance(k, str) for k in d) and all(len(b) == 6 for v in d.values() for b in v)
    n_all = len(d)
    sub = fxc.get(f"/api/jobs/{FJ}/detections", params={"from": 10, "to": 20}).json()["frames"]
    assert sub and all(10 <= int(n) <= 20 for n in sub) and len(sub) < n_all
    lo = fxc.get(f"/api/jobs/{FJ}/detections", params={"min": 0.1, "max": 0.3}).json()["frames"]
    assert all(0.1 <= b[4] <= 0.3 for v in lo.values() for b in v)
    hi = fxc.get(f"/api/jobs/{FJ}/detections", params={"min": 0.5}).json()["frames"]
    assert all(b[4] >= 0.5 for v in hi.values() for b in v)
    assert [int(k) for k in d] == sorted(int(k) for k in d)
    assert fxc.get(f"/api/jobs/{MJ}/detections").json() == {"frames": {}}          # detect skipped: tolerated


# ------------------------------------------------------------------------------------------------ frames
def fake_preview(job, n, mode):
    img = np.zeros((360, 640, 3), np.uint8)
    img[..., 0] = (n * 2) % 256
    img[..., 1] = 200 if mode == "source" else 50
    img[100:200, 300:400, 2] = 255
    return img


def decode(buf: bytes):
    return cv2.imdecode(np.frombuffer(buf, np.uint8), cv2.IMREAD_COLOR)


def test_frame_png(fxc):
    assert fxc.get(f"/api/jobs/{FJ}/frame/5.png").status_code == 200                 # real render.preview_frame
    seen = []

    def spy(job, n, mode):
        seen.append((job.id, n, mode))
        return fake_preview(job, n, mode)
    with registry.override(preview_frame=spy):
        r = fxc.get(f"/api/jobs/{FJ}/frame/5.png")
        assert r.status_code == 200 and r.headers["content-type"] == "image/png" and r.headers["cache-control"] == "no-store"
        img = decode(r.content)
        assert img.shape == (360, 640, 3) and seen[-1] == (FJ, 5, "final")
        assert img[0, 0, 1] == 50 and img[0, 0, 2] == 10                       # mode final; RGB -> PNG keeps channels
        assert fxc.get(f"/api/jobs/{FJ}/frame/5.png", params={"mode": "source"}).status_code == 200
        assert seen[-1][2] == "source"
        c = decode(fxc.get(f"/api/jobs/{FJ}/frame/5.png", params={"crop": "300,100,400,200"}).content)
        assert c.shape == (100, 100, 3) and (c[..., 0] == 255).all()
        w = decode(fxc.get(f"/api/jobs/{FJ}/frame/5.png", params={"w": 320}).content)
        assert w.shape == (180, 320, 3)
        cw = decode(fxc.get(f"/api/jobs/{FJ}/frame/5.png", params={"crop": "300,100,400,200", "w": 200}).content)
        assert cw.shape == (200, 200, 3)
        assert fxc.get(f"/api/jobs/{FJ}/frame/90.png").status_code == 404
        assert fxc.get(f"/api/jobs/{FJ}/frame/-1.png").status_code in (404, 422)
        assert fxc.get(f"/api/jobs/{FJ}/frame/5.png", params={"mode": "x"}).status_code == 422
        assert fxc.get(f"/api/jobs/{FJ}/frame/5.png", params={"crop": "a,b"}).status_code == 422
        assert fxc.get(f"/api/jobs/{FJ}/frame/5.png", params={"crop": "10,10,10,50"}).status_code == 422
        assert fxc.get(f"/api/jobs/{FJ}/frame/5.png", params={"w": 2}).status_code == 422


def fake_thumb_frame(job, n):
    return fake_preview(job, n, "source")


def test_thumb(fxc):
    with registry.override(thumb_frame=fake_thumb_frame):
        r = fxc.get(f"/api/jobs/{FJ}/thumb/t1.jpg")
        assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg"
        again = fxc.get(f"/api/jobs/{FJ}/thumb/t1.jpg", headers={"If-None-Match": r.headers["etag"]})
        assert again.status_code == 304 and again.headers["etag"] == r.headers["etag"]
        im = decode(r.content)
        assert max(im.shape[:2]) <= 128 and min(im.shape[:2]) >= 8
        r2 = fxc.get(f"/api/jobs/{FJ}/thumb/t1.jpg", params={"n": 12})
        assert r2.status_code == 200
        assert fxc.get(f"/api/jobs/{FJ}/thumb/zzz.jpg").status_code == 404
        assert fxc.get(f"/api/jobs/{FJ}/thumb/t1.jpg", params={"n": 999}).status_code == 404
        assert fxc.get(f"/api/jobs/{MJ}/thumb/m1.jpg").status_code == 200          # manual job object (motion path)


def test_thumbs_are_one_sweep_in_frame_order(fxc, fxw):
    """With no thumbnails on disk (the fixture plan was not made by the plan stage), the first thumbnail request
    queues every object's default thumbnail; one worker decodes each needed frame once, in increasing order, and
    later requests are served from memory without decoding."""
    from videoredact.server import thumbs
    plan = read_json(fxw / "jobs" / FJ / "plan.json")
    mids = {o["id"]: o["keys"][len(o["keys"]) // 2][0] for o in plan["objects"]}
    seen = []

    def spy(job, n):
        seen.append(n)
        return fake_thumb_frame(job, n)
    with registry.override(thumb_frame=spy):
        jt = thumbs.for_job(JobPaths.for_id(FJ, fxw))
        last = max(mids, key=mids.get)
        assert fxc.get(f"/api/jobs/{FJ}/thumb/{last}.jpg").status_code == 200
        for oid in mids:
            assert fxc.get(f"/api/jobs/{FJ}/thumb/{oid}.jpg").status_code == 200
        with jt.cond:
            assert jt.cond.wait_for(lambda: jt.worker is None, 5)
    assert len(mids) > 1 and seen == sorted(set(mids.values()))
    thumbs.forget()
    seen.clear()                                    # a fresh server process: served from <job>/thumbs, no decoding
    with registry.override(thumb_frame=spy):
        assert fxc.post(f"/api/jobs/{FJ}/thumbs").status_code == 204
        for oid in mids:
            assert fxc.get(f"/api/jobs/{FJ}/thumb/{oid}.jpg").status_code == 200
    assert seen == []
    thumbs.forget()


# ------------------------------------------------------------------------------------------------ follow-*
def test_follow_scene(fxc):
    body = {"n": 10, "box": [20, 20, 80, 70]}
    r = fxc.post(f"/api/jobs/{FJ}/follow-scene", json=body)
    assert r.status_code == 200
    o = r.json()["object"]
    assert o["id"] == "m4" and o["origin"] == "manual" and o["follow"] == "scene" and o["cls"] == "region"
    assert o["keys"] == [[10, 20.0, 20.0, 80.0, 70.0, "manual", 0.0]] and o["span"] == [0, 59]      # shot 0 (cut at 60)
    assert r.json()["lost"] == [] and r.json()["stopped"] == {}
    o2 = fxc.post(f"/api/jobs/{FJ}/follow-scene", json={**body, "n": 70, "cls": "face", "style": "solid"}).json()["object"]
    assert o2["span"] == [60, 89] and o2["cls"] == "face" and o2["style"] == "solid"
    o3 = fxc.post(f"/api/jobs/{FJ}/follow-scene", json={**body, "n0": 5, "n1": 40}).json()["object"]
    assert o3["span"] == [5, 40]
    # not in the plan until the client PUTs it
    assert "m4" not in [x["id"] for x in fxc.get(f"/api/jobs/{FJ}/plan").json()["objects"]]
    ops = fxc.post(f"/api/jobs/{FJ}/plan/ops", json={"base_rev": 0, "ops": [{"op": "put", "object": o}]})
    assert ops.status_code == 200 and ops.json()["changed"] == ["m4"]
    for bad in ({"n": 10, "box": [20, 20, 10, 70]}, {"n": 500, "box": [1, 1, 5, 5]}, {"n": 10, "box": [1, 1, 5, 5], "n0": 20},
                {"n": 10, "box": [1, 1, 5, 5], "n1": 5000}, {"n": 10}):
        assert fxc.post(f"/api/jobs/{FJ}/follow-scene", json=bad).status_code == 422, bad
    r = fxc.post(f"/api/jobs/{MJ}/follow-scene", json=body)
    assert r.status_code == 409 and r.json()["error"] == "no_motion"


def test_follow_object(fxc):
    calls = []

    def fake_follow(job, n, box, direction, max_s, progress, cancel):
        calls.append((job.id, n, tuple(box), direction, max_s))
        return ([[n, *box, "manual", 0.0], [n + 5, box[0] + 5, box[1], box[2] + 5, box[3], "prop", 0.0]], [n + 9],
                {"forward": "lost", "backward": "end"})
    with registry.override(follow_object=fake_follow):
        r = fxc.post(f"/api/jobs/{FJ}/follow-object", json={"n": 20, "box": [100, 100, 140, 150], "direction": "forward",
                                                             "max_s": 4})
        assert r.status_code == 200
        b = r.json()
        o = b["object"]
        assert calls == [(FJ, 20, (100.0, 100.0, 140.0, 150.0), "forward", 4.0)]
        assert o["id"] == "m4" and o["origin"] == "follow_object" and o["follow"] == "object" and o["cls"] == "face"
        assert [k[5] for k in o["keys"]] == ["manual", "prop"] and b["lost"] == [29]
        assert b["stopped"] == {"forward": "lost", "backward": "end"}
        r = fxc.post(f"/api/jobs/{MJ}/follow-object", json={"n": 20, "box": [100, 100, 140, 150], "cls": "region"})
        assert r.status_code == 200 and r.json()["object"]["cls"] == "region"          # works without motion
        for bad in ({"n": 20, "box": [1, 1, 0, 0]}, {"n": 91, "box": [1, 1, 5, 5]}, {"n": 5, "box": [1, 1, 5, 5], "max_s": 600},
                    {"n": 5, "box": [1, 1, 5, 5], "direction": "sideways"}):
            assert fxc.post(f"/api/jobs/{FJ}/follow-object", json=bad).status_code == 422, bad
    with registry.override(follow_object=lambda *a: ([], [], {})):
        assert fxc.post(f"/api/jobs/{FJ}/follow-object", json={"n": 20, "box": [1, 1, 5, 5]}).status_code == 409
    r = fxc.post(f"/api/jobs/{FJ}/follow-object", json={"n": 20, "box": [40, 40, 80, 80]})
    assert r.status_code != 501, r.text                                            # real track.follow_object


# ------------------------------------------------------------------------------------------------ review / verify
def test_review_list_and_visit(fxc, fxw):
    job = JobPaths.for_id(FJ, fxw)
    rep = read_json(job.verify_report)
    rep["residuals"] = [{"n": 40, "box": [1.0, 2.0, 30.0, 40.0], "score": 0.91, "covered": 0.2}]
    atomic_write_json(job.verify_report, rep)
    items = fxc.get(f"/api/jobs/{FJ}/review").json()["items"]
    assert [i["id"] for i in items] == ["res-40-1-2", "r1", "r2", "r3", "r4"]       # P0 first, then P1 by frame, P2, P3
    assert items[0]["prio"] == "P0" and items[0]["kind"] == "residual" and items[0]["box"] == [1.0, 2.0, 30.0, 40.0]
    assert all(i["visited"] is False and i["resolution"] is None for i in items)
    assert fxc.post(f"/api/jobs/{FJ}/review/visit", json={"item_id": "nope"}).status_code == 404
    assert fxc.post(f"/api/jobs/{FJ}/review/visit", json={"item_id": "r1"}).json() == {"ok": True}
    assert fxc.post(f"/api/jobs/{FJ}/review/visit", json={"item_id": "r2", "resolution": "accepted"}).json() == {"ok": True}
    assert fxc.post(f"/api/jobs/{FJ}/review/visit", json={"item_id": "r3", "resolution": "bogus"}).status_code == 422
    items = {i["id"]: i for i in fxc.get(f"/api/jobs/{FJ}/review").json()["items"]}
    assert items["r1"]["visited"] and items["r1"]["resolution"] is None
    assert items["r2"]["visited"] and items["r2"]["resolution"] == "accepted" and not items["r3"]["visited"]
    st = read_json(job.review_state)
    assert st["schema"] == "videoredact.review_state/1" and set(st["visited"]) == {"r1", "r2"}
    assert st["resolved"]["r2"]["resolution"] == "accepted"
    ev = [json.loads(x) for x in job.audit.read_text().splitlines()]
    assert [e["args"]["item"] for e in ev if e["event"] == "review.visit"] == ["r1", "r2"] and audit_check(job.audit)[0]
    r = fxc.post(f"/api/jobs/{FJ}/review/visit", json={"item_id": "res-40-1-2", "resolution": "not_sensitive", "reason": "mannequin"})
    assert r.status_code == 200
    assert read_json(job.review_state)["resolved"]["res-40-1-2"]["reason"] == "mannequin"
    assert fxc.get(f"/api/jobs/{MJ}/review").json() == {"items": []}


def test_verify_endpoint(fxc):
    r = fxc.get(f"/api/jobs/{FJ}/verify")
    assert r.status_code == 200 and r.headers["x-verify-current"] == "1"
    assert r.json()["schema"] == "videoredact.verify/1" and r.json()["status"] == "pass"
    assert fxc.get(f"/api/jobs/{MJ}/verify").headers["x-verify-current"] == "1"


# ------------------------------------------------------------------------------------------------ export
def _visit_p1(c):
    for i in ("r1", "r2"):
        assert c.post(f"/api/jobs/{FJ}/review/visit", json={"item_id": i}).status_code == 200


def test_export_gate_and_queueing(fxc, fxw, fake_stages):
    dest = fxw / "stick"
    body = {"dest_dir": str(dest), "name": "out1", "include_report": True}
    r = fxc.post(f"/api/jobs/{FJ}/export", json=body)
    assert r.status_code == 409 and r.json()["error"] == "export_gate" and "P1" in r.json()["detail"]
    _visit_p1(fxc)
    r = fxc.post(f"/api/jobs/{FJ}/export", json=body)
    assert r.status_code == 200 and r.json()["stages"]["export"]["state"] == "queued"
    assert r.json()["stages"]["export"]["priority"] == 10 and r.json()["status"] == "verified"   # derive_status order
    assert load_job(JobPaths.for_id(FJ, fxw)).stages["export"].args == {
        "dest_dir": str(dest.resolve()), "name": "out1", "include_report": True, "override_verify": False}
    assert fxc.post(f"/api/jobs/{FJ}/export", json=body).status_code == 200          # idempotent while queued
    pipeline.run_worker(fxw, drain=True)
    assert load_job(JobPaths.for_id(FJ, fxw)).stages["export"].state == "done"
    assert fakestages.CALLS == [(FJ, "export")]                                       # render/verify were current
    assert json.loads((fxw / "jobs" / FJ / "fake" / "export.txt").read_text())["args"]["name"] == "out1"


def test_export_after_edit_requeues_render_and_verify(fxc, fxw, fake_stages):
    _visit_p1(fxc)
    fxc.post(f"/api/jobs/{FJ}/plan/ops", json={"base_rev": 0, "ops": [key_op()]})
    r = fxc.post(f"/api/jobs/{FJ}/export", json={"dest_dir": str(fxw / "stick")})
    assert r.status_code == 200
    assert [s for s in ("render", "verify", "export") if r.json()["stages"][s]["state"] == "queued"] == ["render", "verify", "export"]
    pipeline.run_worker(fxw, drain=True)
    assert [c[1] for c in fakestages.CALLS] == ["render", "verify", "export"]         # dependency order


def test_export_gate_blocks_on_failed_report_and_open_p0(fxc, fxw, fake_stages):
    _visit_p1(fxc)
    job = JobPaths.for_id(FJ, fxw)
    rep = read_json(job.verify_report)
    atomic_write_json(job.verify_report, {**rep, "status": "fail"})
    r = fxc.post(f"/api/jobs/{FJ}/export", json={"dest_dir": str(fxw / "stick")})
    assert r.status_code == 409 and "FAIL" in r.json()["detail"]
    r = fxc.post(f"/api/jobs/{FJ}/export", json={"dest_dir": str(fxw / "stick"), "override_verify": True})
    assert r.status_code == 200 and load_job(job).stages["export"].args["override_verify"] is True
    fxc.post(f"/api/jobs/{FJ}/cancel")
    rep["residuals"] = [{"n": 3, "box": [1.0, 1.0, 9.0, 9.0], "score": 0.9, "covered": 0.1}]
    atomic_write_json(job.verify_report, rep)
    r = fxc.post(f"/api/jobs/{FJ}/export", json={"dest_dir": str(fxw / "stick")})
    assert r.status_code == 409 and "P0" in r.json()["detail"]
    fxc.post(f"/api/jobs/{FJ}/review/visit", json={"item_id": "res-3-1-1", "resolution": "not_sensitive", "reason": "poster"})
    assert fxc.post(f"/api/jobs/{FJ}/export", json={"dest_dir": str(fxw / "stick")}).status_code == 200


def test_export_validation(fxc, fxw):
    _visit_p1(fxc)
    stick = str(fxw / "stick")
    cases = [({"dest_dir": str(fxw / "stick" / "nope")}, 404), ({"dest_dir": str(fxw / "stick" / "fixture_clip.mp4")}, 422),
             ({"dest_dir": stick, "name": "../evil"}, 422), ({"dest_dir": stick, "name": "a b"}, 422),
             ({"dest_dir": stick, "name": ".hidden"}, 422), ({"dest_dir": "/etc"}, 403), ({"dest_dir": ""}, 400),
             ({"name": "x"}, 422)]
    for body, code in cases:
        assert fxc.post(f"/api/jobs/{FJ}/export", json=body).status_code == code, body
    r = fxc.post(f"/api/jobs/{FJ}/run", json={"stages": ["export"], "args": {"dest_dir": "/etc"}})
    assert r.status_code == 403                                                        # run cannot bypass the checks


def test_export_requires_overnight_done(work, fake_stages):
    c = make_client(work)
    bs = c.post("/api/batches", json={"paths": [str(work / "stick" / "a.mp4")], "settings": {}}).json()
    r = c.post(f"/api/jobs/{bs['jobs'][0]['id']}/export", json={"dest_dir": str(work / "stick")})
    assert r.status_code == 409 and r.json()["error"] == "deps_not_done"


def test_concurrent_ops_one_winner(fxc):
    from concurrent.futures import ThreadPoolExecutor

    def post(i):
        return fxc.post(f"/api/jobs/{FJ}/plan/ops", json={"base_rev": 0, "ops": [key_op(n=10 + i)]}).status_code
    with ThreadPoolExecutor(8) as ex:
        codes = sorted(ex.map(post, range(8)))
    assert codes == [200] + [409] * 7
    assert fxc.get(f"/api/jobs/{FJ}/plan").json()["rev"] == 1


def test_not_sensitive_requires_reason(fxc):
    iid = fxc.get(f"/api/jobs/{FJ}/review").json()["items"][0]["id"]
    for body in ({}, {"reason": "  "}):
        r = fxc.post(f"/api/jobs/{FJ}/review/visit", json={"item_id": iid, "resolution": "not_sensitive", **body})
        assert r.status_code == 422


def test_export_dest_must_be_volume(fxc, fxw):
    home = str(Path.home())
    assert fxc.post(f"/api/jobs/{FJ}/export", json={"dest_dir": home}).status_code == 403
    assert fxc.post(f"/api/jobs/{FJ}/export", json={"dest_dir": str(fxw)}).status_code == 403
