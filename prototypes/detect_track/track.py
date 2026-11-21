"""Q3: minimal ByteTrack-style IoU tracker + leak-prevention post-processing + metrics.

Own code (MIT-compatible), numpy + scipy only.
usage: python track.py <cache.json> [--sweep]
Writes $WORK/tracks/<name>.tracks.json in the proposed track format (see docs) and prints metrics.
"""
import json
import sys

from scipy.optimize import linear_sum_assignment

from common import *

P = dict(hi=0.6, lo=0.3, iou_hi=0.3, iou_lo=0.5, match_scale=1.6, max_age_s=1.0,
         max_gap_s=1.5, pad_s=0.5, dilate=0.25, dilate_up=0.15, link_gap_s=1.5)


def scale_box(b, s):
    cx, cy, w, h = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2, (b[2] - b[0]) * s, (b[3] - b[1]) * s
    return [cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2]


class Track:
    _next = 0

    def __init__(self, f, box, score, src):
        self.id = Track._next
        Track._next += 1
        self.obs = {f: (list(box), score, src)}  # frame -> observed det
        self.vel = np.zeros(4)
        self.last_f = f

    def predict(self, f):
        b = np.array(self.obs[self.last_f][0])
        return list(b + self.vel * (f - self.last_f))

    def update(self, f, box, score, src):
        prev = np.array(self.obs[self.last_f][0])
        dv = (np.array(box) - prev) / max(1, f - self.last_f)
        self.vel = 0.6 * self.vel + 0.4 * dv if len(self.obs) > 1 else dv
        self.obs[f] = (list(box), score, src)
        self.last_f = f


def associate(tracks, dets, f, iou_thr, scale):
    if not tracks or not dets:
        return [], list(range(len(tracks))), list(range(len(dets)))
    pb = [scale_box(t.predict(f), scale) for t in tracks]
    db = [scale_box(d[:4], scale) for d in dets]
    m = iou_matrix(pb, db)
    r, c = linear_sum_assignment(-m)
    matches = [(i, j) for i, j in zip(r, c) if m[i, j] >= iou_thr]
    mi = {i for i, _ in matches}
    mj = {j for _, j in matches}
    return matches, [i for i in range(len(tracks)) if i not in mi], [j for j in range(len(dets)) if j not in mj]


def bytetrack(frames, fps, p=P, second_assoc=True):
    """Every detection belongs to some track (no confirmation step: unconfirmed = still redacted)."""
    Track._next = 0
    active, done = [], []
    max_age = int(p["max_age_s"] * fps)
    for fr in frames:
        f = fr["i"]
        dets = fr["dets"]
        hi = [d for d in dets if d[4] >= p["hi"]]
        lo = [d for d in dets if p["lo"] <= d[4] < p["hi"]]
        m, ut, ud = associate(active, hi, f, p["iou_hi"], p["match_scale"])
        for i, j in m:
            active[i].update(f, hi[j][:4], hi[j][4], hi[j][5])
        rest = [active[i] for i in ut]
        new_dets = [hi[j] for j in ud]
        if second_assoc:
            m2, ut2, ud2 = associate(rest, lo, f, p["iou_lo"], p["match_scale"])
            for i, j in m2:
                rest[i].update(f, lo[j][:4], lo[j][4], lo[j][5])
            new_dets += [lo[j] for j in ud2]  # low dets also start tracks (recall first)
        else:
            new_dets += lo
        for d in new_dets:
            active.append(Track(f, d[:4], d[4], d[5]))
        still = []
        for t in active:
            (done if f - t.last_f > max_age else still).append(t)
        active = still
    return done + active


# ------------------------------------------------------------------ post-processing
def track_boxes(t, nframes, fps, p=P, interp=True, pad=True):
    """Dense per-frame boxes for a track: observed, interpolated (gaps <= max_gap) and padded."""
    fs = sorted(t.obs)
    out = {}
    for f in fs:
        out[f] = (t.obs[f][0], "det")
    if interp:
        for a, b in zip(fs, fs[1:]):
            if 1 < b - a <= int(p["max_gap_s"] * fps) + 1:
                ba, bb = np.array(t.obs[a][0]), np.array(t.obs[b][0])
                for g in range(a + 1, b):
                    w = (g - a) / (b - a)
                    out[g] = (list((1 - w) * ba + w * bb), "interp")
    if pad:
        n = int(p["pad_s"] * fps)
        k = min(len(fs), 5)

        def vel(seq):
            if len(seq) < 2:
                return np.zeros(4)
            return (np.array(t.obs[seq[-1]][0]) - np.array(t.obs[seq[0]][0])) / max(1, seq[-1] - seq[0])
        v_end, v_start = vel(fs[-k:]), vel(fs[:k])
        b0, b1 = np.array(t.obs[fs[0]][0]), np.array(t.obs[fs[-1]][0])
        for d in range(1, n + 1):
            if fs[0] - d >= 0 and fs[0] - d not in out:
                out[fs[0] - d] = (list(b0 - v_start * d), "pad")
            if fs[-1] + d < nframes and fs[-1] + d not in out:
                out[fs[-1] + d] = (list(b1 + v_end * d), "pad")
    return out


def dilate(b, p=P):
    w, h = b[2] - b[0], b[3] - b[1]
    return [b[0] - w * p["dilate"] / 2, b[1] - h * (p["dilate"] / 2 + p["dilate_up"]), b[2] + w * p["dilate"] / 2,
            b[3] + h * p["dilate"] / 2]


def link_fragments(tracks, fps, p=P):
    """Merge track B into A when B starts within link_gap after A ends and A's extrapolated box
    overlaps B's first box (scaled). Greedy by gap length."""
    gap_max = int(p["link_gap_s"] * fps)
    starts = {}
    for b in tracks:
        starts.setdefault(min(b.obs), []).append(b)
    cands = []
    for a in tracks:
        ea = max(a.obs)
        for g in range(1, gap_max + 1):
            for b in starts.get(ea + g, []):
                pa = scale_box(list(np.array(a.obs[ea][0]) + a.vel * g), 2.0)
                if iou_matrix([pa], [scale_box(b.obs[ea + g][0], 2.0)])[0, 0] > 0.2:
                    cands.append((g, a.id, b.id))
    by_id = {t.id: t for t in tracks}
    parent = {}  # b.id -> a.id (a absorbs b)
    used_end, used_start = set(), set()
    for g, ai, bi in sorted(cands):
        if ai in used_end or bi in used_start:
            continue
        used_end.add(ai)
        used_start.add(bi)
        parent[bi] = ai

    def root(i):
        while i in parent:
            i = parent[i]
        return i
    for bi in sorted(parent, key=lambda i: min(by_id[i].obs)):
        a = by_id[root(bi)]
        b = by_id[bi]
        a.obs.update(b.obs)
        a.last_f = max(a.obs)
    out = [t for t in tracks if t.id not in parent]
    return out, len(parent)


def merge_duplicates(tracks):
    """Two tracks alive at the same time on the same object (e.g. YuNet + Vision boxes that
    escaped NMS): merge if they overlap (IoS>0.5) on >=60% of their shared frames."""
    byf = {}
    for t in tracks:
        for f, o in t.obs.items():
            byf.setdefault(f, []).append((t.id, o[0]))
    ok, shared = {}, {}
    for f, lst in byf.items():
        if len(lst) < 2:
            continue
        ids = [i for i, _ in lst]
        m = ios_matrix([b for _, b in lst], [b for _, b in lst])
        for x in range(len(lst)):
            for y in range(x + 1, len(lst)):
                k = (min(ids[x], ids[y]), max(ids[x], ids[y]))
                shared[k] = shared.get(k, 0) + 1
                if m[x, y] > 0.5:
                    ok[k] = ok.get(k, 0) + 1
    parent = {}

    def root(i):
        while i in parent:
            i = parent[i]
        return i
    n = 0
    for k, s in shared.items():
        if s >= 2 and ok.get(k, 0) >= 0.6 * s:
            ra, rb = root(k[0]), root(k[1])
            if ra != rb:
                parent[rb] = ra
                n += 1
    by_id = {t.id: t for t in tracks}
    for i in list(parent):
        a, b = by_id[root(i)], by_id[i]
        for f, o in b.obs.items():
            if f not in a.obs:
                a.obs[f] = o
            else:  # keep the enclosing box of both, never drop a detection
                ab, bb = a.obs[f][0], o[0]
                a.obs[f] = ([min(ab[0], bb[0]), min(ab[1], bb[1]), max(ab[2], bb[2]), max(ab[3], bb[3])],
                            max(a.obs[f][1], o[1]), a.obs[f][2] if a.obs[f][1] >= o[1] else o[2])
        a.last_f = max(a.obs)
    return [t for t in tracks if t.id not in parent], n


# ------------------------------------------------------------------ metrics
def flicker(frames, cover, K=3, events=None):
    """Count (t,k) events: a detection at t-k and one at t+k overlap (IoU>0.2 after 1.5x scale),
    so a face very likely exists at t, but no box in cover[t] covers the midpoint box (IoS>0.5).
    cover: frame -> list of boxes. Returns number of distinct (t, face) misses."""
    byf = {fr["i"]: [d[:4] for d in fr["dets"]] for fr in frames}
    nf = len(frames)
    missed = set()
    for t in range(nf):
        for k in range(1, K + 1):
            if t - k < 0 or t + k >= nf:
                continue
            A, B = byf.get(t - k, []), byf.get(t + k, [])
            if not A or not B:
                continue
            m = iou_matrix([scale_box(a, 1.5) for a in A], [scale_box(b, 1.5) for b in B])
            for i, j in zip(*np.where(m > 0.2)):
                mid = (np.array(A[i]) + np.array(B[j])) / 2
                cv = cover.get(t, [])
                if not cv or ios_matrix([mid], cv)[0].max() < 0.5:
                    missed.add((t, tuple(np.round(mid / 8))))
                    if events is not None:
                        events.append((t, k, list(A[i]), list(B[j]), list(mid)))
    return len(missed)


def frames_with_holes(frames, cover):
    """Frames where some raw detection is NOT covered by the plan (should be 0 by construction)."""
    n = 0
    for fr in frames:
        cv = cover.get(fr["i"], [])
        for d in fr["dets"]:
            if not cv or ios_matrix([d[:4]], cv)[0].max() < 0.9:
                n += 1
                break
    return n


def run(cache_path, p=P, verbose=True, write=True):
    data = json.load(open(cache_path))
    minsc = float(os.environ.get("MIN_SCORE", "0"))
    if minsc:
        for fr in data["frames"]:
            fr["dets"] = [d for d in fr["dets"] if d[4] >= minsc]
    frames, fps, nf = data["frames"], data["fps"], len(data["frames"])
    raw_cover = {fr["i"]: [d[:4] for d in fr["dets"]] for fr in frames}
    res = {"clip": data["clip"], "frames": nf, "dets": sum(len(fr["dets"]) for fr in frames)}
    res["flicker_raw"] = flicker(frames, raw_cover)

    tracks = bytetrack(frames, fps, p)
    res["tracks_raw"] = len(tracks)
    res["tracks_raw_len<=2"] = sum(len(t.obs) <= 2 for t in tracks)
    tr_nb = bytetrack(frames, fps, p, second_assoc=False)
    res["tracks_no_2nd_assoc"] = len(tr_nb)

    def cover_of(trs, **kw):
        cv = {}
        for t in trs:
            for f, (b, _) in track_boxes(t, nf, fps, p, **kw).items():
                cv.setdefault(f, []).append(b)
        return cv
    res["flicker_tracked_nointerp"] = flicker(frames, cover_of(tracks, interp=False, pad=False))
    res["flicker_interp"] = flicker(frames, cover_of(tracks, pad=False))
    tracks, nd = merge_duplicates(tracks)
    tracks, nl = link_fragments(tracks, fps, p)
    res["dup_merges"], res["frag_links"] = nd, nl
    res["tracks_after_merge"] = len(tracks)
    short = [t for t in tracks if len(t.obs) <= 2 and max(o[1] for o in t.obs.values()) < 0.6]
    res["suspect_fragments(len<=2,max<0.6)"] = len(short)
    res["tracks_max>=0.6"] = sum(max(o[1] for o in t.obs.values()) >= 0.6 for t in tracks)
    res["tracks_max>=0.8_len>=5"] = sum(max(o[1] for o in t.obs.values()) >= 0.8 and len(t.obs) >= 5 for t in tracks)
    final_cov = cover_of(tracks)
    res["flicker_final"] = flicker(frames, final_cov)
    res["flicker_final_dilated"] = flicker(frames, {f: [dilate(b, p) for b in v] for f, v in final_cov.items()})
    res["raw_dets_uncovered_frames"] = frames_with_holes(frames, final_cov)
    # over-redaction: covered area per frame relative to raw det area (rough cost of padding/dilation)
    ra = sum((b[2] - b[0]) * (b[3] - b[1]) for f in raw_cover.values() for b in f)
    fa = sum((b[2] - b[0]) * (b[3] - b[1]) for f in final_cov.values() for b in map(lambda x: dilate(x, p), f))
    res["area_ratio_final/raw"] = round(fa / max(ra, 1), 2)
    res["interp_frames"] = sum(1 for t in tracks for _, k in track_boxes(t, nf, fps, p).values() if k == "interp")
    res["pad_frames"] = sum(1 for t in tracks for _, k in track_boxes(t, nf, fps, p).values() if k == "pad")
    if verbose:
        print(json.dumps(res))
    if write:
        os.makedirs(f"{WORK}/tracks", exist_ok=True)
        name = os.path.basename(cache_path).replace(".json", "")
        json.dump(export(data, tracks, p), open(f"{WORK}/tracks/{name}.tracks.json", "w"))
    return res, tracks, data


def export(data, tracks, p=P):
    """Proposed track format (Q5)."""
    fps, nf = data["fps"], len(data["frames"])
    pts = {fr["i"]: fr["pts"] for fr in data["frames"]}
    objs = []
    for t in tracks:
        boxes = {}
        for f, (b, kind) in sorted(track_boxes(t, nf, fps, p).items()):
            o = t.obs.get(f)
            boxes[str(f)] = {"pts": pts.get(f), "box": [round(v, 1) for v in b], "kind": kind,
                             "score": round(o[1], 3) if o else None, "src": o[2] if o else None}
        objs.append({"id": f"face-{t.id}", "class": "face", "person": None, "first": min(boxes, key=int),
                     "last": max(boxes, key=int), "n_detected": len(t.obs),
                     "max_score": round(max(o[1] for o in t.obs.values()), 3), "redact": True,
                     "frames": boxes})
    return {"version": 0, "video": {"file": data["clip"], "fps": fps, "w": data["w"], "h": data["h"],
                                     "n_frames": nf, "time_base": None},
            "params": p, "objects": objs}


if __name__ == "__main__":
    run(sys.argv[1])
