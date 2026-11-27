import copy

import pytest

from videoredact.common.plan import (OpError, apply_ops, box_at, empty_plan, materialise, materialise_all,
                                     motion_context, shot_bounds)
from videoredact.common.presets import default_render_params
from videoredact.contracts import dump
from videoredact.contracts.models import PlanDoc, Settings


def make_plan():
    rp = dump(default_render_params(Settings(), 640, 360))
    return {"schema": "videoredact.plan/1", "rev": 0, "video": {"width": 640, "height": 360, "n_frames": 30,
                                                               "fps": [30, 1]},
            "render": rp, "audio": {"mode": "keep", "mute": []}, "source": {},
            "objects": [
                {"id": "t1", "cls": "face", "origin": "detector", "enabled": True, "style": None, "flags": [],
                 "label": "", "track": "t1",
                 "keys": [[10, 100.0, 100.0, 140.0, 150.0, "det", 0.9], [20, 120.0, 100.0, 160.0, 150.0, "det", 0.8]]},
                {"id": "m1", "cls": "region", "origin": "manual", "enabled": False, "style": "solid", "flags": [],
                 "label": "", "track": None,
                 "keys": [[0, 600.0, 340.0, 650.0, 380.0, "manual", 0.0], [29, 600.0, 340.0, 650.0, 380.0, "manual", 0.0]]},
            ]}


def test_plan_validates():
    PlanDoc.model_validate(make_plan())


def test_det_key_margins():
    assert materialise(make_plan(), 10) == [(90, 80, 150, 164, "pixelate", "t1")]


def test_interp_motion_margin():
    p = make_plan()
    assert box_at(p["objects"][0], 15)[:5] == (110.0, 100.0, 150.0, 150.0, "interp")
    assert materialise(p, 15) == [(90, 70, 170, 174, "pixelate", "t1")]
    mag = [0.0] * 30
    mag[13] = 3.0
    assert materialise(p, 15, {"mag": mag}) == [(86, 66, 174, 176, "pixelate", "t1")]


def test_span_disabled_and_clip():
    p = make_plan()
    assert materialise(p, 9) == [] and materialise(p, 21) == []
    got = materialise(p, 5, include_disabled=True)
    assert got == [(592, 332, 640, 360, "solid", "m1")]     # min margin 8, clipped to the frame


def test_margin_scale_and_even():
    p = make_plan()
    p["render"]["margin_scale"] = 0.0
    x0, y0, x1, y1, *_ = materialise(p, 10)[0]
    assert (x0, y0, x1, y1) == (92, 92, 148, 158)
    assert all(v % 2 == 0 for v in (x0, y0, x1, y1))


def test_materialise_all_matches_per_frame():
    p = make_plan()
    allb = materialise_all(p)
    assert sorted(allb) == list(range(10, 21))
    for n, boxes in allb.items():
        assert boxes == materialise(p, n)


def roundtrip(ops):
    p = make_plan()
    new, inv, changed = apply_ops(p, ops)
    back, _, _ = apply_ops(new, inv)
    assert back == p
    return new, changed


def test_ops_set_key_delkey():
    new, ch = roundtrip([{"op": "set", "id": "t1", "enabled": False, "style": "solid"},
                         {"op": "key", "id": "t1", "key": [15, 1, 2, 3, 4, "manual", 0]},
                         {"op": "key", "id": "t1", "key": [25, 1, 2, 3, 4, "manual", 0]},
                         {"op": "del_key", "id": "t1", "n": 10}])
    o = new["objects"][0]
    assert not o["enabled"] and o["style"] == "solid" and [k[0] for k in o["keys"]] == [15, 20, 25]
    assert ch == ["t1"]


def test_ops_put_delete_bulk_audio_render():
    obj = copy.deepcopy(make_plan()["objects"][1])
    obj["id"] = "m9"
    new, ch = roundtrip([{"op": "put", "object": obj}, {"op": "delete", "id": "m1"},
                         {"op": "bulk_set", "ids": ["t1", "m9"], "enabled": False},
                         {"op": "audio", "audio": {"mode": "drop", "mute": [[1.0, 2.0]]}},
                         {"op": "render", "render": {**make_plan()["render"], "style": "solid"}}])
    assert [o["id"] for o in new["objects"]] == ["t1", "m9"] and new["audio"]["mode"] == "drop"
    assert set(ch) == {"m9", "m1", "t1"}


def test_delete_undo_keeps_position():
    p = make_plan()
    new, inv, _ = apply_ops(p, [{"op": "delete", "id": "t1"}])
    back, _, _ = apply_ops(new, inv)
    assert [o["id"] for o in back["objects"]] == ["t1", "m1"]


def test_span_trim_and_extend():
    new, _ = roundtrip([{"op": "span", "id": "t1", "n0": 12, "n1": 25}])
    k = new["objects"][0]["keys"]
    assert [x[0] for x in k] == [12, 20, 25]
    assert k[0][1] == pytest.approx(104.0) and k[0][5] == "pad"
    assert k[2][1:5] == [120.0, 100.0, 160.0, 150.0]


def test_split():
    new, ch = roundtrip([{"op": "split", "id": "t1", "n": 15, "new_id": "t1b"}])
    a, b = new["objects"][0], new["objects"][1]
    assert b["id"] == "t1b" and a["keys"][-1][0] == 14 and b["keys"][0][0] == 15
    assert materialise(new, 15) and box_at(a, 15) is None


def test_bad_ops():
    with pytest.raises(OpError):
        apply_ops(make_plan(), [{"op": "set", "id": "nope", "enabled": True}])
    with pytest.raises(OpError):
        apply_ops(make_plan(), [{"op": "split", "id": "t1", "n": 10, "new_id": "x"}])


def pan_motion(n=30, dx=2.0, cut=None):
    T = [[1.0, 0.0, 0.0, 0.0, 1.0, 0.0]] + [[1.0, 0.0, dx, 0.0, 1.0, 0.0] for _ in range(1, n)]
    conf = [1.0] * n
    if cut:
        T[cut], conf[cut] = [1.0, 0.0, 0.0, 0.0, 1.0, 0.0], 0.0
    return {"n_frames": n, "T": T, "conf": conf, "mag": [0.0] + [abs(dx)] * (n - 1), "cuts": [cut] if cut else []}


def region(follow, keys, span=None):
    return {"id": "r", "cls": "region", "origin": "manual", "enabled": True, "style": None, "flags": [], "label": "",
            "track": None, "keys": keys, "span": span, "follow": follow}


def test_follow_scene_composes_motion_and_keyframes_win():
    o = region("scene", [[5, 100.0, 50.0, 140.0, 90.0, "manual", 0.0], [15, 150.0, 50.0, 190.0, 90.0, "manual", 0.0]],
               span=[0, 25])
    ctx = motion_context(pan_motion())
    assert box_at(o, 5, ctx) == (100.0, 50.0, 140.0, 90.0, "manual")      # keyframe wins
    assert box_at(o, 0, ctx) == (90.0, 50.0, 130.0, 90.0, "scene")        # extrapolated back with the pan
    assert box_at(o, 25, ctx) == (170.0, 50.0, 210.0, 90.0, "scene")
    x0 = box_at(o, 10, ctx)[0]          # fa = 110, fb = 140 -> 110 + 0.5 * 30 = 125
    assert x0 == 125.0
    assert box_at(o, 10, None)[:5] == (125.0, 50.0, 165.0, 90.0, "interp")   # no motion data: plain keyframes


def test_follow_scene_never_crosses_a_cut_and_none_holds():
    o = region("scene", [[5, 100.0, 50.0, 140.0, 90.0, "manual", 0.0]], span=[0, 29])
    ctx = motion_context(pan_motion(cut=20))
    assert box_at(o, 19, ctx)[0] == 128.0 and box_at(o, 19, ctx)[4] == "scene"
    assert box_at(o, 20, ctx)[4] == "hold" and box_at(o, 20, ctx)[0] == 100.0
    s = region("none", [[5, 100.0, 50.0, 140.0, 90.0, "manual", 0.0]], span=[0, 29])
    assert box_at(s, 29, ctx) == (100.0, 50.0, 140.0, 90.0, "hold") and box_at(s, 30, ctx) is None
    assert shot_bounds(25, 30, [20]) == (20, 29) and shot_bounds(3, 30, [20]) == (0, 19) and shot_bounds(3, 30) == (0, 29)


def test_explicit_span_ops():
    p = make_plan()
    p["objects"].append(region("none", [[5, 1.0, 2.0, 3.0, 4.0, "manual", 0.0], [12, 1.0, 2.0, 3.0, 4.0, "manual", 0.0]],
                               span=[0, 29]))
    new, inv, _ = apply_ops(p, [{"op": "span", "id": "r", "n0": 8, "n1": 20}])
    r = new["objects"][-1]
    assert r["span"] == [8, 20] and [k[0] for k in r["keys"]] == [12]
    assert apply_ops(new, inv)[0] == p
    new, _, _ = apply_ops(p, [{"op": "split", "id": "r", "n": 10, "new_id": "r2"}, {"op": "set", "id": "r2", "follow": "scene"}])
    assert new["objects"][-2]["span"] == [0, 9] and new["objects"][-1]["span"] == [10, 29]
    assert new["objects"][-1]["follow"] == "scene"


def test_empty_plan_validates():
    PlanDoc.model_validate(empty_plan(640, 360, 90, (30, 1), Settings()))
