#!/usr/bin/env python3
"""(Re)generate tests/golden/materialize_vectors.json from the normative Python implementation.
The JS mirror (videoredact/web/static/materialize.js) must reproduce every `expect` exactly (WS-WEB test page
/static/selftest.html?golden=1 and tests/golden/test_golden.py). Only regenerate when CONTRACTS.md §5.2 changes."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from videoredact.common.paint import cell_grid  # noqa: E402
from videoredact.common.plan import materialise  # noqa: E402
# Vector "motion" = motion.json subset {n_frames?, T?, conf?, mag, cuts?} or null; JS: motionContext(motion).

OUT = Path(__file__).with_name("materialize_vectors.json")
RENDER = {"style": "pixelate", "block_px": 32, "margin_scale": 1.0, "classes": {
    "face": {"margin_pct": 0.25, "margin_up_pct": 0.15, "min_margin_px": 8.0},
    "head": {"margin_pct": 0.10, "margin_up_pct": 0.0, "min_margin_px": 8.0},
    "region": {"margin_pct": 0.0, "margin_up_pct": 0.0, "min_margin_px": 8.0}}}


def obj(id_, cls, keys, enabled=True, style=None, span=None, follow="none"):
    return {"id": id_, "cls": cls, "origin": "detector", "enabled": enabled, "style": style, "keys": keys,
            "flags": [], "label": "", "track": None, "span": span, "follow": follow}


def cases():
    base = {"schema": "videoredact.plan/1", "rev": 0, "video": {"width": 1280, "height": 720, "n_frames": 120,
                                                               "fps": [30, 1]},
            "render": RENDER, "audio": {"mode": "keep", "mute": []}, "source": {}, "objects": [
        obj("t1", "face", [[0, 100.5, 200.25, 140.75, 250.0, "pad", 0.0], [5, 110.0, 201.0, 151.0, 252.0, "det", 0.9],
                           [17, 160.3, 190.0, 205.9, 244.4, "det", 0.4], [40, 300.0, 180.0, 350.0, 240.0, "prop", 0.0],
                           [41, 301.0, 180.0, 351.0, 240.0, "pad", 0.0]]),
        obj("t2", "head", [[10, 1200.0, 650.0, 1290.0, 740.0, "det", 0.7], [30, 1250.0, 690.0, 1300.0, 730.0, "det", 0.7]]),
        obj("m1", "region", [[0, 0.0, 0.0, 33.0, 21.0, "manual", 0.0], [119, 0.0, 0.0, 33.0, 21.0, "manual", 0.0]],
            style="solid"),
        obj("m2", "region", [[50, 500.0, 500.0, 600.0, 560.0, "manual", 0.0]], enabled=False),
        obj("x1", "plate", [[60, 700.0, 400.0, 760.0, 420.0, "det", 0.5], [70, 720.0, 400.0, 780.0, 420.0, "det", 0.5]]),
        obj("s1", "region", [[20, 400.0, 100.0, 460.0, 150.0, "manual", 0.0], [50, 520.0, 130.0, 590.0, 190.0, "manual", 0.0]],
            span=[0, 80], follow="scene"),
        obj("s2", "face", [[90, 200.0, 300.0, 240.0, 350.0, "manual", 0.0], [100, 210.0, 300.0, 250.0, 350.0, "prop", 0.0]],
            span=[85, 110], follow="object"),
    ]}
    mag = [0.0] * 120
    for n in (3, 12, 13, 25, 65):
        mag[n] = 1.75 * (n % 4 + 1)
    T, conf = [], []          # zoom-ish affine drift with a cut at 60 and one unreliable frame at 95
    for n in range(120):
        T.append([1.0, 0.0, 0.0, 0.0, 1.0, 0.0] if n in (0, 60) else
                 [1.0 + 0.001 * (n % 3), 0.0005 * (n % 2), 1.5 + 0.1 * (n % 5), -0.0004, 1.0 - 0.0007 * (n % 2), -0.8])
        conf.append(0.0 if n in (60, 95) else 0.9)
    motion = {"n_frames": 120, "T": T, "conf": conf, "mag": mag, "cuts": [60]}
    frames = [0, 1, 3, 5, 6, 11, 16, 17, 20, 29, 30, 31, 35, 40, 41, 42, 50, 59, 60, 65, 70, 71, 80, 85, 92, 96, 105,
              119]
    out = []
    for name, plan, m in (("no_motion", base, None), ("mag_only", base, {"mag": mag}), ("with_motion", base, motion),
                          ("scaled_margins", {**base, "render": {**RENDER, "margin_scale": 1.7}}, motion),
                          ("solid_default", {**base, "render": {**RENDER, "style": "solid", "margin_scale": 0.0}}, None)):
        out.append({"name": name, "plan": plan, "motion": m,
                    "frames": [{"n": n, "expect": [list(b) for b in materialise(plan, n, m)],
                                "expect_all": [list(b) for b in materialise(plan, n, m, include_disabled=True)]}
                               for n in frames]})
    grids = [{"box": b, "block_px": bp, "expect": list(map(list, cell_grid(*b, bp)))}
             for b, bp in (((0, 0, 96, 64), 32), ((10, 4, 30, 22), 32), ((100, 50, 179, 131), 32), ((0, 0, 2, 2), 32),
                           ((6, 8, 1000, 600), 48))]
    return {"version": 1, "cases": out, "cell_grids": grids}


if __name__ == "__main__":
    OUT.write_text(json.dumps(cases(), indent=None, separators=(",", ":")) + "\n")
    print(OUT)
