"""Per-frame detector schedule (cadence) for a preset.

Base numbers come from common.presets.PRESETS (frozen); DETECT_OVERRIDES holds the P13-measured choices that
differ from them (reported as a contract change request) plus scheduling knobs the frozen table has no field
for: stagger (spread a tile pass over `every` frames: tile i runs when (n + i) % every == 0, so each image region
is still visited every `every` frames but the per-frame cost is flat), skip_static (TileCache), lanes (CoreML
sessions run concurrently for SCRFD tiles).

"Full set" frames run every enabled pass of the preset with all tiles: frame 0, a cut and the 2 frames after it,
frames whose global motion mag exceeds full_set_motion_px (motion.json), and without motion.json, frames whose
thumbnail changed a lot (scene change proxy)."""
from __future__ import annotations

import copy

from ..common.presets import PRESETS

# P13 cadence study (bench/p13.py: cached per-view detections on crowd 720p / street 1080p / portrait 1080x1920,
# real tracker + materialisation, scored against the every-view-every-frame reference): staggering the tile passes
# costs nothing and helps small faces; a sparse staggered 2x-tile pass is the cheapest large recall gain
# (street 1080p, ref >= 0.3: balanced 86.4 % -> 97.8 %, ref >= 0.5: 98.2 -> 99.6 %) for ~+350 ms/frame;
# thorough with 2x tiles every 2nd frame reaches 99.2 / 99.9 % (the common table's up2 every 4th: 95.2 / 99.7 %).
DETECT_OVERRIDES: dict[str, dict] = {
    "fast": {"stagger": True, "skip_static": True, "lanes": 2},
    "balanced": {"face": {"up2_every": 6}, "stagger": True, "skip_static": True, "lanes": 2},
    "thorough": {"face": {"up2_every": 2}, "stagger": True, "skip_static": False, "lanes": 2},
}
FULL_SET_AFTER_CUT = 3          # cut frame + 2 following
SCENE_CHANGE_MAD = 18.0         # thumbnail mean abs diff that counts as a scene change without motion.json

# detector id -> (preset section, {view: preset key})
PASSES = {
    "scrfd10g": ("face", {"full": "full_every", "tiles": "tiles_every", "up2": "up2_every"}),
    "rtmo_head": ("head", {"full": "full_every", "tiles": "tiles_every"}),
    "plate_yolov9t": ("plate", {"full": "full_every", "tiles": "tiles_every"}),
    "vision_text": ("text", {"full": "every"}),
}


def preset_config(name: str) -> dict:
    cfg = copy.deepcopy(PRESETS[name])
    for k, v in DETECT_OVERRIDES.get(name, {}).items():
        if isinstance(v, dict) and isinstance(cfg.get(k), dict):
            cfg[k].update(v)
        else:
            cfg[k] = v
    return cfg


# What a "full set" frame forces, by trigger. A cut (no tracks yet) runs everything; fast motion (tracks exist but
# move far between sparse tile passes) runs every native-tile pass and full frames, not the expensive 2x tiles
# (P13: on a moving-camera street clip 11 % of frames were motion-triggered and 2x tiles there cost +25 %).
FORCED = {"cut": {"full", "tiles", "up2"}, "motion": {"full", "tiles"}}


def frame_jobs(n: int, cfg: dict, det_ids: list[str], rects: dict[tuple[str, str], list], full_set
               ) -> dict[str, tuple[tuple[str, ...], dict]]:
    """{det_id: (views, subsets)} to run on frame n. rects[(det_id, view)] = all tile rects of that view.
    full_set: False, True / "cut" (everything) or "motion" (FORCED["motion"])."""
    forced = FORCED["cut"] if full_set is True else FORCED.get(full_set or "", set())
    out = {}
    stagger = cfg.get("stagger", False)
    for d in det_ids:
        sec, views = PASSES[d]
        views_run, subsets = [], {}
        for v, key in views.items():
            every = int(cfg.get(sec, {}).get(key, 0) or 0)
            if every <= 0:
                continue
            if v == "full":
                if v in forced or n % every == 0:
                    views_run.append(v)
                continue
            all_r = rects.get((d, v), [])
            if not all_r:
                continue
            if v in forced or every == 1:
                views_run.append(v)
            elif stagger:
                sub = [r for i, r in enumerate(all_r) if (n + i) % every == 0]
                if sub:
                    views_run.append(v)
                    subsets[v] = sub
            elif n % every == 0:
                views_run.append(v)
        if views_run:
            out[d] = (tuple(views_run), subsets)
    return out


def full_set_frames(n_frames: int, cuts: list[int] | None, mag: list[float] | None, thr: float) -> dict[int, str]:
    """{n: "cut" | "motion"} for frames that force passes (frame 0 counts as a cut)."""
    s: dict[int, str] = {}
    for i, m in enumerate(mag or []):
        if m > thr:
            s[i] = "motion"
    s[0] = "cut"
    for c in cuts or []:
        for k in range(c, min(n_frames, c + FULL_SET_AFTER_CUT)):
            s[k] = "cut"
    return s
