"""Normative plan materialisation (CONTRACTS.md §5.2) and plan edit ops (§5.4).

Works on plain JSON dicts (plan.json as loaded) so the JS mirror (web/static/materialize.js) can follow it line by
line; golden vectors: tests/golden/materialize_vectors.json (both languages must match to 1e-6 px).
"""
from __future__ import annotations

import bisect
import copy
import math
from typing import Any, Iterable, Optional, Sequence

from pydantic import BaseModel

MEASURED = ("det", "manual", "prop")
DEFAULT_GEOMETRY = {"margin_pct": 0.0, "margin_up_pct": 0.0, "min_margin_px": 8.0}
MIN_CONF = 0.3
IDENT = (1.0, 0.0, 0.0, 0.0, 1.0, 0.0)
LAG_FRAMES = 8          # motion margin covers at most this many frames of the key-to-key speed (CONTRACTS.md §5.2)


def _d(x: Any) -> Any:
    return x.model_dump(mode="json", by_alias=True) if isinstance(x, BaseModel) else x


def compose(A: Sequence[float], B: Sequence[float]) -> tuple:
    """Affine A after B (apply B, then A). Exact operation order is normative (JS mirror)."""
    return (A[0] * B[0] + A[1] * B[3], A[0] * B[1] + A[1] * B[4], A[0] * B[2] + A[1] * B[5] + A[2],
            A[3] * B[0] + A[4] * B[3], A[3] * B[1] + A[4] * B[4], A[3] * B[2] + A[4] * B[5] + A[5])


def invert(A: Sequence[float]) -> tuple:
    det = A[0] * A[4] - A[1] * A[3]
    return (A[4] / det, -A[1] / det, (A[1] * A[5] - A[2] * A[4]) / det,
            -A[3] / det, A[0] / det, (A[2] * A[3] - A[0] * A[5]) / det)


class MotionCtx:
    """What materialisation needs from motion.json: mag (motion margin) and, if T is present, cumulative
    transforms C[n] = T[n] o C[n-1] (C[0] = identity) plus a prefix count of unreliable frames (cut or
    conf < MIN_CONF) so reliable(p, q) and warp(box, p, q) are O(1)."""

    def __init__(self, mag: Sequence[float] = (), T: Optional[Sequence] = None, conf: Optional[Sequence] = None,
                 cuts: Sequence[int] = ()):
        self.mag = list(mag or [])
        self.C: Optional[list] = None
        self.bad: list[int] = []
        if T:
            cutset = set(cuts or [])
            C, bad = [IDENT], [0]
            for m in range(1, len(T)):
                C.append(compose(T[m], C[-1]))
                bad.append(bad[-1] + (1 if (m in cutset or (conf is not None and conf[m] < MIN_CONF)) else 0))
            self.C, self.bad = C, bad

    def reliable(self, p: int, q: int) -> bool:
        lo, hi = min(p, q), max(p, q)
        return self.C is not None and 0 <= lo and hi < len(self.C) and self.bad[hi] - self.bad[lo] == 0

    def warp(self, k: Sequence, p: int, q: int) -> tuple[float, float, float, float]:
        """Bounding box of key k's box (frame p) carried by scene motion to frame q."""
        M = compose(self.C[q], invert(self.C[p]))
        xs, ys = [], []
        for (x, y) in ((k[1], k[2]), (k[3], k[2]), (k[1], k[4]), (k[3], k[4])):
            xs.append(M[0] * x + M[1] * y + M[2])
            ys.append(M[3] * x + M[4] * y + M[5])
        return min(xs), min(ys), max(xs), max(ys)


def motion_context(motion: Any) -> Optional[MotionCtx]:
    """MotionDoc / motion.json dict (T optional; the API serves it without T = no follow-scene) / None."""
    if motion is None:
        return None
    m = _d(motion)
    return MotionCtx(m.get("mag") or [], m.get("T"), m.get("conf"), m.get("cuts") or [])


def shot_bounds(n: int, n_frames: int, cuts: Sequence[int] = ()) -> tuple[int, int]:
    """[first, last] frame of the shot containing n (whole clip without motion data)."""
    cs = sorted(cuts)
    i = bisect.bisect_right(cs, n)
    return (cs[i - 1] if i > 0 else 0), (cs[i] - 1 if i < len(cs) else n_frames - 1)


def _lag(d: float, a: Sequence, b: Sequence) -> float:
    """Half of a key-to-key displacement d, capped at LAG_FRAMES frames of the average speed d / (b.n - a.n): slow
    motion across a long gap gets a small margin, fast motion across a short gap keeps half the distance."""
    return 0.5 * d * min(1.0, 2.0 * LAG_FRAMES / max(1, b[0] - a[0]))


def _mag_margin(a: Sequence, b: Sequence, mag: Sequence[float]) -> float:
    dc = max(abs((b[1] + b[3]) - (a[1] + a[3])), abs((b[2] + b[4]) - (a[2] + a[4]))) / 2.0
    gm = 0.0
    for m in range(a[0] + 1, min(b[0], len(mag) - 1) + 1):
        gm = max(gm, mag[m])
    return _lag(dc, a, b) + gm


def _ramp(a: Sequence, b: Sequence, t: float) -> float:
    """Weight of the motion margin at fraction t between keys a and b: 0 at a measured key, 1 at a non-measured
    one, parabolic in between (interpolation error grows with the distance from the measured keys), so the margin
    has no step where an interpolated stretch meets a key (CONTRACTS.md §5.2). Next to a `prop` key it is 0: the
    tracker measured every frame in between and its keys are compacted to <= 1 px of the straight line."""
    if a[5] == "prop" or b[5] == "prop":
        return 0.0
    ma, mb = a[5] in MEASURED, b[5] in MEASURED
    if ma and mb:
        return 4.0 * t * (1.0 - t)
    if ma:
        return t * (2.0 - t)
    if mb:
        return 1.0 - t * t
    return 1.0


def raw_box(obj: dict, n: int, ctx: Optional[MotionCtx] = None):
    """Undilated box at n -> (x0, y0, x1, y1, kind, mm) or None outside the span. kind: a key kind, "interp",
    "scene" or "hold". mm = motion margin before the max(w, h) cap (CONTRACTS.md §5.2)."""
    keys = obj["keys"]
    if not keys:
        return None
    s0, s1 = obj.get("span") or (keys[0][0], keys[-1][0])
    if n < s0 or n > s1:
        return None
    mag = ctx.mag if ctx is not None else []
    scene = obj.get("follow") == "scene" and ctx is not None and ctx.C is not None
    ns = [k[0] for k in keys]
    i = bisect.bisect_right(ns, n) - 1
    if i >= 0 and keys[i][0] == n:
        k = keys[i]
        a = keys[i - 1] if i > 0 else k
        b = keys[i + 1] if i + 1 < len(keys) else k
        mm = 0.0 if k[5] in MEASURED else _mag_margin(a, b, mag)
        return k[1], k[2], k[3], k[4], k[5], mm
    if i < 0 or i == len(keys) - 1:                       # before the first / after the last key (explicit span)
        k = keys[0] if i < 0 else keys[-1]
        if scene and ctx.reliable(k[0], n):
            x0, y0, x1, y1 = ctx.warp(k, k[0], n)
            return x0, y0, x1, y1, "scene", 0.0
        return k[1], k[2], k[3], k[4], "hold", 0.0
    a, b = keys[i], keys[i + 1]
    t = (n - a[0]) / (b[0] - a[0])
    if scene and ctx.reliable(a[0], b[0]):
        fa, fb = ctx.warp(a, a[0], n), ctx.warp(b, b[0], n)
        box = tuple(fa[j] + t * (fb[j] - fa[j]) for j in range(4))
        return (box[0], box[1], box[2], box[3], "scene",
                _ramp(a, b, t) * _lag(max(abs(fa[j] - fb[j]) for j in range(4)), a, b))
    return (a[1] + t * (b[1] - a[1]), a[2] + t * (b[2] - a[2]), a[3] + t * (b[3] - a[3]),
            a[4] + t * (b[4] - a[4]), "interp", _ramp(a, b, t) * _mag_margin(a, b, mag))


def box_at(obj: dict, n: int, ctx: Optional[MotionCtx] = None):
    """(x0, y0, x1, y1, kind) undilated, or None."""
    r = raw_box(obj, n, ctx)
    return None if r is None else r[:5]


def span_of(obj: dict) -> tuple[int, int]:
    return tuple(obj.get("span") or (obj["keys"][0][0], obj["keys"][-1][0]))


def materialise_object(plan: dict, obj: dict, n: int, ctx: Optional[MotionCtx] = None):
    """Final integer box (x0, y0, x1, y1, style, kind) of one object at n, or None. Ignores `enabled`."""
    r = raw_box(obj, n, ctx)
    if r is None:
        return None
    x0, y0, x1, y1, kind, mm = r
    w, h = x1 - x0, y1 - y0
    mm = min(mm, max(w, h))
    rp = plan["render"]
    g = rp["classes"].get(obj["cls"], DEFAULT_GEOMETRY)
    s = rp.get("margin_scale", 1.0)
    mx = max(g["min_margin_px"], s * g["margin_pct"] * w) + mm
    my = max(g["min_margin_px"], s * g["margin_pct"] * h) + mm
    up = s * g.get("margin_up_pct", 0.0) * h
    X0 = 2 * math.floor((x0 - mx) / 2)
    Y0 = 2 * math.floor((y0 - my - up) / 2)
    X1 = 2 * math.ceil((x1 + mx) / 2)
    Y1 = 2 * math.ceil((y1 + my) / 2)
    W, H = plan["video"]["width"], plan["video"]["height"]
    X0, Y0, X1, Y1 = max(0, X0), max(0, Y0), min(W, X1), min(H, Y1)
    if X1 <= X0 or Y1 <= Y0:
        return None
    return X0, Y0, X1, Y1, obj.get("style") or rp["style"], kind


def materialise(plan: Any, n: int, motion: Any = None, include_disabled: bool = False
                ) -> list[tuple[int, int, int, int, str, str]]:
    """All boxes to paint at frame n, in plan object order: (x0, y0, x1, y1, style, object_id).
    motion: MotionCtx (preferred: build once with motion_context), a motion doc/dict, or None."""
    plan = _d(plan)
    ctx = motion if isinstance(motion, MotionCtx) or motion is None else motion_context(motion)
    out = []
    for o in plan["objects"]:
        if not o.get("enabled", True) and not include_disabled:
            continue
        b = materialise_object(plan, o, n, ctx)
        if b is not None:
            out.append((b[0], b[1], b[2], b[3], b[4], o["id"]))
    return out


def materialise_all(plan: Any, motion: Any = None) -> dict[int, list]:
    """{n: materialise(plan, n, motion)} for every frame with at least one box (render / verify driver)."""
    plan = _d(plan)
    ctx = motion if isinstance(motion, MotionCtx) or motion is None else motion_context(motion)
    by: dict[int, list] = {}
    for o in plan["objects"]:
        if not o.get("enabled", True) or not o["keys"]:
            continue
        s0, s1 = span_of(o)
        for n in range(s0, s1 + 1):
            b = materialise_object(plan, o, n, ctx)
            if b is not None:
                by.setdefault(n, []).append((b[0], b[1], b[2], b[3], b[4], o["id"]))
    return {n: by[n] for n in sorted(by)}


def empty_plan(width: int, height: int, n_frames: int, fps: Sequence[int], settings: Any) -> dict:
    """Plan rev 0 with no objects (detect disabled = manual-only flow). Used by draft_plan when track was skipped."""
    from .presets import default_render_params
    st = _d(settings)
    from ..contracts.models import Settings
    rp = default_render_params(Settings.model_validate(st), width, height)
    return {"schema": "videoredact.plan/1", "rev": 0,
            "video": {"width": width, "height": height, "n_frames": n_frames, "fps": list(fps)},
            "render": _d(rp), "audio": {"mode": st.get("audio", "keep"), "mute": []}, "objects": [], "source": {}}


# ------------------------------------------------------------------------------------------------ edit ops
class OpError(ValueError):
    pass


def _find(plan: dict, oid: str) -> tuple[int, dict]:
    for i, o in enumerate(plan["objects"]):
        if o["id"] == oid:
            return i, o
    raise OpError(f"no object {oid}")


def _restore(plan: dict, oid: str, before: Optional[dict], at: Optional[int] = None) -> dict:
    """Inverse op that brings object `oid` back to `before` (None = did not exist) at list position `at`."""
    if before is None:
        return {"op": "delete", "id": oid}
    return {"op": "put", "object": before, "at": at}


def apply_ops(plan: Any, ops: Iterable[Any]) -> tuple[dict, list[dict], list[str]]:
    """Apply ops to a copy of plan -> (new_plan, inverse_ops, changed_ids). Inverse ops applied in order undo
    the whole request. rev is NOT changed here (the server bumps it). Raises OpError on invalid ops."""
    plan = copy.deepcopy(_d(plan))
    inverse: list[dict] = []
    changed: list[str] = []
    for op in ops:
        op = _d(op)
        kind = op["op"]
        if kind == "audio":
            inverse.insert(0, {"op": "audio", "audio": plan["audio"]})
            plan["audio"] = op["audio"]
            continue
        if kind == "render":
            inverse.insert(0, {"op": "render", "render": plan["render"]})
            plan["render"] = op["render"]
            continue
        if kind == "bulk_set":
            for oid in op["ids"]:
                _, o = _find(plan, oid)
                inverse.insert(0, _restore(plan, oid, copy.deepcopy(o)))
                o["enabled"] = op["enabled"]
                changed.append(oid)
            continue
        if kind == "put":
            obj = op["object"]
            try:
                i, old = _find(plan, obj["id"])
                inverse.insert(0, _restore(plan, obj["id"], copy.deepcopy(old)))
                plan["objects"][i] = copy.deepcopy(obj)
            except OpError:
                inverse.insert(0, _restore(plan, obj["id"], None))
                at = op.get("at")
                plan["objects"].insert(len(plan["objects"]) if at is None else at, copy.deepcopy(obj))
            changed.append(obj["id"])
            continue
        i, o = _find(plan, op["id"])
        before = copy.deepcopy(o)
        if kind == "delete":
            del plan["objects"][i]
        elif kind == "set":
            for f in ("enabled", "label", "cls", "follow"):
                if op.get(f) is not None:
                    o[f] = op[f]
            if op.get("style") is not None:
                o["style"] = None if op["style"] == "default" else op["style"]
        elif kind == "key":
            k = list(op["key"])
            ns = [x[0] for x in o["keys"]]
            j = bisect.bisect_left(ns, k[0])
            if j < len(ns) and ns[j] == k[0]:
                o["keys"][j] = k
            else:
                o["keys"].insert(j, k)
        elif kind == "del_key":
            o["keys"] = [x for x in o["keys"] if x[0] != op["n"]]
            if not o["keys"]:
                raise OpError("cannot delete the last key; delete the object instead")
        elif kind == "span":
            n0, n1, keys = op["n0"], op["n1"], o["keys"]
            if n1 < n0:
                raise OpError("span n1 < n0")
            if o.get("span") is not None:                # explicit span: move the ends, keep inner keyframes
                inside = [k for k in keys if n0 <= k[0] <= n1]
                if not inside:
                    near = keys[0] if n1 < keys[0][0] else keys[-1]
                    inside = [[min(max(near[0], n0), n1), *near[1:5], "manual", 0.0]]
                o["keys"], o["span"] = inside, [n0, n1]
                inverse.insert(0, _restore(plan, op["id"], before, i))
                changed.append(op["id"])
                continue
            new = {k[0]: list(k) for k in keys if n0 <= k[0] <= n1}
            for n in (n0, n1):                       # trim: pin the interpolated box at the new ends
                r = box_at(o, n)
                if r is not None and n not in new:
                    new[n] = [n, r[0], r[1], r[2], r[3], "pad", 0.0]
            if n0 < keys[0][0]:                      # extend: hold the nearest box
                new[n0] = [n0, *keys[0][1:5], "pad", 0.0]
            if n1 > keys[-1][0]:
                new[n1] = [n1, *keys[-1][1:5], "pad", 0.0]
            o["keys"] = [new[n] for n in sorted(new)]
        elif kind == "split":
            n = op["n"]
            s0, s1 = span_of(o)
            if not (s0 < n <= s1):
                raise OpError("split point outside span")
            r = box_at(o, n)
            rp = box_at(o, n - 1)
            left = [k for k in o["keys"] if k[0] < n]
            right = [k for k in o["keys"] if k[0] >= n]
            if not left or left[-1][0] != n - 1:
                left.append([n - 1, rp[0], rp[1], rp[2], rp[3], "pad", 0.0])
            if not right or right[0][0] != n:
                right.insert(0, [n, r[0], r[1], r[2], r[3], "pad", 0.0])
            o["keys"] = left
            new_obj = copy.deepcopy(o)
            new_obj.update(id=op["new_id"], keys=right)
            if o.get("span") is not None:
                o["span"], new_obj["span"] = [s0, n - 1], [n, s1]
            plan["objects"].insert(i + 1, new_obj)
            inverse.insert(0, {"op": "delete", "id": op["new_id"]})
            changed.append(op["new_id"])
        else:
            raise OpError(f"unknown op {kind}")
        inverse.insert(0, _restore(plan, op["id"], before, i))
        changed.append(op["id"])
    return plan, inverse, list(dict.fromkeys(changed))
