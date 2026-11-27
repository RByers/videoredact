"""ByteTrack-style tracker + the leak-prevention chain (ARCHITECTURE §8, PDT Q3). Pure functions over plain data.

Chain per class and per shot (never across a cut):
  1. high/low split: dets >= hi associate first (Hungarian IoU on 1.6x boxes predicted with camera motion +
     residual velocity), dets in [apply, hi) in a second association; every unmatched det >= apply starts a track
     (no confirmation step: an unconfirmed track is still redacted, L2)
  2. max age 1 s (in frames, independent of the detector cadence)
  3. co-temporal duplicate merge (IoS > 0.5 on >= 60 % of shared frames; union box)
  4. fragment linking: B starts <= link_gap after A ends and A's prediction overlaps B's first box
  5. gaps inside an object are filled by the plan's linear interpolation (+ motion margin at materialisation);
     gaps > long_gap are flagged `long_gap:a-b`
  6. explicit `pad` keys pad_s before/after (extrapolated with the track's velocity, grown with the distance,
     clipped to the shot)
  7. det-key compaction: drop det keys the interpolation between kept keys reproduces to within key_buffer (half)
     of the class's render buffer, across ordinary detector-cadence gaps (few keys = easy path editing)
Then over all classes' objects: head absorption into faces and overlapping-object dedup (dedup_overlapping: a
face/head object that overlaps a more reliable one on most of its frames is merged into it as a box union).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Optional, Sequence

import numpy as np
from scipy.optimize import linear_sum_assignment

from ..common.plan import LAG_FRAMES
from ..detect.boxes import iou_matrix, ios_matrix, scale_box

DEFAULTS = dict(hi=0.6, iou_hi=0.25, iou_lo=0.4, match_scale=1.6, max_age_s=1.0, link_gap_s=1.5,
                long_gap_s=0.4, weak_gap_s=0.4, pad_s=0.5, pad_grow=0.15, compact_tol=0.02, key_buffer=0.5, dup_ios=0.5,
                dup_frac=0.6, min_dets=3, keep_score={"face": 0.7}, overlap_ios=0.5, max_apart_s=0.5)


@dataclass
class Trk:
    id: int
    cls: str
    obs: dict = field(default_factory=dict)          # n -> (box np(4), score)
    vel: np.ndarray = field(default_factory=lambda: np.zeros(4))
    last_n: int = -1

    @property
    def first_n(self) -> int:
        return min(self.obs)

    def max_score(self) -> float:
        return max(s for _, s in self.obs.values())


class Camera:
    """Camera motion helper over common.plan.MotionCtx (None = no motion data: identity)."""

    def __init__(self, ctx=None):
        self.ctx = ctx if ctx is not None and getattr(ctx, "C", None) is not None else None

    def carry(self, box: np.ndarray, p: int, q: int) -> np.ndarray:
        if self.ctx is None or p == q or not self.ctx.reliable(p, q):
            return box
        x0, y0, x1, y1 = self.ctx.warp((p, *box), p, q)
        return np.array([x0, y0, x1, y1])


def _translation(d: np.ndarray) -> np.ndarray:
    """Box delta -> pure translation of the centre [dx, dy, dx, dy]."""
    dx, dy = (d[0] + d[2]) / 2, (d[1] + d[3]) / 2
    return np.array([dx, dy, dx, dy])


def _size_ok(a: np.ndarray, b: np.ndarray, r: float = 1.8) -> bool:
    sa, sb = max(a[2] - a[0], a[3] - a[1], 1e-6), max(b[2] - b[0], b[3] - b[1], 1e-6)
    return 1 / r <= sb / sa <= r


def _predict(t: Trk, n: int, cam: Camera) -> np.ndarray:
    b = cam.carry(t.obs[t.last_n][0], t.last_n, n)
    return b + t.vel * (n - t.last_n)


def _update(t: Trk, n: int, box: np.ndarray, score: float, cam: Camera) -> None:
    dt = max(1, n - t.last_n)
    carried = cam.carry(t.obs[t.last_n][0], t.last_n, n)
    dv = _translation(box - carried) / dt         # residual centre velocity only (no size extrapolation)
    size = max(box[2] - box[0], box[3] - box[1], 1.0)
    dv = np.clip(dv, -0.5 * size, 0.5 * size)
    t.vel = 0.6 * t.vel + 0.4 * dv if len(t.obs) > 1 else dv
    t.obs[n] = (box, score)
    t.last_n = n


def _associate(tracks: list[Trk], dets: list, n: int, thr: float, scale: float, cam: Camera):
    if not tracks or not dets:
        return [], list(range(len(tracks))), list(range(len(dets)))
    pb = [scale_box(_predict(t, n, cam), scale) for t in tracks]
    db = [scale_box(d[0], scale) for d in dets]
    m = iou_matrix(pb, db)
    for i, t in enumerate(tracks):                  # gate: a face does not change size 2x between detections
        last = t.obs[t.last_n][0]
        for j, d in enumerate(dets):
            if m[i, j] > 0 and not _size_ok(last, d[0]):
                m[i, j] = 0.0
    r, c = linear_sum_assignment(-m)
    matches = [(i, j) for i, j in zip(r, c) if m[i, j] >= thr]
    mi, mj = {i for i, _ in matches}, {j for _, j in matches}
    return matches, [i for i in range(len(tracks)) if i not in mi], [j for j in range(len(dets)) if j not in mj]


def bytetrack(frames: Sequence[tuple[int, list]], fps: float, apply_thr: float, cls: str, p: dict,
              cam: Camera, next_id: list[int]) -> list[Trk]:
    """frames: [(n, [(box np4, score), ...])] for ONE shot, sorted by n, only frames the detector ran on."""
    hi = max(p["hi"], apply_thr)
    max_age = max(1, int(round(p["max_age_s"] * fps)))
    weak_age = max(1, int(round(p["weak_gap_s"] * fps)))
    active: list[Trk] = []
    done: list[Trk] = []
    for n, dets in frames:
        dets = [d for d in dets if d[1] >= apply_thr]
        high = [d for d in dets if d[1] >= hi]
        low = [d for d in dets if d[1] < hi]
        m, ut, ud = _associate(active, high, n, p["iou_hi"], p["match_scale"], cam)
        for i, j in m:
            _update(active[i], n, high[j][0], high[j][1], cam)
        rest = [active[i] for i in ut]
        new = [high[j] for j in ud]
        m2, _, ud2 = _associate(rest, low, n, p["iou_lo"], p["match_scale"], cam)
        for i, j in m2:
            _update(rest[i], n, low[j][0], low[j][1], cam)
        new += [low[j] for j in ud2]               # low dets also start tracks (recall first)
        for box, score in new:
            t = Trk(id=next_id[0], cls=cls)
            next_id[0] += 1
            t.obs[n] = (box, score)
            t.last_n = n
            active.append(t)
        still = []
        for t in active:
            # weak tracks (never >= hi) are not held long: sporadic low-score false positives would otherwise be
            # bridged by long interpolations; their pad keys still cover 0.5 s each side
            age = max_age if t.max_score() >= hi else weak_age
            (done if n - t.last_n > age else still).append(t)
        active = still
    return done + active


def merge_duplicates(tracks: list[Trk], p: dict) -> tuple[list[Trk], int]:
    byf: dict[int, list] = {}
    for t in tracks:
        for n, (b, _) in t.obs.items():
            byf.setdefault(n, []).append((t.id, b))
    ok: dict[tuple, int] = {}
    shared: dict[tuple, int] = {}
    for n, lst in byf.items():
        if len(lst) < 2:
            continue
        ids = [i for i, _ in lst]
        m = ios_matrix([b for _, b in lst], [b for _, b in lst])
        iu = iou_matrix([b for _, b in lst], [b for _, b in lst])
        for x in range(len(lst)):
            for y in range(x + 1, len(lst)):
                if m[x, y] <= 0.05:
                    continue
                k = (min(ids[x], ids[y]), max(ids[x], ids[y]))
                shared[k] = shared.get(k, 0) + 1
                # IoS alone would merge a small face inside a big head box of another class; same class here, and
                # require a minimum IoU so a tiny face next to a large one is not swallowed
                if m[x, y] > p["dup_ios"] and iu[x, y] > 0.2:
                    ok[k] = ok.get(k, 0) + 1
    by_id = {t.id: t for t in tracks}
    # count every frame both tracks exist (not just overlapping frames) for the fraction
    alive = {t.id: set(t.obs) for t in tracks}
    parent: dict[int, int] = {}

    def root(i: int) -> int:
        while i in parent:
            i = parent[i]
        return i
    merges = 0
    for k, c in sorted(ok.items(), key=lambda kv: -kv[1]):
        both = len(alive[k[0]] & alive[k[1]])
        if c >= 2 and c >= p["dup_frac"] * both:
            ra, rb = root(k[0]), root(k[1])
            if ra != rb:
                parent[rb] = ra
                merges += 1
    for i in sorted(parent):
        a, b = by_id[root(i)], by_id[i]
        for n, (bb, sc) in b.obs.items():
            if n not in a.obs:
                a.obs[n] = (bb, sc)
            else:
                ab, asc = a.obs[n]
                a.obs[n] = (np.array([min(ab[0], bb[0]), min(ab[1], bb[1]), max(ab[2], bb[2]), max(ab[3], bb[3])]),
                            max(asc, sc))
        a.last_n = max(a.obs)
    return [t for t in tracks if t.id not in parent], merges


def _end_velocity(t: Trk, at_end: bool, k: int = 5) -> np.ndarray:
    ns = sorted(t.obs)
    seq = ns[-k:] if at_end else ns[:k]
    if len(seq) < 2:
        return np.zeros(4)
    return _translation(t.obs[seq[-1]][0] - t.obs[seq[0]][0]) / max(1, seq[-1] - seq[0])


def link_fragments(tracks: list[Trk], fps: float, p: dict, cam: Camera) -> tuple[list[Trk], int]:
    gap_max = max(1, int(round(p["link_gap_s"] * fps)))
    weak_gap = max(1, int(round(p["weak_gap_s"] * fps)))
    hi = p["hi"]
    starts: dict[int, list[Trk]] = {}
    for b in tracks:
        starts.setdefault(b.first_n, []).append(b)
    start_ns = sorted(starts)
    cands = []
    for a in tracks:
        ea = a.last_n
        va = _end_velocity(a, True)
        i0 = np.searchsorted(start_ns, ea + 1)
        for sn in start_ns[i0:]:
            g = sn - ea
            if g > gap_max:
                break
            for b in starts[sn]:
                if b is a or b.cls != a.cls:
                    continue
                if g > weak_gap and (a.max_score() < hi or b.max_score() < hi):
                    continue
                pa = cam.carry(a.obs[ea][0], ea, sn) + va * g
                fb = b.obs[sn][0]
                ov = iou_matrix([scale_box(pa, 2.0)], [scale_box(fb, 2.0)])[0, 0]
                sa = max(a.obs[ea][0][2] - a.obs[ea][0][0], 1.0)
                sb = max(fb[2] - fb[0], 1.0)
                if ov > 0.2 and 0.5 < sb / sa < 2.0:
                    cands.append((g, -ov, a.id, b.id))
    by_id = {t.id: t for t in tracks}
    parent: dict[int, int] = {}
    used_end, used_start = set(), set()
    for g, _, ai, bi in sorted(cands):
        if ai in used_end or bi in used_start:
            continue
        used_end.add(ai)
        used_start.add(bi)
        parent[bi] = ai

    def root(i: int) -> int:
        while i in parent:
            i = parent[i]
        return i
    for bi in sorted(parent, key=lambda i: by_id[i].first_n):
        a, b = by_id[root(bi)], by_id[bi]
        a.obs.update(b.obs)
        a.last_n = max(a.obs)
        a.vel = b.vel
    return [t for t in tracks if t.id not in parent], len(parent)


def compact(keys: list[list], tol_frac: float, min_px: float = 1.0, buffer: dict | None = None,
            buffer_frac: float = 0.0, max_gap: int = 3) -> list[list]:
    """Drop det keys whose box is reproduced by linear interpolation between the kept neighbours.

    Tolerance per key and box edge: max(min_px, tol_frac x box size), widened with a `buffer` = {margin_pct,
    margin_up_pct, min_margin_px, scale} (the class geometry the plan materialises with) to a fraction of the margin
    that is drawn around the box anyway. Inward (the interpolated edge cuts into the detection) up to buffer_frac x
    the margin on that edge, so a dropped detection stays inside the redacted region with (1 - buffer_frac) of its
    buffer to spare; outward (the box is merely a bit bigger than the detection) up to twice that, so a detector
    that alternates between a tight and a loose box (RTMO heads) does not pin a key on every frame. With a buffer,
    the merged segment's motion margin (CONTRACTS.md §5.2: LAG, peaking mid-way between two det keys) is also held
    to 2 x the smallest inward tolerance, so a fast mover keeps enough keys that its box does not balloon between
    them.

    Only det keys are dropped, and only inside runs whose key-to-key gaps are <= max_gap frames (the detector
    cadence): keys next to a longer gap and non-det keys are always kept. Greedy furthest reach with a running
    slope interval per coordinate (O(1) per key), so a long static track compacts in linear time."""
    if len(keys) <= 2:
        return keys
    use_buf = buffer is not None and buffer_frac > 0

    def tols(k: list) -> tuple[list[float], list[float]]:
        """(below, above): how far the line may pass below / above each of x0, y0, x1, y1 of key k."""
        w, h = k[3] - k[1], k[4] - k[2]
        base = max(min_px, tol_frac * max(w, h))
        if not use_buf:
            return [base] * 4, [base] * 4
        s = buffer.get("scale", 1.0)
        mx = max(buffer["min_margin_px"], s * buffer["margin_pct"] * w)
        my = max(buffer["min_margin_px"], s * buffer["margin_pct"] * h)
        up = s * buffer.get("margin_up_pct", 0.0) * h
        inward = [max(base, buffer_frac * m) for m in (mx, my + up, mx, my)]
        outward = [2.0 * t for t in inward]
        # x0 / y0 cut in when the line is above the detection, x1 / y1 when it is below
        return outward[:2] + inward[2:], inward[:2] + outward[2:]

    def lag(a: list, b: list) -> float:
        d = max(abs((b[1] + b[3]) - (a[1] + a[3])), abs((b[2] + b[4]) - (a[2] + a[4]))) / 2.0
        return 0.5 * d * min(1.0, 2.0 * LAG_FRAMES / max(1, b[0] - a[0]))

    out = [keys[0]]
    i, last = 0, len(keys) - 1
    while i < last:
        a = keys[i]
        best = i + 1
        lo, hi = [-math.inf] * 4, [math.inf] * 4       # feasible slopes (px / frame) of the line from a
        lag_cap = math.inf
        for c in range(i + 1, last):
            k, b = keys[c], keys[c + 1]                  # drop k (an intermediate), extend the segment to b
            if k[5] != "det" or k[0] - keys[c - 1][0] > max_gap or b[0] - k[0] > max_gap:
                break
            dt = k[0] - a[0]
            below, above = tols(k)
            for j in range(4):
                lo[j] = max(lo[j], (k[j + 1] - below[j] - a[j + 1]) / dt)
                hi[j] = min(hi[j], (k[j + 1] + above[j] - a[j + 1]) / dt)
            db = b[0] - a[0]
            if not all(lo[j] <= (b[j + 1] - a[j + 1]) / db <= hi[j] for j in range(4)):
                break
            if use_buf:
                lag_cap = min(lag_cap, 2.0 * min(below[2:] + above[:2]))
                if lag(a, b) > lag_cap:
                    break
            best = c + 1
        out.append(keys[best])
        i = best
    return out


def compact_args(p: dict, fps: float, buffer: dict | None) -> dict:
    """compact() keyword arguments for a class: tolerance from its render buffer, across detector-cadence gaps up to
    long_gap (longer gaps are flagged and keep their end keys)."""
    lg = max(2, int(round(p["long_gap_s"] * fps)))
    return {"tol_frac": p["compact_tol"], "buffer": buffer, "buffer_frac": p["key_buffer"], "max_gap": max(3, lg)}


def object_keys(t: Trk, shot: tuple[int, int], width: float, height: float, fps: float, p: dict,
                buffer: dict | None = None) -> tuple[list[list], list[str], list[list]]:
    """Track -> sorted keys (det + pad, compacted), flags (long_gap, edge_start, edge_end) and the uncompacted keys
    (every detection + pads). buffer: the class's render geometry {margin_pct, margin_up_pct, min_margin_px, scale}
    (compaction tolerance; None = compact_tol only)."""
    ns = sorted(t.obs)
    keys = [[n, *[round(float(v), 2) for v in t.obs[n][0]], "det", round(float(t.obs[n][1]), 4)] for n in ns]
    flags = []
    lg = max(2, int(round(p["long_gap_s"] * fps)))
    for a, b in zip(ns, ns[1:]):
        if b - a > lg:
            flags.append(f"long_gap:{a}-{b}")
    raw = keys
    keys = compact(keys, **compact_args(p, fps, buffer))
    # weak objects (never >= hi, mostly sporadic false positives) get half the padding
    pad_s = p["pad_s"] if t.max_score() >= p["hi"] else 0.5 * p["pad_s"]
    pad = max(0, int(round(pad_s * fps)))

    def padded(box: np.ndarray, v: np.ndarray, d: int) -> list[float]:
        """Box moved by the end velocity (clamped to 5 % of its size per frame) and grown with the distance. The
        materialisation adds a motion margin of half the shift (+ global motion) on pad and interpolated frames,
        so the held position stays mostly covered too."""
        w0, h0 = box[2] - box[0], box[3] - box[1]
        vmax = 0.05 * max(w0, h0)
        b = box + np.clip(v, -vmax, vmax) * d
        w, h = b[2] - b[0], b[3] - b[1]
        g = p["pad_grow"] * (d / max(pad, 1))
        b = np.array([b[0] - g * w / 2, b[1] - g * h / 2, b[2] + g * w / 2, b[3] + g * h / 2])
        # keep the box near the frame (it may leave it; materialise clips)
        b[[0, 2]] = np.clip(b[[0, 2]], -w, width + w)
        b[[1, 3]] = np.clip(b[[1, 3]], -h, height + h)
        if b[2] - b[0] < 2 or b[3] - b[1] < 2:
            b = box
        return [round(float(x), 2) for x in b]
    edge = lambda b: b[0] <= 0.02 * width or b[1] <= 0.02 * height or b[2] >= 0.98 * width or b[3] >= 0.98 * height
    if edge(t.obs[ns[0]][0]):
        flags.append("edge_start")
    if edge(t.obs[ns[-1]][0]):
        flags.append("edge_end")
    if pad:
        d0 = min(pad, ns[0] - shot[0])
        if d0 > 0:
            keys.insert(0, [ns[0] - d0, *padded(t.obs[ns[0]][0], -_end_velocity(t, False), d0), "pad", 0.0])
            raw = [keys[0]] + raw
        d1 = min(pad, shot[1] - ns[-1])
        if d1 > 0:
            keys.append([ns[-1] + d1, *padded(t.obs[ns[-1]][0], _end_velocity(t, True), d1), "pad", 0.0])
            raw = raw + [keys[-1]]
    return keys, flags, raw


def shots(n_frames: int, cuts: Optional[Sequence[int]]) -> list[tuple[int, int]]:
    edges = [0] + sorted(c for c in (cuts or []) if 0 < c < n_frames) + [n_frames]
    return [(a, b - 1) for a, b in zip(edges, edges[1:]) if b > a]


def track_class(frames: dict[int, list], n_frames: int, fps: float, cls: str, apply_thr: float,
                cuts: Optional[Sequence[int]], cam: Camera, width: float, height: float, p: dict | None = None,
                next_id: list[int] | None = None, buffer: dict | None = None) -> tuple[list[dict], dict]:
    """frames: {n: [(box, score), ...]} (frames the detector ran on). Returns objects
    [{cls, keys, flags, max_score, n_det, shot, first, last, raw, compact}] and stats; raw = the uncompacted keys
    (every detection; head absorption and flags look at those), compact = the compact() arguments used.
    buffer: see object_keys."""
    p = {**DEFAULTS, **(p or {})}
    next_id = next_id if next_id is not None else [1]
    objs, st = [], {"raw_tracks": 0, "dup_merges": 0, "links": 0}
    for shot in shots(n_frames, cuts):
        fr = [(n, [(np.asarray(b, float), s) for b, s in frames[n]]) for n in sorted(frames)
              if shot[0] <= n <= shot[1]]
        trs = bytetrack(fr, fps, apply_thr, cls, p, cam, next_id)
        st["raw_tracks"] += len(trs)
        trs, k = merge_duplicates(trs, p)
        st["dup_merges"] += k
        trs, k = link_fragments(trs, fps, p, cam)
        st["links"] += k
        for t in trs:
            keys, flags, raw = object_keys(t, shot, width, height, fps, p, buffer)
            objs.append({"cls": cls, "keys": keys, "flags": flags, "max_score": round(t.max_score(), 4),
                         "n_det": len(t.obs), "shot": shot, "first": min(t.obs), "last": max(t.obs),
                         "raw": raw, "compact": compact_args(p, fps, buffer)})
    return objs, st


def drop_flickers(objs: list[dict], p: dict | None = None) -> list[dict]:
    """Remove objects with fewer than min_dets detections whose best score is below keep_score: one- or two-frame
    blips (texture, hands, crowd clutter) that would otherwise each become a redaction object. keep_score is per
    class (absent = no exception): RTMO head boxes score high on keypoint clutter, so short heads always go. Runs
    after fragment linking, so a real face that flickers in and out is already joined into one longer object.
    Returns the dropped objects (the stage turns dropped faces into unredacted "possible face" candidates)."""
    p = {**DEFAULTS, **(p or {})}
    dropped = [o for o in objs if o["n_det"] < p["min_dets"] and o["max_score"] < p["keep_score"].get(o["cls"], 2.0)]
    ids = {id(o) for o in dropped}
    objs[:] = [o for o in objs if id(o) not in ids]
    return dropped


# ------------------------------------------------------------------------------------------------ head absorption
def _box_at_keys(keys: list[list], n: int, ns: Optional[Sequence[int]] = None) -> Optional[list[float]]:
    """Linear interpolation of an object's key boxes at frame n (None outside its span). ns: [k[0] for k in keys]."""
    if n < keys[0][0] or n > keys[-1][0]:
        return None
    i = int(np.searchsorted(ns if ns is not None else [k[0] for k in keys], n, side="right")) - 1
    a = keys[i]
    if a[0] == n or i + 1 >= len(keys):
        return list(a[1:5])
    b = keys[i + 1]
    t = (n - a[0]) / (b[0] - a[0])
    return [a[j] + t * (b[j] - a[j]) for j in range(1, 5)]


def _contains_frac(inner: Sequence[float], outer: Sequence[float]) -> float:
    ix = max(0.0, min(inner[2], outer[2]) - max(inner[0], outer[0]))
    iy = max(0.0, min(inner[3], outer[3]) - max(inner[1], outer[1]))
    area = max(1e-6, (inner[2] - inner[0]) * (inner[3] - inner[1]))
    return ix * iy / area


def absorb_heads(objs: list[dict], min_common: int = 3, min_match: float = 0.6, max_apart: int = 15) -> int:
    """Merge RTMO head objects into the face object of the same person (same shot): a head object whose det boxes
    contain (>= 60 % of the face area) the face object's box on >= 60 % of the frames both cover (and >= 3 such
    frames) is absorbed into that face object. The merged object's keys are the union of both key frame sets, each
    box the union of both objects' (interpolated) boxes, so it covers every frame and pixel either object covered
    (the union of two piecewise-linear boxes sampled at all knots of both, then interpolated linearly, contains
    both: min of linear functions is concave, max convex). Several head fragments can join one face. A head that is
    clearly apart from the face (`_apart_run`) for more than max_apart consecutive frames is a tracker identity switch
    onto someone else and is not absorbed (its union would smear across two people). Returns the number of head
    objects absorbed (removed from objs)."""
    faces = [o for o in objs if o["cls"] == "face"]
    absorbed = 0
    for h in [o for o in objs if o["cls"] == "head"]:
        hdet = [k for k in h.get("raw") or h["keys"] if k[5] == "det"] or h["keys"]
        best, best_hits = None, 0
        for f in faces:
            if f["shot"] != h["shot"]:
                continue
            common = hits = 0
            fns = [k[0] for k in f["keys"]]
            for k in hdet:
                fb = _box_at_keys(f["keys"], k[0], fns)
                if fb is None:
                    continue
                common += 1
                if _contains_frac(fb, k[1:5]) >= 0.6:
                    hits += 1
            if common >= min_common and hits >= min_match * common and hits > best_hits \
                    and _apart_run(f["keys"], h["keys"]) <= max_apart:
                best, best_hits = f, hits
        if best is None:
            continue
        _union_into(best, h)
        objs.remove(h)
        absorbed += 1
    return absorbed


def _det_span(keys: list[list]) -> tuple[int, int]:
    dk = [k[0] for k in keys if k[5] == "det"] or [k[0] for k in keys]
    return dk[0], dk[-1]


def _union_into(keep: dict, other: dict) -> None:
    """Merge `other` into `keep` without losing any detection: keys at both key frame sets, each box the union of
    both objects' (interpolated) boxes, so the result covers every frame and pixel either object's detections
    covered (min of linear functions is concave, max convex). Det counts add up, the span and flags are the union.
    Built from the uncompacted keys (`raw`: every detection of both) when present and then compacted again with
    keep's tolerance, so the merged path is as sparse as a single track's.

    Evidence beats guesses: pad keys (an extrapolated, growing hold before the first / after the last detection) are
    only used where neither object is detected. Where one object's pad overlaps the other's detections the pad is
    dropped, else a held pad unioned with a fast-moving detected box (camera whip, person walking off) smears into
    a box many times the face. Before both objects the earlier-starting object's pre-pad is used, after both the
    later-ending object's post-pad."""
    objs = (keep, other)
    keys = [o.get("raw") or o["keys"] for o in objs]
    spans = [_det_span(k) for k in keys]
    first_start = min(range(2), key=lambda i: spans[i][0])
    last_end = max(range(2), key=lambda i: spans[i][1])

    def sources(n: int) -> list[int]:
        inside = [i for i in range(2) if spans[i][0] <= n <= spans[i][1]]
        if inside:
            return inside
        if n < min(sp[0] for sp in spans):
            return [first_start]
        if n > max(sp[1] for sp in spans):
            return [last_end]
        return [0, 1]                                  # between the two det spans: bridge with both
    key_at = [{k[0]: k for k in ks} for ks in keys]
    ns = np.array(sorted(set(key_at[0]) | set(key_at[1])), dtype=float)
    at = [_boxes_at(ks, ns) for ks in keys]           # NaN outside an object's span
    union = []
    for r, n in enumerate(ns.astype(int).tolist()):
        src_i = sources(n)
        src = next((key_at[i][n] for i in src_i if n in key_at[i]), None)
        if src is None:
            continue                                   # a dropped guess of the other object
        boxes = [at[i][r] for i in src_i if not np.isnan(at[i][r][0])]
        u = [min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes)]
        union.append([n, *[round(float(v), 2) for v in u], src[5], *src[6:]])
    keep["raw"] = union
    keep["keys"] = compact(union, **keep["compact"]) if keep.get("compact") else union
    keep["n_det"] += other["n_det"]
    keep["first"], keep["last"] = min(keep["first"], other["first"]), max(keep["last"], other["last"])
    keep["flags"] = keep["flags"] + [f for f in other["flags"] if f not in keep["flags"]]


# ------------------------------------------------------------------------------- overlapping-object dedup
DEDUP_CLASSES = ("face", "head")


def _reliability(o: dict) -> float:
    """How much evidence an object has: sum of its detection scores (n_det x mean det-key score). A long, confident
    track beats a short or weak one; face and head scores are comparable enough for ranking."""
    sc = [k[6] for k in o.get("raw") or o["keys"] if k[5] == "det" and len(k) > 6]
    return o["n_det"] * (sum(sc) / len(sc) if sc else o.get("max_score", 0.0))


def _boxes_at(keys: list[list], ns: np.ndarray) -> np.ndarray:
    """(len(ns), 4) linear interpolation of an object's key boxes at frames ns (NaN outside its span)."""
    kn = np.array([k[0] for k in keys], float)
    out = np.full((len(ns), 4), np.nan)
    inside = (ns >= kn[0]) & (ns <= kn[-1])
    for c in range(4):
        out[inside, c] = np.interp(ns[inside], kn, [k[1 + c] for k in keys])
    return out


def _ios_rows(a: np.ndarray, b: np.ndarray, max_size_ratio: float = 3.0) -> np.ndarray:
    """Row-wise intersection over the smaller area of two (N, 4) box arrays; 0 where either is NaN or one box is
    more than max_size_ratio times the other's size (sqrt of the area ratio): a small head inside a huge, badly
    interpolated box is another person, not a duplicate."""
    ix = np.clip(np.minimum(a[:, 2], b[:, 2]) - np.maximum(a[:, 0], b[:, 0]), 0, None)
    iy = np.clip(np.minimum(a[:, 3], b[:, 3]) - np.maximum(a[:, 1], b[:, 1]), 0, None)
    area = lambda x: np.clip((x[:, 2] - x[:, 0]) * (x[:, 3] - x[:, 1]), 1e-6, None)
    lo, hi = np.minimum(area(a), area(b)), np.maximum(area(a), area(b))
    r = np.where(hi <= max_size_ratio ** 2 * lo, ix * iy / lo, 0.0)
    return np.nan_to_num(r, nan=0.0)


def _apart_run(ka: list[list], kb: list[list], apart_ios: float = 0.1) -> int:
    """Longest run of consecutive frames inside both objects' detection spans on which their (interpolated) boxes
    are clearly apart (intersection / smaller area < apart_ios). Two objects on one person never are for long; a
    long run means a track switched onto someone else, and merging them would smear one box across two people."""
    (a0, a1), (b0, b1) = _det_span(ka), _det_span(kb)
    n0, n1 = max(a0, b0), min(a1, b1)
    if n1 < n0:
        return 0
    ns = np.arange(n0, n1 + 1, dtype=float)
    apart = _ios_rows(_boxes_at(ka, ns), _boxes_at(kb, ns), max_size_ratio=np.inf) < apart_ios
    best = run = 0
    for x in apart:
        run = run + 1 if x else 0
        best = max(best, run)
    return best


def dedup_overlapping(objs: list[dict], ios: float = 0.5, frac: float = 0.6, max_samples: int = 400,
                      max_apart: int = 15) -> int:
    """Merge objects that redact the same face into the most reliable of them (one object per person).

    Several objects can sit on one face when the tracker splits it into tracks that overlap in time (so fragment
    linking cannot join them), when a weak second face box rides next to the real one, or when a head fragment is
    not absorbed by the face. An object W is redundant to a more reliable object S (same shot, face/head classes) if
    on >= `frac` of the frames between W's first and last detection, S exists and the two boxes overlap with
    intersection / smaller area >= `ios`. W is merged into the most reliable such S with `_union_into`, so nothing
    either covered is lost; a face/head pair keeps the class "face" (the larger margin). Weakest objects go first,
    so a chain of duplicates collapses into its strongest member. Never merged: objects clearly apart for more than
    max_apart consecutive frames (`_apart_run`). `frac` > 1 disables the pass. Returns the number
    of objects merged away (removed from objs)."""
    if frac > 1.0:
        return 0
    cand = [o for o in objs if o["cls"] in DEDUP_CLASSES]
    rel = {id(o): _reliability(o) for o in cand}
    merged = 0
    for w in sorted(cand, key=lambda o: rel[id(o)]):
        dk = [k for k in w["keys"] if k[5] == "det"] or w["keys"]
        n0, n1 = dk[0][0], dk[-1][0]
        ns = np.unique(np.linspace(n0, n1, min(max_samples, n1 - n0 + 1)).round())
        wb = _boxes_at(w["keys"], ns)
        best, best_rel = None, -1.0
        for s in cand:
            if s is w or s["shot"] != w["shot"] or rel[id(s)] < rel[id(w)] or (rel[id(s)] == rel[id(w)] and id(s) < id(w)):
                continue
            if s["keys"][-1][0] < n0 or s["keys"][0][0] > n1:
                continue
            hit = (_ios_rows(wb, _boxes_at(s["keys"], ns)) >= ios).mean()
            if hit >= frac and rel[id(s)] > best_rel and _apart_run(w["keys"], s["keys"]) <= max_apart:
                best, best_rel = s, rel[id(s)]
        if best is None:
            continue
        _union_into(best, w)
        if w["cls"] == "face":
            best["cls"] = "face"
        best["max_score"] = max(best["max_score"], w["max_score"])
        rel[id(best)] += rel[id(w)]
        cand.remove(w)
        objs.remove(w)
        merged += 1
    return merged
