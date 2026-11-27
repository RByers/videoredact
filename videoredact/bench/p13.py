"""P13 throughput / cadence experiments (developer tool, not used by the pipeline).

  python -m videoredact.bench.p13 cache CLIP N_FRAMES OUT.json.gz     run every view of SCRFD + RTMO on every frame
  python -m videoredact.bench.p13 cadence OUT.json.gz [CLIP]           simulate preset cadences against the
                                                                       thorough-every-frame reference (V-A)
The cadence study re-uses the cached per-view detections: a candidate schedule picks, per frame, the views (and,
for staggered tiles, the tiles) it would have run; its detections go through the real tracker and the normative
materialisation (common.plan); the score is the share of reference faces (every view, every frame, score >= 0.3)
whose box is >= 90 % covered by the candidate's redaction boxes, by face height."""
from __future__ import annotations

import gzip
import json
import sys
import time

import numpy as np


def cache(clip: str, nmax: int, out: str) -> None:
    from ..common.video import iter_frames
    from ..detect.backends import create
    s, r = create("scrfd10g"), create("rtmo_head")
    rows = []
    t0 = time.time()
    img = None
    for n, fr in iter_frames(clip):
        if n >= nmax:
            break
        img = fr.to_ndarray(format="bgr24")
        row = {"n": n}
        for v in ("full", "tiles", "up2"):
            row["f_" + v] = [[round(x, 1) for x in d[:4]] + [round(d[4], 3)] for d in s.detect(img, (v,))]
        for v in ("full", "tiles"):
            row["h_" + v] = [[round(x, 1) for x in d[:4]] + [round(d[4], 3)] for d in r.detect(img, (v,))]
        rows.append(row)
    timing = {"f_" + a: sum(b) / len(b) for a, b in s.timing.items()}
    timing.update({"h_" + a: sum(b) / len(b) for a, b in r.timing.items()})
    with gzip.open(out, "wt") as f:
        json.dump({"clip": clip, "w": img.shape[1], "h": img.shape[0], "rows": rows, "timing": timing}, f)
    print("done", time.time() - t0)


REF_THR = float(__import__("os").environ.get("P13_REF_THR", "0.3"))

CONFIGS = {
    # name: face {full, tiles, up2}, head {full, tiles}, stagger
    "fast(common)": ({"full": 1, "tiles": 3, "up2": 0}, {"full": 0, "tiles": 0}, False),
    "fast+stagger": ({"full": 1, "tiles": 3, "up2": 0}, {"full": 0, "tiles": 0}, True),
    "fast+head2": ({"full": 1, "tiles": 3, "up2": 0}, {"full": 2, "tiles": 0}, True),
    "balanced(common)": ({"full": 1, "tiles": 2, "up2": 0}, {"full": 2, "tiles": 6}, False),
    "balanced+stagger": ({"full": 1, "tiles": 2, "up2": 0}, {"full": 2, "tiles": 6}, True),
    "bal-tiles1": ({"full": 1, "tiles": 1, "up2": 0}, {"full": 2, "tiles": 6}, True),
    "bal-tiles1-up8": ({"full": 1, "tiles": 1, "up2": 8}, {"full": 2, "tiles": 6}, True),
    "bal-tiles2-up6": ({"full": 1, "tiles": 2, "up2": 6}, {"full": 2, "tiles": 6}, True),
    "thorough(common)": ({"full": 1, "tiles": 1, "up2": 4}, {"full": 1, "tiles": 3}, False),
    "thorough+stagger": ({"full": 1, "tiles": 1, "up2": 4}, {"full": 1, "tiles": 3}, True),
    "thor-up2": ({"full": 1, "tiles": 1, "up2": 2}, {"full": 1, "tiles": 3}, True),
    "reference": ({"full": 1, "tiles": 1, "up2": 1}, {"full": 1, "tiles": 1}, False),
}


def _tile_rects(w: int, h: int, view: str):
    from ..detect.boxes import make_tiles
    if view == "tiles":
        return make_tiles(w, h, 640, 0.25) if max(w, h) > 640 else []
    return make_tiles(w, h, 320, 0.25)


def _select(row: dict, prefix: str, view: str, every: int, n: int, stagger: bool, rects) -> list | None:
    if every <= 0:
        return None
    dets = row[f"{prefix}_{view}"]
    if view == "full" or every == 1:
        return dets if n % every == 0 else None
    if not stagger:
        return dets if n % every == 0 else None
    sub = [r for i, r in enumerate(rects) if (n + i) % every == 0]
    if not sub:
        return None
    out = []
    for d in dets:
        cx, cy = (d[0] + d[2]) / 2, (d[1] + d[3]) / 2
        if any(r[0] <= cx < r[2] and r[1] <= cy < r[3] for r in sub):
            out.append(d)
    return out


def cadence(path: str, clip: str | None = None) -> dict:
    from ..common import presets
    from ..common.plan import materialise, motion_context
    from ..contracts.models import Settings
    from ..detect.boxes import merge_dets
    from ..track.tracker import Camera, track_class
    d = json.load(gzip.open(path, "rt"))
    rows, w, h, tim = d["rows"], d["w"], d["h"], d["timing"]
    N = len(rows)
    fps = 30.0
    motion = None
    if clip:
        from ..common.video import iter_frames
        from ..motion import analyse_frames, analysis_scale
        import cv2
        s = analysis_scale(w, h)
        frames = (cv2.resize(fr.to_ndarray(format="bgr24"), (int(w * s), int(h * s)), interpolation=cv2.INTER_AREA)
                  for n, fr in iter_frames(clip) if n < N)
        motion = analyse_frames(frames, s).model_dump(mode="json")
    ctx = motion_context(motion) if motion else None
    rp = presets.default_render_params(Settings(), w, h).model_dump(mode="json")
    # reference faces: union of every face view, merged, >= 0.3
    ref = {r["n"]: [x for x in merge_dets([[*b[:4], b[4], "face"] for v in ("full", "tiles", "up2")
                                           for b in r["f_" + v]]) if x[4] >= REF_THR] for r in rows}
    rects = {v: _tile_rects(w, h, v) for v in ("tiles", "up2")}
    results = {}
    for name, (fc, hc, stagger) in CONFIGS.items():
        face_frames, head_frames = {}, {}
        cost = 0.0
        for r in rows:
            n = r["n"]
            fd, ran = [], False
            for v in ("full", "tiles", "up2"):
                sel = _select(r, "f", v, fc[v], n, stagger, rects.get(v))
                if sel is not None:
                    ran = True
                    fd += [[*b[:4], b[4], "face"] for b in sel]
                    frac = 1.0 if v == "full" or not stagger or fc[v] == 1 else 1.0 / fc[v]
                    cost += tim["f_" + v] * frac if stagger or n % max(1, fc[v]) == 0 else 0.0
            if ran:
                face_frames[n] = [(x[:4], x[4]) for x in merge_dets(fd)]
            hd, ran = [], False
            for v in ("full", "tiles"):
                sel = _select(r, "h", v, hc[v], n, stagger, rects.get(v))
                if sel is not None:
                    ran = True
                    hd += sel
                    frac = 1.0 if v == "full" or not stagger or hc[v] == 1 else 1.0 / hc[v]
                    cost += tim["h_" + v] * frac
            if ran:
                head_frames[n] = [(x[:4], x[4]) for x in hd]
        objs = []
        nid = [1]
        cam = Camera(ctx)
        cuts = motion["cuts"] if motion else None
        o, _ = track_class(face_frames, N, fps, "face", 0.3, cuts, cam, w, h, next_id=nid)
        objs += o
        if head_frames:
            o, _ = track_class(head_frames, N, fps, "head", 0.3, cuts, cam, w, h, next_id=nid)
            objs += o
        plan = {"rev": 0, "video": {"width": w, "height": h, "n_frames": N, "fps": [30, 1]}, "render": rp,
                "objects": [{"id": f"t{i}", "cls": o["cls"], "origin": "detector", "enabled": True,
                             "keys": o["keys"], "span": None, "follow": "none"} for i, o in enumerate(objs)]}
        buckets = {"<16": [0, 0], "16-32": [0, 0], "32+": [0, 0], "all": [0, 0]}
        area = 0.0
        for n in range(N):
            boxes = materialise(plan, n, ctx)
            mask = np.zeros((h // 2 + 1, w // 2 + 1), bool)
            for b in boxes:
                mask[b[1] // 2:b[3] // 2, b[0] // 2:b[2] // 2] = True
            area += mask.mean()
            for x in ref[n]:
                fh = x[3] - x[1]
                k = "<16" if fh < 16 else ("16-32" if fh < 32 else "32+")
                x0, y0 = int(max(0, x[0]) // 2), int(max(0, x[1]) // 2)
                x1, y1 = int(np.ceil(min(w, x[2]) / 2)), int(np.ceil(min(h, x[3]) / 2))
                cov = mask[y0:max(y0 + 1, y1), x0:max(x0 + 1, x1)].mean()
                for kk in (k, "all"):
                    buckets[kk][1] += 1
                    buckets[kk][0] += cov >= 0.9
        results[name] = {"ms_per_frame": round(1000 * cost / N), "objects": len(objs),
                         "area_pct": round(100 * area / N, 1),
                         **{k: (round(100 * a / b, 1) if b else None) for k, (a, b) in buckets.items()},
                         "n_ref": buckets["all"][1]}
        print(name, results[name], flush=True)
    return results


if __name__ == "__main__":
    if sys.argv[1] == "cache":
        cache(sys.argv[2], int(sys.argv[3]), sys.argv[4])
    elif sys.argv[1] == "cadence":
        cadence(sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else None)
