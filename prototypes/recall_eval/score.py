"""Score cached detections (run_wider.py) on WIDER FACE val with the redaction criterion.

usage: python score.py [table|sweep|dilate|cover] [config names...]
A config is a union of terms "<cache>:<kind>@<thr>":
  kind face  = raw boxes of a face detector          kind head = pose keypoints -> head box (fallback: top of person)
  kind headk = head box only when keypoints exist    kind ptop = top 30% (min width) of the person box
  kind vface / vfacet = Apple Vision faces full / tiles     kind vub = Vision upper-body box, top half
  kind vhead = Vision body-pose -> head box
Cells: recall % (faces hit / valid faces). mask% = image area blacked out; out% = blacked-out area outside
any (dilated) GT face, an upper bound on false-positive area because WIDER crowds are not fully annotated.
"""
import functools
import json
import sys

import numpy as np

from detectors import head_box
from wider import BUCKET_NAMES, WORK, bucket_of, dilate, heights, load_gt, score_image

D_DEFAULT, UP_DEFAULT, COVER = 0.25, 0.15, 0.7

CONFIGS = {
    # single detectors
    "Yf": "yunet_full:face@0.3", "Yt": "yunet_tiles:face@0.3", "Yu": "yunet_up2:face@0.3",
    "Ym": "yunet_multi:face@0.3",
    "Yt.5": "yunet_tiles:face@0.5", "Ym.5": "yunet_multi:face@0.5",
    "S10f": "scrfd10_full:face@0.3", "S10t": "scrfd10_tiles:face@0.3", "S10m": "scrfd10_multi:face@0.3",
    "S34f": "scrfd34_full:face@0.3", "S34t": "scrfd34_tiles:face@0.3",
    "Vf": "vision:vface@0", "Vt": "vision:vfacet@0", "Vf+Vt": "vision:vface@0|vision:vfacet@0",
    "Vub": "vision:vub@0", "Vpose": "vision:vhead@0",
    "RTMOf-head": "rtmo_full:head@0.3", "RTMOt-head": "rtmo_tiles:head@0.3",
    "RTMOt-headk": "rtmo_tiles:headk@0.3", "RTMOt-ptop": "rtmo_tiles:ptop@0.3",
    "YXf-head": "yolox_full:head@0.3", "YXt-head": "yolox_tiles:head@0.3", "YXt-ptop": "yolox_tiles:ptop@0.3",
    # ensembles
    "Yt+RTMOt": "yunet_tiles:face@0.3|rtmo_tiles:head@0.3",
    "Ym+RTMOt": "yunet_multi:face@0.3|rtmo_tiles:head@0.3",
    "Ym+YXt": "yunet_multi:face@0.3|yolox_tiles:head@0.3",
    "Ym+RTMOt+YXt": "yunet_multi:face@0.3|rtmo_tiles:head@0.3|yolox_tiles:head@0.3",
    "Ym+Vf+Vt": "yunet_multi:face@0.3|vision:vface@0|vision:vfacet@0",
    "Ym+RTMOt+V": "yunet_multi:face@0.3|rtmo_tiles:head@0.3|vision:vface@0|vision:vfacet@0",
    "S10m+RTMOt": "scrfd10_multi:face@0.3|rtmo_tiles:head@0.3",
    "Ym+S10m": "yunet_multi:face@0.3|scrfd10_multi:face@0.3",
}


@functools.lru_cache(None)
def cache(name):
    try:
        return json.load(open(f"{WORK}/dets/{name}.json"))
    except FileNotFoundError:
        return None


def vision_head(p):
    """Vision joints order: nose, lEye, rEye, lEar, rEar, neck, lShoulder, rShoulder -> COCO-like 17x3."""
    kp = np.zeros((17, 3), np.float32)
    p = np.asarray(p, np.float32)
    kp[0:5], kp[5], kp[6] = p[0:5], p[6], p[7]
    pts = p[p[:, 2] > 0]
    if len(pts) == 0:
        return None
    x1, y1, x2, y2 = pts[:, 0].min(), pts[:, 1].min(), pts[:, 0].max(), pts[:, 1].max()
    return head_box((x1, y1, x2, y2, 1.0, kp), kthr=0.1, top_frac=0)


def term_boxes(term, rel):
    c = cache(term.split(":")[0])
    if c is None or rel not in c:
        return None
    return term_boxes_from(term, c[rel])


def term_boxes_from(term, r):
    """r = one image record of a cache file."""
    kind, thr = term.split(":")[1].split("@")
    thr = float(thr)
    if kind == "face":
        return [d[:5] for d in r["dets"] if d[4] >= thr]
    if kind in ("head", "headk"):
        out = []
        for d in r["dets"]:
            if d[4] < thr:
                continue
            kp = np.asarray(d[5], np.float32) if len(d) > 5 else None
            hb = head_box((*d[:5], kp), top_frac=0 if kind == "headk" else 0.3)
            if hb is not None:
                out.append(hb)
        return out
    if kind == "ptop":
        return [head_box((*d[:5], None)) for d in r["dets"] if d[4] >= thr]
    if kind == "vface":
        return r["faces"]
    if kind == "vfacet":
        return r["faces_tiles"]
    if kind == "vub":
        return [(b[0], b[1], b[2], b[1] + 0.5 * (b[3] - b[1]), b[4]) for b in r["hum_ub"]]
    if kind == "vhead":
        return [h for h in (vision_head(p) for p in r["pose"]) if h is not None]
    raise ValueError(kind)


def evaluate(spec, gt, d=D_DEFAULT, up=UP_DEFAULT, cover=COVER, keys=None):
    terms = spec.split("|")
    first = cache(terms[0].split(":")[0])
    if first is None:
        return None
    keys = keys or sorted(first)
    nb = len(BUCKET_NAMES)
    hits, tots = np.zeros(nb), np.zeros(nb)
    lvl = {k: [0, 0] for k in ("easy", "medium", "hard")}
    masked, outside, per_face = [], [], {}
    for rel in keys:
        g = gt[rel]
        hw = first[rel]["hw"]
        boxes = []
        for t in terms:
            b = term_boxes(t, rel)
            if b is None:
                return None
            boxes += [dilate(x, d, up) for x in b]
        hit, mf, of = score_image(g, hw, boxes, cover)
        masked.append(mf)
        outside.append(of)
        hs = heights(g)
        for k in range(len(hit)):
            if g["invalid"][k]:
                continue
            bi = bucket_of(hs[k])
            tots[bi] += 1
            hits[bi] += hit[k]
            per_face[(rel, k)] = bool(hit[k])
            for L, s in g["sets"].items():
                if k in s:
                    lvl[L][0] += hit[k]
                    lvl[L][1] += 1
    return {"bucket": 100 * hits / np.maximum(tots, 1), "n": tots, "all": 100 * hits.sum() / tots.sum(),
            "all10": 100 * hits[1:].sum() / tots[1:].sum(),
            "lvl": {k: 100 * v[0] / max(v[1], 1) for k, v in lvl.items()}, "lvl_n": {k: v[1] for k, v in lvl.items()},
            "mask": 100 * float(np.mean(masked)), "out": 100 * float(np.mean(outside)), "per_face": per_face,
            "n_img": len(keys)}


def table(names, gt, **kw):
    print("| config | " + " | ".join(BUCKET_NAMES) + " | all | >=10px | easy | med | hard | mask% | out% |")
    print("|---" * (len(BUCKET_NAMES) + 9) + "|")
    nrow = None
    for nm in names:
        r = evaluate(CONFIGS.get(nm, nm), gt, **kw)
        if r is None:
            continue
        nrow = r
        cells = [f"{v:.1f}" for v in r["bucket"]] + [f"{r['all']:.1f}", f"{r['all10']:.1f}"] + \
                [f"{r['lvl'][k]:.1f}" for k in ("easy", "medium", "hard")] + [f"{r['mask']:.1f}", f"{r['out']:.1f}"]
        print(f"| {nm} | " + " | ".join(cells) + " |")
    if nrow is not None:
        print("| n faces | " + " | ".join(str(int(v)) for v in nrow["n"]) + f" | {int(nrow['n'].sum())} | "
              f"{int(nrow['n'][1:].sum())} | " + " | ".join(str(nrow['lvl_n'][k]) for k in ("easy", "medium", "hard"))
              + f" | {nrow['n_img']} img | |")


def main():
    gt = load_gt()
    mode = sys.argv[1] if len(sys.argv) > 1 else "table"
    names = sys.argv[2:] or list(CONFIGS)
    if mode == "table":
        table(names, gt)
    elif mode == "sweep":  # threshold sweep for single face caches: names are cache names
        for c in names:
            print(f"## {c}")
            table([f"{c}:face@{t}" for t in (0.2, 0.3, 0.4, 0.5, 0.6, 0.7)], gt)
    elif mode == "curve":  # names are specs with {t} placeholders for the face threshold
        print("| spec | thr | >=10px | 10-16 | 16-32 | 32-64 | 64+ | out% |\n|---|---|---|---|---|---|---|---|")
        for spec in names:
            for t in (0.2, 0.3, 0.4, 0.5, 0.6):
                r = evaluate(spec.replace("{t}", str(t)), gt)
                if r:
                    b = r["bucket"]
                    print(f"| {spec} | {t} | {r['all10']:.1f} | {b[1]:.1f} | {b[2]:.1f} | {b[3]:.1f} | {b[4]:.1f} | {r['out']:.1f} |")
    elif mode == "dilate":
        for d, up in ((0.0, 0.0), (0.25, 0.15), (0.5, 0.2), (1.0, 0.2)):
            print(f"## dilation d={d} up={up}")
            table(names, gt, d=d, up=up)
    elif mode == "cover":
        for cv in (0.5, 0.7, 0.9):
            print(f"## cover >= {cv}")
            table(names, gt, cover=cv)


if __name__ == "__main__":
    main()
