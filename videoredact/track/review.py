"""Risk ranking of tracks and the operator review queue (review.json, CONTRACTS §5.7).

Every object is redacted by default (R-07); review items point the operator at the places where a face is most
likely to leak or where a redaction is most likely wrong. Priorities:
  P0  (verify residuals only; merged by the server)
  P1  no_cut_info; track_lost of a confident track (face disappears mid-frame); long gaps > 1 s
  P2  long_gap <= 1 s; edge entries/exits of confident tracks; no_face_head (head box without any face box)
  P3  low_score objects (possible false positives to switch off); candidates (sub-threshold "possible faces"
      not covered by any object)
Risk per object in [0, 1] = weighted sum of the same signals (used for ordering within a priority)."""
from __future__ import annotations

from typing import Optional

from ..contracts.models import ReviewItem

PRIO_ORDER = {"P0": 0, "P1": 1, "P2": 2, "P3": 3}
SHORT = 3            # detections; weaker, shorter objects are aggregated into one item per class and second


def object_risk(o: dict, fps: float) -> float:
    r = 0.0
    fl = o.get("flags", [])
    if ("lost_end" in fl and "head_covered_end" not in fl) or ("lost_start" in fl and "head_covered_start" not in fl):
        r += 0.3
    gaps = [f for f in fl if f.startswith("long_gap:")]
    if gaps:
        longest = max(int(g.split(":")[1].split("-")[1]) - int(g.split(":")[1].split("-")[0]) for g in gaps)
        r += 0.15 + min(0.15, 0.15 * longest / max(fps, 1))
    if "edge_start" in fl or "edge_end" in fl:
        r += 0.1
    if "no_face_head" in fl:
        r += 0.2
    if o.get("n_det", 0) < 5:
        r += 0.1
    r += 0.2 * (1.0 - min(1.0, o.get("max_score", 0.0)))
    return round(min(1.0, r), 3)


def _box_at(keys: list, n: int) -> Optional[tuple]:
    best = min(keys, key=lambda k: abs(k[0] - n))
    return (best[1], best[2], best[3], best[4])


def build_review(objects: list[dict], n_frames: int, fps: float, params: dict) -> list[ReviewItem]:
    """objects: TracksDoc objects as dicts (with flags/risk). params: TracksDoc.params (cuts, candidates)."""
    items: list[tuple] = []
    one_s = max(1, int(round(fps)))
    if params.get("cuts") == "unknown":
        items.append(("P1", "no_cut_info", None, 0, max(0, n_frames - 1), None,
                      "motion analysis was skipped: shot cuts are unknown, so tracks may be linked or interpolated "
                      "across cuts; check object starts/ends around scene changes", 1.0))
    fragments: dict[tuple, list] = {}
    for o in objects:
        keys = o["keys"]
        dets = [k for k in keys if k[5] == "det"] or keys
        n0, n1 = dets[0][0], dets[-1][0]
        risk = o.get("risk", 0.0)
        nd = o.get("n_det", 0)
        conf = o.get("max_score", 0.0) >= 0.6 and nd >= 10
        fl = o.get("flags", [])
        cls = o["cls"]
        if nd <= SHORT and o.get("max_score", 0.0) < 0.6:
            # short weak fragments (crowds produce hundreds): one aggregated P3 item per class and second
            fragments.setdefault((cls, n0 // one_s), []).append(o)
            continue
        substantive = nd >= 5 and o.get("max_score", 0.0) >= 0.5
        if "lost_end" in fl and substantive and "head_covered_end" not in fl:
            items.append(("P1" if conf else "P2", "track_lost", o["id"], n1, min(n_frames - 1, n1 + one_s),
                          _box_at(keys, n1), f"{cls} track ends mid-frame at {n1}: check the next second", risk))
        if "lost_start" in fl and substantive and "head_covered_start" not in fl:
            items.append(("P1" if conf else "P2", "track_lost", o["id"], max(0, n0 - one_s), n0,
                          _box_at(keys, n0), f"{cls} track starts mid-frame at {n0}: check the second before",
                          risk))
        for f in fl:
            if f.startswith("long_gap:"):
                a, b = (int(x) for x in f.split(":")[1].split("-"))
                items.append(("P1" if b - a > fps else "P2", "long_gap", o["id"], a, b, _box_at(keys, a),
                              f"no detection for {b - a - 1} frames: interpolated box, check it follows the {cls}",
                              risk))
        if conf and ("edge_start" in fl or "edge_end" in fl):
            n = n0 if "edge_start" in fl else n1
            items.append(("P2", "edge", o["id"], max(0, n - 5), min(n_frames - 1, n + 5), _box_at(keys, n),
                          f"{cls} enters/leaves at the frame edge: check the partial face is covered", risk))
        if "no_face_head" in fl and nd >= 5:
            items.append(("P2", "no_face_head", o["id"], n0, n1, _box_at(keys, n0),
                          "head (pose) box without a face detection: back of head, profile or a missed face", risk))
        if "low_score" in fl:
            items.append(("P3", "low_score", o["id"], n0, n1, _box_at(keys, n0),
                          f"weak {cls} detection (max {o.get('max_score', 0):.2f}): redacted; switch off if not a "
                          f"{cls}", risk))
    for (cls, sec), os_ in sorted(fragments.items(), key=lambda kv: (kv[0][1], kv[0][0])):
        n0 = min(o["keys"][0][0] for o in os_)
        n1 = max(o["keys"][-1][0] for o in os_)
        best = max(os_, key=lambda o: o.get("max_score", 0.0))
        items.append(("P3", "low_score", best["id"] if len(os_) == 1 else None, n0, n1,
                      _box_at(best["keys"], best["keys"][0][0]),
                      f"{len(os_)} short weak {cls} fragment(s) (<= {SHORT} detections, max score "
                      f"{best.get('max_score', 0):.2f}): redacted; ids "
                      + ", ".join(o["id"] for o in os_[:12]) + (" ..." if len(os_) > 12 else ""), 0.05))
    weak_cands: dict[int, list] = {}
    for c in params.get("candidates", []):
        if c.get("dets", 3) < 3 and c["score"] < 0.3:
            # one/two-frame faint blips: one aggregated P3 item per second instead of one each
            weak_cands.setdefault(c["n0"] // one_s, []).append(c)
            continue
        items.append(("P3", "candidate", None, c["n0"], c["n1"], tuple(c["box"]),
                      f"possible face (score {c['score']:.2f}, below threshold or too brief) not redacted", c["score"] * 0.5))
    for sec, cs in sorted(weak_cands.items()):
        best = max(cs, key=lambda c: c["score"])
        items.append(("P3", "candidate", None, min(c["n0"] for c in cs), max(c["n1"] for c in cs), tuple(best["box"]),
                      f"{len(cs)} faint possible face(s) (max score {best['score']:.2f}, 1-2 frames each) not "
                      f"redacted", best["score"] * 0.5))
    items.sort(key=lambda it: (PRIO_ORDER[it[0]], -it[7], it[3]))
    out = []
    for k, (prio, kind, obj, n0, n1, box, note, _) in enumerate(items, 1):
        out.append(ReviewItem(id=f"r{k}", prio=prio, kind=kind, obj=obj, n0=int(n0), n1=int(max(n0, n1)),
                              box=tuple(round(float(v), 1) for v in box) if box else None, note=note))
    # stable presentation: priority, then time
    out.sort(key=lambda it: (PRIO_ORDER[it.prio], it.n0))
    return out
