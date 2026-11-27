"""track / draft_plan / follow_object / detect-schedule on the fixture job (synthetic clip, no models)."""
from __future__ import annotations

import shutil

import numpy as np
import pytest

from videoredact.common import presets
from videoredact.common.jsonio import atomic_write_json, read_json, read_jsonl_gz
from videoredact.common.paths import JobPaths
from videoredact.common.plan import materialise
from videoredact.common.progress import Cancelled, StageError
from videoredact.contracts import validate_file
from videoredact.contracts.models import Settings
from videoredact.detect import detect, enabled_detectors
from videoredact.detect.boxes import ios_matrix, make_tiles
from videoredact.detect.schedule import frame_jobs, full_set_frames, preset_config
from videoredact.detect.tiles import TileCache, thumbnail
from videoredact.track import draft_plan, follow_object, track

pytestmark = pytest.mark.media


def _copy(job: JobPaths, tmp_path) -> JobPaths:
    dst = JobPaths(tmp_path / "jobs" / job.id)
    shutil.copytree(job.root, dst.root)
    for p in (dst.tracks, dst.plan, dst.review):
        p.unlink(missing_ok=True)
    return dst


def test_track_and_plan_on_fixture(fixture_job, tmp_path):
    job = _copy(fixture_job, tmp_path)
    st = Settings()
    r = track(job, st)
    assert r.outputs == ["tracks.json"]
    validate_file(job.tracks)
    t = read_json(job.tracks)
    assert t["params"]["cuts"] == "motion"
    for o in t["objects"]:                         # nothing spans the cut at 60
        assert o["keys"][-1][0] < 60 or o["keys"][0][0] >= 60, o["id"]
    r = draft_plan(job, st)
    validate_file(job.plan)
    validate_file(job.review)
    plan = read_json(job.plan)
    assert plan["rev"] == 0 and all(o["enabled"] for o in plan["objects"])
    assert plan["source"]["tracks"] and plan["audio"]["mode"] == "keep"
    motion = read_json(job.motion)
    # L2: every stored face/head detection >= its apply threshold is covered by the materialised plan
    for det_id, thr in (("scrfd10g", st.threshold), ("rtmo_head", presets.HEAD_APPLY_THRESHOLD)):
        for row in read_jsonl_gz(job.detections(det_id)):
            boxes = [b[:4] for b in materialise(plan, row["n"], motion)]
            for d in row["d"]:
                if d[4] >= thr:
                    assert boxes and ios_matrix([d[:4]], boxes).max() > 0.99, (det_id, row["n"], d)
    # the 0.15 "possible face" at 40-45 is a candidate review item, not an object
    items = read_json(job.review)["items"]
    assert any(i["kind"] == "candidate" and 38 <= i["n0"] <= 45 for i in items)



def test_plan_stage_writes_every_object_thumbnail(fixture_job, tmp_path):
    """The registered plan stage = draft_plan + every object's objects-list thumbnail, from the same pixels the
    review preview shows, so review opens without decoding."""
    from videoredact.common import thumbs
    from videoredact.common.jobs import stage_function
    from videoredact.render import preview_frame
    job = _copy(fixture_job, tmp_path)
    (job.root / "thumbs" / "stale.jpg").parent.mkdir(exist_ok=True)
    (job.root / "thumbs" / "stale.jpg").write_bytes(b"x")
    st = Settings()
    track(job, st)
    r = stage_function("plan")(job, st)
    keys = [thumbs.default_key(o) for o in read_json(job.plan)["objects"]]
    assert keys and r.stats["thumbnails"] == len(keys) and r.outputs == ["plan.json", "review.json"]
    assert sorted(p.name for p in (job.root / "thumbs").iterdir()) == sorted(thumbs.thumb_file(job, k).name for k in keys)
    k = keys[-1]
    assert thumbs.thumb_file(job, k).read_bytes() == thumbs.crop_jpeg(preview_frame(job, k[1], "source"), k[2])

def test_track_without_motion_flags_no_cut_info(fixture_job, tmp_path):
    job = _copy(fixture_job, tmp_path)
    job.motion.unlink()
    st = Settings()
    track(job, st)
    assert read_json(job.tracks)["params"]["cuts"] == "unknown"
    draft_plan(job, st)
    items = read_json(job.review)["items"]
    assert items[0]["prio"] == "P1" and items[0]["kind"] == "no_cut_info"


def test_plan_refuses_edited_plan_unless_forced(fixture_job, tmp_path):
    job = _copy(fixture_job, tmp_path)
    st = Settings()
    track(job, st)
    draft_plan(job, st)
    p = read_json(job.plan)
    p["rev"] = 3
    atomic_write_json(job.plan, p)
    with pytest.raises(StageError):
        draft_plan(job, st)
    draft_plan(job, st, force=True)
    assert read_json(job.plan)["rev"] == 0 and (job.root / "plan.rev3.json").exists()


def test_empty_plan_when_detect_skipped(manual_job, tmp_path):
    job = _copy(manual_job, tmp_path)
    st = Settings()
    st.detect.enabled = False
    r = draft_plan(job, st)
    plan = read_json(job.plan)
    assert plan["objects"] == [] and read_json(job.review)["items"] == []
    validate_file(job.plan)
    assert detect(job, st).stats == {"skipped": True}
    st2 = Settings()
    with pytest.raises(StageError):            # detect enabled but no tracks.json -> dependency error
        draft_plan(job, st2)


def test_follow_object_static_face_stops_at_cut(fixture_job):
    # face C is static at (150, 180, 190, 230) from the cut (60) to the end (89)
    keys, lost, stopped = follow_object(fixture_job, 70, (148.0, 178.0, 192.0, 232.0), "both", 10.0)
    assert stopped == {"backward": "cut", "forward": "end"}, stopped
    ns = [k[0] for k in keys]
    assert ns[0] == 60 and ns[-1] == 89 and ns == sorted(set(ns))
    assert [k for k in keys if k[0] == 70][0][5] == "manual"
    assert all(k[5] == "prop" for k in keys if k[0] != 70)
    assert len(keys) <= 6                          # compacted (static)
    for k in keys:
        assert max(abs(k[1] - 148), abs(k[2] - 178), abs(k[3] - 192), abs(k[4] - 232)) < 3.0


def test_follow_object_cancel(fixture_job):
    class Now:
        def is_set(self):
            return True
    with pytest.raises(Cancelled):
        follow_object(fixture_job, 70, (148.0, 178.0, 192.0, 232.0), "forward", 10.0, cancel=Now())


def test_schedule_stagger_and_full_set():
    cfg = preset_config("balanced")
    rects = {("scrfd10g", "tiles"): make_tiles(1920, 1080, 640), ("scrfd10g", "up2"): []}
    every = cfg["face"]["tiles_every"]
    seen = {r: [] for r in rects[("scrfd10g", "tiles")]}
    for n in range(1, 31):
        jobs = frame_jobs(n, cfg, ["scrfd10g"], rects, False)
        views, subsets = jobs["scrfd10g"]
        assert "full" in views                               # full pass every frame
        for r in subsets.get("tiles", rects[("scrfd10g", "tiles")] if "tiles" in views else []):
            seen[r].append(n)
    for r, ns in seen.items():                               # every tile visited every `every` frames
        assert ns and max(np.diff([0] + ns)) <= every
    views, subsets = frame_jobs(5, cfg, ["scrfd10g"], rects, True)["scrfd10g"]
    assert "tiles" in views and "tiles" not in subsets       # full set = all tiles
    fs = full_set_frames(100, [40], [0.0] * 50 + [20.0] + [0.0] * 49, 8.0)
    assert fs == {0: "cut", 40: "cut", 41: "cut", 42: "cut", 50: "motion"}
    rects[("scrfd10g", "up2")] = make_tiles(1920, 1080, 320)
    cfg2 = preset_config("balanced")
    views, _ = frame_jobs(7, cfg2, ["scrfd10g"], rects, "motion")["scrfd10g"]
    assert "tiles" in views and "up2" in views                 # up2 only its staggered subset
    assert frame_jobs(7, cfg2, ["scrfd10g"], rects, "motion")["scrfd10g"][1].get("up2")
    assert "up2" not in frame_jobs(7, cfg2, ["scrfd10g"], rects, "cut")["scrfd10g"][1]


def test_enabled_detectors_follow_settings():
    for preset in ("fast", "balanced", "thorough"):              # head fallback is off by default everywhere
        assert enabled_detectors(Settings(preset=preset)) == ["scrfd10g"]
    st = Settings.model_validate({"classes": {"face": {"enabled": True, "head_fallback": True}}})
    assert enabled_detectors(st) == ["scrfd10g", "rtmo_head"]
    st = Settings.model_validate({"classes": {"face": {"enabled": True, "head_fallback": False},
                                              "plate": {"enabled": True}, "text": {"enabled": False}}})
    assert enabled_detectors(st) == ["scrfd10g", "plate_yolov9t"]


def test_tile_cache_static_and_changed():
    rng = np.random.default_rng(0)
    img = rng.integers(0, 255, (720, 1280, 3), dtype=np.uint8)
    c = TileCache()
    rect = (0, 0, 640, 640)
    c.new_frame(0, thumbnail(img), force=True)
    assert c.lookup("k", rect) is None
    c.store("k", rect, [[1, 2, 3, 4, 0.9, "face"]])
    c.new_frame(1, thumbnail(img), force=False)
    assert c.lookup("k", rect) == [[1, 2, 3, 4, 0.9, "face"]]
    img2 = img.copy()
    img2[100:200, 100:200] = 0                               # a local change (someone moved)
    c.new_frame(2, thumbnail(img2), force=False)
    assert c.lookup("k", rect) is None
    assert c.lookup("k", (640, 0, 1280, 640)) is None          # never stored
    c.new_frame(40, thumbnail(img), force=False)
    assert c.lookup("k", rect) is None                       # too old
