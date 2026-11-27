"""detect() loop with fake detectors on the synthetic fixture clip: the detectors of a frame run concurrently (one
worker thread each, up to AHEAD frames apart), yet the output, checkpoint/resume and cancel behaviour are those of
the sequential loop."""
from __future__ import annotations

import gzip
import json
import shutil
import threading
import time

import pytest

import videoredact.detect as det_mod
from videoredact.common.jsonio import read_model
from videoredact.common.paths import JobPaths
from videoredact.common.progress import Cancelled
from videoredact.contracts.models import Settings

pytestmark = [pytest.mark.media]


class Fake:
    """Deterministic detector: one box whose position/score come from the frame's pixels and the views run."""
    classes = ("face",)
    provider = "fake"

    def __init__(self, det_id: str, model_id: str, delay: float, log: list, active: list, fail_at=None):
        self.id, self.model_id, self.delay, self.log, self.active, self.fail_at = det_id, model_id, delay, log, active, fail_at

    def tile_rects(self, w, h, up=1):
        return [(0, 0, w // 2, h), (w // 2, 0, w, h)]

    def detect(self, bgr, views=("full",), cache=None, subsets=None):
        self.active.append(self.id)
        try:
            self.log.append((self.id, threading.current_thread().name, len(self.active)))
            time.sleep(self.delay)
            m = float(bgr.mean())
            if self.fail_at is not None and len(self.log) >= self.fail_at:
                raise RuntimeError("boom")
            n_tiles = sum(len(v) for v in (subsets or {}).values())
            return [[m, m / 2, m + 10 + len(views), m / 2 + 10 + n_tiles, min(1.0, m / 255), "face"]]
        finally:
            self.active.remove(self.id)

    def close(self):
        pass


@pytest.fixture
def job(fixture_job, tmp_path):
    dst = tmp_path / "jobs" / fixture_job.root.name
    shutil.copytree(fixture_job.root, dst, ignore=shutil.ignore_patterns("detect"))
    return JobPaths(dst)


def _fakes(monkeypatch, delay=0.002, fail_at=None):
    log, active = [], []
    ids = {"scrfd10g": "scrfd10g", "rtmo_head": "rtmo_m"}
    monkeypatch.setattr(det_mod, "create", lambda d, **kw: Fake(d, ids[d], delay, log, active,
                                                                fail_at if d == "rtmo_head" else None))
    return log


def _rows(job, d):
    with gzip.open(job.detections(d), "rt") as f:
        return [json.loads(x) for x in f if x.strip()]


def _sequential(job, st, resumed_at: int = 0):
    """Reference: the pre-concurrency loop's output (frame order, one detector after the other); a resumed run
    treats its first frame as a cut."""
    from videoredact.common.video import iter_frames, to_display_bgr
    from videoredact.contracts.models import IndexDoc
    from videoredact.detect.schedule import frame_jobs, full_set_frames, preset_config
    index = read_model(job.index, IndexDoc)
    cfg = preset_config(st.preset)
    motion = json.loads(job.motion.read_text()) if job.motion.exists() else None
    fs_map = full_set_frames(index.n_frames, motion and motion["cuts"], motion and motion["mag"],
                             float(cfg.get("full_set_motion_px", 8.0)))
    ids = det_mod.enabled_detectors(st)
    fakes = {d: Fake(d, "", 0, [], []) for d in ids}
    rects = {(d, v): fakes[d].tile_rects(index.width, index.height) for d in ids for v in ("tiles", "up2")}
    out = {d: [] for d in ids}
    if motion is None:
        pytest.skip("fixture job has no motion.json")
    for n, fr in iter_frames(job.source()):
        img = to_display_bgr(fr, index)
        fs = "cut" if n in (0, resumed_at) else fs_map.get(n, False)
        for d, (views, subsets) in frame_jobs(n, cfg, ids, rects, fs).items():
            out[d].append({"n": n, "d": det_mod._round(fakes[d].detect(img, views, subsets=subsets))})
    return out


def _with_heads():
    """Balanced with the (off by default) head fallback on, so two detectors run side by side."""
    return Settings.model_validate({"preset": "balanced", "classes": {"face": {"enabled": True, "head_fallback": True}}})


def test_detectors_run_concurrently_and_output_matches_sequential(job, monkeypatch):
    st = _with_heads()
    log = _fakes(monkeypatch, delay=0.01)
    det_mod.detect(job, st)
    threads = {d: {t for dd, t, _ in log if dd == d} for d in ("scrfd10g", "rtmo_head")}
    assert all(len(t) == 1 for t in threads.values()) and threads["scrfd10g"] != threads["rtmo_head"]
    assert max(k for _, _, k in log) == 2, "the two detectors never overlapped"
    ref = _sequential(job, st)
    for d, rows in ref.items():
        assert _rows(job, d) == rows
    assert not list(job.detect_dir.glob("*.part.jsonl"))


def test_cancel_leaves_the_same_checkpoint_and_resume_matches(job, monkeypatch):
    monkeypatch.setattr(det_mod, "CHUNK_FRAMES", 8)
    st = _with_heads()
    _fakes(monkeypatch)

    class After:
        def __init__(self, k):
            self.k = k

        def is_set(self):
            self.k -= 1
            return self.k < 0
    with pytest.raises(Cancelled):
        det_mod.detect(job, st, cancel=After(8 + 4))
    ck = json.loads((job.detect_dir / "checkpoint.json").read_text())
    assert ck["next"] == 8                                    # frames 0..11 were all finished before the raise
    part = (job.detect_dir / "scrfd10g.part.jsonl").read_text().splitlines()
    assert [json.loads(x)["n"] for x in part] == list(range(12))   # SCRFD runs every frame in balanced
    r = det_mod.detect(job, st)
    assert r.stats["resumed_at"] == 8
    ref = _sequential(job, st, resumed_at=8)
    for d, rows in ref.items():
        assert _rows(job, d) == rows


def test_detector_error_propagates_and_stops_workers(job, monkeypatch):
    st = _with_heads()
    _fakes(monkeypatch, fail_at=6)
    before = threading.active_count()
    with pytest.raises(RuntimeError, match="boom"):
        det_mod.detect(job, st)
    assert not job.detect_meta.exists()
    assert not [t for t in threading.enumerate() if t.name.startswith("detect-")]   # workers joined
    assert threading.active_count() <= before + 1             # (the decode thread may still be winding down)
