"""Overlapping face/head objects on one person collapse into the most reliable one without losing coverage."""
from __future__ import annotations

from videoredact.common.plan import MotionCtx, materialise
from videoredact.detect.boxes import ios_matrix
from videoredact.track.tracker import Camera, absorb_heads, dedup_overlapping, track_class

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
    strong = {n: [(_box(n), 0.9)] for n in range(60, 200)}
    # a weaker track on the same face that started 60 frames before the strong one: overlaps ~half its life (with the pad)
    half = {n: [(_box(n, 4, 4, 36), 0.6)] for n in range(0, 100)}
    mk = lambda: _objs(("face", strong, 0.5), ("face", half, 0.5))
    assert dedup_overlapping(mk(), frac=0.6) == 0                 # default: only half its life overlaps
    assert dedup_overlapping(mk(), frac=0.4) == 1                 # more aggressive
    assert dedup_overlapping(mk(), frac=2.0) == 0                 # off


def test_merge_does_not_union_a_held_pad_with_fast_detections():
    """A face lost at a camera whip leaves a pad (held, growing guess); the head keeps being detected as it races
    off. The merged box follows the detections instead of smearing pad + detections into one huge box."""
    face = {n: [(_box(n), 0.9)] for n in range(0, 100)}
    whip = lambda n: _box(n) if n < 100 else _box(n, 12.0 * (n - 99))
    head = {n: [(tuple(v + d for v, d in zip(whip(n), (-6, -8, 6, 4))), 0.9)] for n in range(0, 112)}
    objs = _objs(("face", face, 0.5), ("head", head, 0.5))
    assert dedup_overlapping(objs) == 1 and len(objs) == 1
    sizes = {k[0]: k[3] - k[1] for k in objs[0]["keys"] if 100 <= k[0] <= 111}
    assert sizes and max(sizes.values()) < 80, sizes                  # head box is 52 wide; the smear was > 300
    _covered(objs, (face, 0.5), (head, 0.5))


def test_track_that_switches_onto_another_person_is_not_merged():
    """Overlaps the face for 70 % of its life, then the tracker switched it onto someone 150 px away."""
    face = {n: [(_box(n), 0.9)] for n in range(0, 200)}
    drift = lambda n: -6.0 + min(156.0, max(0.0, 4.0 * (n - 130)))      # gradual: the tracker follows it
    sw = {n: [(_box(n, drift(n), -6, 52), 0.8)] for n in range(0, 200)}
    for cls in ("head", "face"):
        objs = _objs(("face", face, 0.5), (cls, sw, 0.5))
        assert len(objs) == 2
        assert dedup_overlapping(objs, frac=0.6) == 0 and len(objs) == 2
    objs = _objs(("face", face, 0.5), ("head", sw, 0.5))
    assert absorb_heads(objs) == 0 and len(objs) == 2
