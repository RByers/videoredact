"""Q1 scoring: combine clusters.json with by-eye review notes (review_faces.json) into a table.

review_faces.json (hand-written after looking at the sheets):
  {"<frame key>": {"gt": <faces visible to a careful human, incl. partial/profile, excl. back of head>,
                   "fp": [cluster ids that are not faces],  "missed": <real faces with no box>,
                   "tp_extra": [cluster ids that are faces, used only when fp is unknown]}}
A cluster that is not in fp counts as a true face. Recall(variant) = TP clusters the variant hit / gt.
usage: python score_faces.py [--counts]   (--counts: per-frame cluster counts per variant, no review needed)
"""
import json
import sys

from common import WORK

C = json.load(open(f"{WORK}/faces/clusters.json"))
VARIANTS = ["Yf", "Yt", "Yu", "Vf", "Vt", "Vu", "Yt|Vf", "Yt|Vt", "Yu|Vu", "ALL"]
YTHR = float(sys.argv[sys.argv.index("--ythr") + 1]) if "--ythr" in sys.argv else 0.3


def hit(cl, var):
    vs = {k: s for k, s in cl["variants"].items() if not (k[0] == "Y" and s < YTHR)}
    if var == "ALL":
        return bool(vs)
    return any(v in vs for v in var.split("|"))


if "--counts" in sys.argv:
    for k, f in C.items():
        print(k, len(f["clusters"]), {v: sum(hit(c, v) for c in f["clusters"]) for v in VARIANTS[:6]})
    sys.exit()

R = json.load(open(sys.argv[1] if len(sys.argv) > 1 and not sys.argv[1].startswith("--") else f"{WORK}/faces/review_faces.json"))
groups = {}
for key, rv in [(k, v) for k, v in R.items() if not k.startswith("_")]:
    f = C[key]
    g = f["clip"].split("_")[0] if not f["clip"].startswith("mixkit") else f["clip"].split(".")[0]
    for grp in (g, "TOTAL"):
        G = groups.setdefault(grp, {"gt": 0, "missed_all": 0, "frames": 0, **{v: [0, 0] for v in VARIANTS}})
        G["gt"] += rv["gt"]
        G["missed_all"] += rv["missed"]
        G["frames"] += 1
        fp = set(rv.get("fp", []))
        for v in VARIANTS:
            for c in f["clusters"]:
                if hit(c, v):
                    G[v][1 if c["id"] in fp else 0] += 1
print(f"YuNet threshold {YTHR}")
print("group".ljust(14), "frames gt  " + "  ".join(v.rjust(11) for v in VARIANTS), " missed-by-all")
for grp, G in groups.items():
    cells = []
    for v in VARIANTS:
        tp, fp = G[v]
        cells.append(f"{100 * tp / max(G['gt'], 1):4.0f}%/{fp / G['frames']:4.1f}".rjust(11))
    print(grp.ljust(14), str(G["frames"]).rjust(6), str(G["gt"]).rjust(3), "  ".join(cells), G["missed_all"])
print("cells: recall% / false positives per frame")

# recall by face size (true-face clusters only; missed-by-all faces have no box so are excluded here)
B = [(0, 16), (16, 32), (32, 64), (64, 1e9)]
size = {b: {v: [0, 0] for v in VARIANTS} for b in B}
for key, rv in [(k, v) for k, v in R.items() if not k.startswith("_")]:
    fp = set(rv.get("fp", []))
    for c in C[key]["clusters"]:
        if c["id"] in fp:
            continue
        hgt = c["box"][3] - c["box"][1]
        b = next(b for b in B if b[0] <= hgt < b[1])
        for v in VARIANTS:
            size[b][v][1] += 1
            size[b][v][0] += hit(c, v)
print("face height px  n   " + "  ".join(v.rjust(6) for v in VARIANTS))
for b in B:
    n = size[b][VARIANTS[0]][1]
    print(f"{b[0]:>4}-{b[1]:<8g}", str(n).rjust(4), "  ".join(f"{100 * size[b][v][0] / max(n, 1):5.0f}%" for v in VARIANTS))
