"""Global motion + cut detection on synthetic frames; the motion stage on the fixture job."""
from __future__ import annotations

import shutil

import cv2
import numpy as np
import pytest

from videoredact.common.jsonio import read_json
from videoredact.common.paths import JobPaths
from videoredact.contracts import validate_file
from videoredact.contracts.models import Settings
from videoredact.motion import analyse_frames, analysis_scale, compute_motion
from videoredact.motion.estimate import CutDetector, estimate_pair, to_full_res


def texture(seed: int, w: int = 640, h: int = 360) -> np.ndarray:
    rng = np.random.default_rng(seed)
    small = rng.integers(0, 255, size=(h // 8, w // 8, 3), dtype=np.uint8)
    return cv2.GaussianBlur(cv2.resize(small, (w, h), interpolation=cv2.INTER_CUBIC), (3, 3), 0)


def shift(img: np.ndarray, dx: float, dy: float, angle: float = 0.0, scale: float = 1.0) -> np.ndarray:
    h, w = img.shape[:2]
    M = cv2.getRotationMatrix2D((w / 2, h / 2), angle, scale)
    M[:, 2] += (dx, dy)
    return cv2.warpAffine(img, M, (w, h), borderMode=cv2.BORDER_REFLECT)


def test_estimate_pair_translation_and_rotation():
    a = texture(0)
    g = lambda x: cv2.cvtColor(x, cv2.COLOR_BGR2GRAY)
    r = estimate_pair(g(a), g(shift(a, 5.0, -3.0)))
    assert abs(r.T[2] - 5.0) < 0.3 and abs(r.T[5] + 3.0) < 0.3 and r.conf > 0.8 and abs(r.mag - 5.83) < 0.5
    r = estimate_pair(g(a), g(shift(a, 0, 0, angle=2.0, scale=1.02)))
    s = np.hypot(r.T[0], r.T[3])
    assert abs(s - 1.02) < 0.01 and r.conf > 0.7


def test_low_texture_is_low_confidence():
    flat = np.full((360, 640), 128, np.uint8)
    r = estimate_pair(flat, flat)
    assert r.conf <= 0.5


def test_full_res_scaling():
    assert to_full_res((1, 0, 2.0, 0, 1, -1.0), 0.25) == (1, 0, 8.0, 0, 1, -4.0)
    assert analysis_scale(1920, 1080) == 0.25 and analysis_scale(320, 240) == 1.0


def test_cuts_and_pan_sequence():
    a, b = texture(1), texture(2)
    frames = [shift(a, 3 * n, 0) for n in range(20)] + [shift(b, -2 * n, 0) for n in range(20)]
    # a brightness flash (should not be a cut) inside the second shot
    frames[30] = cv2.convertScaleAbs(frames[30], alpha=1.0, beta=25)
    doc = analyse_frames(frames, 1.0)
    assert doc.n_frames == 40 and doc.cuts == [20]
    assert doc.T[20] == (1.0, 0.0, 0.0, 0.0, 1.0, 0.0) and doc.conf[20] == 0.0
    assert all(abs(doc.T[n][2] - 3.0) < 0.5 for n in range(2, 20))
    assert all(abs(doc.T[n][2] + 2.0) < 0.5 for n in range(22, 29))


def test_cut_detector_min_gap():
    c = CutDetector()
    flags = [c.update(n, d, 0.0) for n, d in enumerate([0.05, 0.05, 0.05, 0.9, 0.9, 0.05, 0.05, 0.05, 0.05, 0.9])]
    assert flags[3] and not flags[4] and flags[9]


@pytest.mark.media
def test_motion_stage_on_fixture(fixture_job, tmp_path):
    job = JobPaths(tmp_path / "jobs" / fixture_job.id)
    shutil.copytree(fixture_job.root, job.root)
    job.motion.unlink()
    res = compute_motion(job, Settings())
    assert res.outputs == ["motion.json"]
    validate_file(job.motion)
    m = read_json(job.motion)
    assert m["n_frames"] == 90 and m["cuts"] == [60]
    xs = [t[2] for t in m["T"][2:58]]
    assert abs(np.median(xs) - 2.0) < 0.3                # camera pans +2 px/frame before the cut
    assert abs(np.median([t[2] for t in m["T"][62:]])) < 0.3
