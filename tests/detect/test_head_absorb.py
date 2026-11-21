"""Head boxes join the overlapping face object (one object per person) without losing coverage."""
from __future__ import annotations

import numpy as np

from videoredact.common.plan import MotionCtx, materialise
from videoredact.detect.boxes import ios_matrix
from videoredact.track.tracker import Camera, absorb_heads, track_class

from test_tracker import FPS, H, W, _plan


def _face(n):
    x = 100 + 2.0 * n
    return (x, 100.0, x + 40, 148.0)


def _head(n):
    x = 100 + 2.0 * n
    return (x - 12, 80.0, x + 52, 150.0)


def test_head_fragments_absorbed_into_face_and_every_detection_still_covered():
    face = {n: [(_face(n), 0.9)] for n in range(10, 90)}
    # head detections: overlap the face, continue 25 frames after the face is lost (turned away), fragmented
    head = {n: ([(_head(n), 0.7)] if not 50 <= n < 70 else []) for n in range(5, 115)}
    cam = Camera(None)
    fo, _ = track_class(face, 140, FPS, "face", 0.5, None, cam, W, H)
    ho, _ = track_class(head, 140, FPS, "head", 0.3, None, cam, W, H, next_id=[100])
    objs = fo + ho
    n_heads = len(ho)
    assert n_heads >= 1
    k = absorb_heads(objs)
    assert k == n_heads and len(objs) == len(fo) == 1 and objs[0]["cls"] == "face"
    plan = _plan(objs)
    for dets, thr in ((face, 0.5), (head, 0.3)):
        for n, ds in dets.items():
            boxes = [b[:4] for b in materialise(plan, n, MotionCtx())]
            for b, s in ds:
                if s >= thr:
                    assert boxes and ios_matrix([b], boxes).max() >= 0.99, (n, b, boxes)


def test_unrelated_head_is_not_absorbed():
    face = {n: [(_face(n), 0.9)] for n in range(10, 60)}
    other = {n: [((500.0, 60.0, 560.0, 130.0), 0.7)] for n in range(10, 60)}   # a different person (no face)
    cam = Camera(None)
    objs = track_class(face, 100, FPS, "face", 0.5, None, cam, W, H)[0] + \
        track_class(other, 100, FPS, "head", 0.3, None, cam, W, H, next_id=[50])[0]
    assert absorb_heads(objs) == 0 and len(objs) == 2
