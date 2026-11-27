"""Tracker + leak-prevention chain on synthetic detections (no media, no models)."""
from __future__ import annotations

import numpy as np
import pytest

from videoredact.common.plan import MotionCtx, materialise
from videoredact.common import presets
from videoredact.contracts.models import Settings
from videoredact.detect.boxes import ios_matrix, iou_matrix, make_tiles, merge_dets, nms
from videoredact.track.review import build_review, object_risk
from videoredact.track.tracker import Camera, compact, drop_flickers, shots, track_class

W, H, FPS = 640, 360, 30.0


def _plan(objs):
    rp = presets.default_render_params(Settings(), W, H).model_dump(mode="json")
    return {"rev": 0, "video": {"width": W, "height": H, "n_frames": 200, "fps": [30, 1]}, "render": rp,
            "objects": [{"id": f"t{i}", "cls": o["cls"], "origin": "detector", "enabled": True, "keys": o["keys"],
                         "span": None, "follow": "none"} for i, o in enumerate(objs)]}


def moving_face(n, x0=100.0, vx=3.0, y0=100.0, size=40.0):
    x = x0 + vx * n
    return (x, y0, x + size, y0 + size)


def test_single_track_with_gap_and_pads():
    frames = {n: ([(moving_face(n), 0.9)] if not 40 <= n < 55 else []) for n in range(10, 100)}
    objs, st = track_class(frames, 200, FPS, "face", 0.3, None, Camera(), W, H)
    assert len(objs) == 1, objs
    o = objs[0]
    kinds = [k[5] for k in o["keys"]]
    assert kinds[0] == "pad" and kinds[-1] == "pad"
    assert o["keys"][0][0] == 0 and o["keys"][-1][0] == 99 + 15        # pre-pad clipped to the clip start
    assert any(f.startswith("long_gap:39-55") for f in o["flags"])
    ns = [k[0] for k in o["keys"]]
    assert ns == sorted(set(ns))
    # compaction kept far fewer keys than detections (linear motion)
    assert len(o["keys"]) < 20 and o["n_det"] == 75


def test_every_detection_is_covered_by_the_plan():
    """L2: every detection >= threshold belongs to an object; its materialised box covers the detection."""
    rng = np.random.default_rng(1)
    frames = {}
    for n in range(0, 120):
        d = []
        for k in range(4):
            if rng.random() < 0.7:
                b = moving_face(n, 50 + 140 * k, rng.normal(1.5, 0.3), 60 + 40 * k, 20 + 8 * k)
                b = [v + rng.normal(0, 1.0) for v in b]
                b = (max(0, b[0]), max(0, b[1]), min(W, b[2]), min(H, b[3]))      # detectors clip to the frame
                if b[2] - b[0] >= 2:
                    d.append((b, float(rng.uniform(0.3, 0.95))))
        if rng.random() < 0.1:   # random false positive
            x, y = rng.uniform(0, W - 30), rng.uniform(0, H - 30)
            d.append(((x, y, x + 25, y + 25), 0.35))
        frames[n] = d
    objs, _ = track_class(frames, 120, FPS, "face", 0.3, [60], Camera(), W, H)
    plan = _plan(objs)
    for n, dets in frames.items():
        boxes = [b[:4] for b in materialise(plan, n)]
        for b, s in dets:
            assert boxes and ios_matrix([b], boxes).max() > 0.99, (n, b)


def test_never_links_across_cut():
    frames = {n: [(moving_face(n, 100, 1.0), 0.9)] for n in range(0, 100)}
    objs, _ = track_class(frames, 100, FPS, "face", 0.3, [50], Camera(), W, H)
    assert len(objs) == 2
    a, b = sorted(objs, key=lambda o: o["first"])
    assert a["keys"][-1][0] <= 49 and b["keys"][0][0] >= 50     # pads clipped to the shot
    assert shots(100, [50]) == [(0, 49), (50, 99)]


def test_low_score_second_association_and_fragment_link():
    frames = {}
    for n in range(0, 60):
        s = 0.9 if n % 10 else 0.35          # every 10th detection is weak -> second association
        frames[n] = [(moving_face(n, 100, 2.0), s)] if not 20 <= n < 35 else []
    objs, st = track_class(frames, 60, FPS, "face", 0.3, None, Camera(), W, H)
    assert len(objs) == 1                    # 15-frame gap bridged (max age 1 s / link 1.5 s)


def test_duplicate_merge():
    frames = {n: [(moving_face(n), 0.9), ((moving_face(n)[0] + 2, 102, moving_face(n)[2] + 2, 141), 0.5)]
              for n in range(0, 40)}
    objs, st = track_class(frames, 40, FPS, "face", 0.3, None, Camera(), W, H)
    assert len(objs) == 1 and st["dup_merges"] >= 0


def test_camera_motion_prediction_keeps_identity():
    # camera pans 12 px/frame; a static-in-world face moves with it; detections only every 3rd frame
    T = [(1, 0, 0, 0, 1, 0)] + [(1, 0, 12.0, 0, 1, 0)] * 59
    cam = Camera(MotionCtx([12.0] * 60, T, [1.0] * 60, []))
    frames = {n: [(moving_face(n, 10, 12.0, size=20), 0.9)] for n in range(0, 40, 3)}
    objs, _ = track_class(frames, 60, FPS, "face", 0.3, None, cam, 2000, H)
    assert len(objs) == 1


def test_compact_keeps_gaps_and_tolerance():
    keys = [[n, 10.0 + n, 10.0, 50.0 + n, 50.0, "det", 0.9] for n in range(0, 20)]
    keys += [[n, 10.0 + n, 10.0, 50.0 + n, 50.0, "det", 0.9] for n in range(30, 40)]
    c = compact(keys, 0.02)
    assert [k[0] for k in c] == [0, 19, 30, 39]
    wobble = [[n, 10.0 + (5 if n == 7 else 0), 10.0, 50.0, 50.0, "det", 0.9] for n in range(0, 15)]
    assert 7 in [k[0] for k in compact(wobble, 0.02)]


FACE_BUF = {**presets.GEOMETRY["face"], "scale": 1.0}


def _covered_with_spare(objs, frames, spare=0.5):
    """Every detection lies inside its object's interpolated box grown by (1 - spare) of the face buffer."""
    from videoredact.common.plan import box_at
    g = presets.GEOMETRY["face"]
    for n, ds in frames.items():
        for b, _ in ds:
            o = next(o for o in objs if o["keys"][0][0] <= n <= o["keys"][-1][0])
            x0, y0, x1, y1, _ = box_at({**o, "span": None}, n)
            w, h = b[2] - b[0], b[3] - b[1]
            mx = (1 - spare) * max(g["min_margin_px"], g["margin_pct"] * w)
            my = (1 - spare) * max(g["min_margin_px"], g["margin_pct"] * h)
            up = (1 - spare) * g["margin_up_pct"] * h
            e = 1e-6
            assert x0 - mx - e <= b[0] and y0 - my - up - e <= b[1] and b[2] <= x1 + mx + e and b[3] <= y1 + my + e, \
                (n, b, (x0, y0, x1, y1))


def test_jittery_static_face_needs_few_keys():
    """Detector jitter well inside the render buffer does not pin a keyframe on every frame."""
    rng = np.random.default_rng(3)
    frames = {n: [((200 + rng.normal(0, 2), 100 + rng.normal(0, 2), 260 + rng.normal(0, 2), 170 + rng.normal(0, 2)),
                   0.9)] for n in range(0, 300)}
    objs, _ = track_class(frames, 300, FPS, "face", 0.3, None, Camera(), W, H, buffer=FACE_BUF)
    assert len(objs) == 1
    dk = [k for k in objs[0]["keys"] if k[5] == "det"]
    assert len(dk) <= 8, [k[0] for k in dk]                 # ~1 key per 1-2 s of pure jitter
    assert len(objs[0]["raw"]) == 300                      # uncompacted: every detection (no pads: whole clip)
    _covered_with_spare(objs, frames)
    # without the buffer (old 2 % tolerance) the same track needs many keys
    old, _ = track_class(frames, 300, FPS, "face", 0.3, None, Camera(), W, H)
    assert len(old[0]["keys"]) > 5 * len(objs[0]["keys"])


def test_compaction_spans_detector_cadence_gaps_but_not_long_gaps():
    frames = {n: [((200.0 + 0.5 * n, 100.0, 260.0 + 0.5 * n, 170.0), 0.9)] for n in range(0, 120, 4)}
    frames.update({n: [((200.0 + 0.5 * n, 100.0, 260.0 + 0.5 * n, 170.0), 0.9)] for n in range(150, 200, 4)})
    objs, _ = track_class(frames, 200, FPS, "face", 0.3, None, Camera(), W, H, buffer=FACE_BUF)
    assert len(objs) == 1
    ns = [k[0] for k in objs[0]["keys"] if k[5] == "det"]
    assert ns == [0, 116, 150, 198], ns                    # ends of the 34-frame (long) gap are kept


def test_alternating_loose_and_tight_boxes_compact():
    """RTMO-style: the box alternates between tight and loose; the path follows the loose one (never cuts into a
    detection by more than half the buffer) instead of keying every frame."""
    frames = {n: [((200.0, 100.0, 260.0, 170.0) if n % 2 else (195.0, 95.0, 265.0, 178.0), 0.9)]
              for n in range(0, 120)}
    objs, _ = track_class(frames, 120, FPS, "face", 0.3, None, Camera(), W, H, buffer=FACE_BUF)
    assert len([k for k in objs[0]["keys"] if k[5] == "det"]) <= 4
    _covered_with_spare(objs, frames)


def test_fast_mover_keeps_keys_so_the_motion_margin_stays_small():
    frames = {n: [(moving_face(n, 10, 4.0, 100, 40), 0.9)] for n in range(0, 140)}
    objs, _ = track_class(frames, 140, FPS, "face", 0.3, None, Camera(), W, H, buffer=FACE_BUF)
    plan = _plan(objs)
    worst = 0.0
    for n in range(0, 140):
        (x0, _, x1, _, _, _), = materialise(plan, n, MotionCtx())
        worst = max(worst, (x1 - x0) - 40)
    margin = max(8.0, 0.25 * 40)
    assert worst <= 2 * margin + 2 * (2 * 0.5 * margin) + 4, worst   # buffer + at most one buffer of motion margin
    assert len(objs[0]["keys"]) < 140 // 3                        # still far fewer keys than detections


def test_compact_is_linear_on_long_static_tracks():
    import time
    keys = [[n, 100.0 + (n % 3), 100.0, 160.0, 170.0 - (n % 2), "det", 0.9] for n in range(20000)]
    t0 = time.perf_counter()
    out = compact(keys, 0.02, buffer=FACE_BUF, buffer_frac=0.5)
    assert len(out) == 2 and time.perf_counter() - t0 < 2.0


def test_head_absorption_recompacts_the_union():
    face = {n: [((200.0, 100.0 + 0.2 * n, 240.0, 150.0 + 0.2 * n), 0.9)] for n in range(0, 200)}
    head = {n: [((190.0, 85.0 + 0.2 * n, 250.0, 155.0 + 0.2 * n) if n % 2 else
                 (185.0, 80.0 + 0.2 * n, 255.0, 158.0 + 0.2 * n), 0.7)] for n in range(0, 200, 2)}
    from videoredact.track.tracker import absorb_heads
    fo, _ = track_class(face, 200, FPS, "face", 0.5, None, Camera(), W, H, buffer=FACE_BUF)
    ho, _ = track_class(head, 200, FPS, "head", 0.3, None, Camera(), W, H, next_id=[50],
                        buffer={**presets.GEOMETRY["head"], "scale": 1.0})
    objs = fo + ho
    assert absorb_heads(objs) == 1 and len(objs) == 1
    assert len(objs[0]["keys"]) <= 6, [k[0] for k in objs[0]["keys"]]
    plan = _plan(objs)
    for dets in (face, head):
        for n, ds in dets.items():
            boxes = [b[:4] for b in materialise(plan, n, MotionCtx())]
            assert ios_matrix([ds[0][0]], boxes).max() >= 0.99


def test_review_items_and_risk():
    objs = [{"id": "t1", "cls": "face", "keys": [[0, 0, 0, 10, 10, "det", 0.9], [50, 0, 0, 10, 10, "det", 0.9]],
             "max_score": 0.9, "n_det": 40, "flags": ["lost_end", "long_gap:10-50"]},
            {"id": "t2", "cls": "face", "keys": [[5, 0, 0, 10, 10, "det", 0.35]], "max_score": 0.35, "n_det": 1,
             "flags": ["low_score"]},
            {"id": "t3", "cls": "head", "keys": [[5, 0, 0, 10, 10, "det", 0.6]], "max_score": 0.6, "n_det": 6,
             "flags": ["no_face_head"]}]
    for o in objs:
        o["risk"] = object_risk(o, 30)
    assert objs[0]["risk"] > objs[1]["risk"] > 0
    items = build_review(objs, 100, 30.0, {"cuts": "unknown", "candidates": [
        {"n0": 3, "n1": 9, "box": [1, 2, 3, 4], "score": 0.2, "dets": 4}]})
    kinds = [(i.prio, i.kind) for i in items]
    assert ("P1", "no_cut_info") in kinds and ("P1", "track_lost") in kinds and ("P1", "long_gap") in kinds
    assert ("P3", "low_score") in kinds and ("P3", "candidate") in kinds and ("P2", "no_face_head") in kinds
    prios = [i.prio for i in items]
    assert prios == sorted(prios)
    assert len({i.id for i in items}) == len(items)


def test_boxes_helpers():
    b = [[0, 0, 10, 10], [1, 1, 11, 11], [50, 50, 60, 60], [2, 2, 5, 5]]
    assert iou_matrix(b, b).shape == (4, 4)
    keep = nms(b, [0.9, 0.8, 0.7, 0.6], 0.4, ios_thr=0.8)
    assert keep == [0, 2]
    m = merge_dets([[0, 0, 100, 100, 0.9, "face"], [0, 0, 60, 100, 0.95, "face"], [300, 0, 340, 40, 0.5, "face"]])
    assert len(m) == 2 and any(d[2] == 100 and d[4] == 0.95 for d in m)   # union kept, best score
    tiles = make_tiles(1920, 1080, 640, 0.25)
    cover = np.zeros((1080, 1920), bool)
    for x0, y0, x1, y1 in tiles:
        cover[y0:y1, x0:x1] = True
        assert x1 - x0 == 640 and y1 - y0 == 640
    assert cover.all() and len(tiles) == 8
    assert make_tiles(300, 200, 640) == [(0, 0, 300, 200)]


@pytest.mark.parametrize("thr", [0.3, 0.7])
def test_apply_threshold_respected(thr):
    frames = {n: [(moving_face(n), 0.5)] for n in range(0, 20)}
    objs, _ = track_class(frames, 20, FPS, "face", thr, None, Camera(), W, H)
    assert (len(objs) == 1) == (thr <= 0.5)


def test_drop_flickers_removes_short_weak_objects():
    def o(cls, n_det, score):
        return {"cls": cls, "n_det": n_det, "max_score": score}
    objs = [o("face", 1, 0.55), o("face", 2, 0.75), o("face", 3, 0.5), o("head", 2, 0.95), o("head", 3, 0.6)]
    dropped = drop_flickers(objs)
    assert [(x["cls"], x["n_det"]) for x in dropped] == [("face", 1), ("head", 2)]   # heads get no score exception
    assert [(x["cls"], x["n_det"]) for x in objs] == [("face", 2), ("face", 3), ("head", 3)]
