"""Overlapping face/head objects on one person collapse into the most reliable one without losing coverage."""
from __future__ import annotations

from videoredact.common.plan import MotionCtx, materialise
from videoredact.detect.boxes import ios_matrix
from videoredact.track.tracker import Camera, dedup_overlapping, track_class

from test_tracker import FPS, H, W, _plan


def _box(n, dx=0.0, dy=0.0, size=40.0):
    x = 100 + 2.0 * n + dx
    return (x, 100.0 + dy, x + size, 100.0 + dy + size)


def _objs(*specs):
    """specs: (cls, {n: [(box, score)]}, apply_thr) -> tracked objects, each spec tracked on its own (as the
    tracker does when detections land on alternate frames and never share a frame)."""
    out, nid = [], [1]
    for cls, frames, thr in specs:
        out += track_class(frames, 200, FPS, cls, thr, None, Camera(), W, H, next_id=nid)[0]
    return out


def _covered(objs, *dets):
    plan = _plan(objs)
    for frames, thr in dets:
        for n, ds in frames.items():
            boxes = [b[:4] for b in materialise(plan, n, MotionCtx())]
            for b, s in ds:
                if s >= thr:
                    assert boxes and ios_matrix([b], boxes).max() >= 0.99, (n, b, boxes)


def test_duplicate_face_and_head_fragment_merge_into_the_strong_face():
    strong = {n: [(_box(n), 0.9)] for n in range(0, 150)}
    # a weaker, offset second face box on the same person (the t6/t7 case), on frames the strong one also has
    weak = {n: [(_box(n, 8, 6, 34), 0.6)] for n in range(0, 110)}
    head = {n: [(_box(n, 10, 10, 22), 0.9)] for n in range(60, 80, 6)}       # short, small head fragment
    objs = _objs(("face", strong, 0.5), ("face", weak, 0.5), ("head", head, 0.5))
    assert len(objs) == 3
    assert dedup_overlapping(objs) == 2
    assert len(objs) == 1 and objs[0]["cls"] == "face" and objs[0]["n_det"] == 150 + 110 + 4
    _covered(objs, (strong, 0.5), (weak, 0.5), (head, 0.5))


def test_weak_face_inside_head_object_keeps_face_class():
    head = {n: [(_box(n, -10, -15, 60), 0.9)] for n in range(0, 120)}
    face = {n: [(_box(n), 0.6)] for n in range(20, 60)}
    objs = _objs(("head", head, 0.5), ("face", face, 0.5))
    assert dedup_overlapping(objs) == 1 and len(objs) == 1 and objs[0]["cls"] == "face"
    _covered(objs, (head, 0.5), (face, 0.5))


def test_different_people_stay_separate():
    a = {n: [(_box(n), 0.9)] for n in range(0, 120)}
    beside = {n: [(_box(n, 30), 0.8)] for n in range(0, 120)}                  # neighbour: IoS 0.25
    crossing = {n: [((400 - 3.0 * n, 100.0, 440 - 3.0 * n, 140.0), 0.8)] for n in range(0, 120)}  # walks past a
    tiny = {n: [(_box(n, 15, 15, 10), 0.8)] for n in range(0, 120)}            # 4x smaller: someone far behind
    objs = _objs(("face", a, 0.5), ("face", beside, 0.5), ("face", crossing, 0.5), ("head", tiny, 0.5))
    assert len(objs) == 4
    assert dedup_overlapping(objs) == 0 and len(objs) == 4


def test_merge_overlap_controls_sensitivity():
    strong = {n: [(_box(n), 0.9)] for n in range(0, 150)}
    # duplicate on the same face for 50 frames, then drifts off onto someone else for 50
    half = {n: [(_box(n, 0 if n < 50 else 45), 0.6)] for n in range(0, 100)}
    mk = lambda: _objs(("face", strong, 0.5), ("face", half, 0.5))
    assert dedup_overlapping(mk(), frac=0.6) == 0                 # default: only half its life overlaps
    assert dedup_overlapping(mk(), frac=0.4) == 1                 # more aggressive
    assert dedup_overlapping(mk(), frac=2.0) == 0                 # off
