"""Project video frames (the first prototype's 44-frame review set) for by-eye checks.

usage: python project_frames.py extract              # -> $WORK/frames/<key>.png (SAR-corrected, as detected)
       python project_frames.py pyobjc_vs_swift      # Apple Vision faces: pyobjc binding vs Swift CLI, same pixels
       python project_frames.py detect <cfg>...      # run candidates on all frames -> $WORK/frames_dets/<cand>.json
       python project_frames.py sheets               # overlay old union (prev prototype) vs new ensemble -> sheets
"""
import json
import os
import subprocess
import sys

import cv2
import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "detect_track"))
from common import SAMPLES, VisionFaces, grab_frames_at  # noqa: E402
from study_faces import FRAMES  # noqa: E402

from wider import WORK, dilate  # noqa: E402

FR = f"{WORK}/frames"
FD = f"{WORK}/frames_dets"
PREV = "/Users/rbagent/code/videoredact/work/proto-detect/faces/clusters.json"
REVIEWED = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "detect_track",
                                       "review_faces.json")))


def keys():
    return sorted(f[:-4] for f in os.listdir(FR) if f.endswith(".png"))


def extract():
    os.makedirs(FR, exist_ok=True)
    for clip, times in FRAMES.items():
        for t, img in grab_frames_at(f"{SAMPLES}/{clip}", times):
            key = f"{clip.split('.')[0]}@{t:.1f}"
            cv2.imwrite(f"{FR}/{key}.png", img)
            print(key, img.shape)


def swift(paths, tile=640, reqs="face,hum_ub,hum_full,pose"):
    lst = f"{WORK}/frames_list.txt"
    open(lst, "w").write("\n".join(paths))
    out = subprocess.run([f"{WORK}/vision_cli", lst, str(tile), reqs], capture_output=True, text=True, check=True).stdout
    return [json.loads(l) for l in out.splitlines()]


def pyobjc_vs_swift():
    v = VisionFaces()
    ks = keys()
    sw = {r["path"].split("/")[-1][:-4]: r for r in swift([f"{FR}/{k}.png" for k in ks], 640, "face")}
    tot = [0, 0, 0, 0]
    print("frame  pyobjc_full swift_full  pyobjc_tiles swift_tiles")
    for k in ks:
        img = cv2.imread(f"{FR}/{k}.png")
        pf, pt = v.detect(img, "full"), v.detect(img, "tiles")
        s = sw[k]
        row = [len(pf), len(s["faces"]), len(pt), len(s["faces"]) + len(s["faces_tiles"])]
        tot = [a + b for a, b in zip(tot, row)]
        print(k.ljust(42), *row)
    print("TOTAL", tot, "(tiles columns: pyobjc merged full+tiles; swift full+tiles before NMS)")


def detect(cands):
    import detectors as D
    import run_wider
    os.makedirs(FD, exist_ok=True)
    ks = keys()
    for c in cands:
        if c == "vision":
            res = {}
            for r in swift([f"{FR}/{k}.png" for k in ks]):
                res[r["path"].split("/")[-1][:-4]] = {"hw": [r["h"], r["w"]], **{x: r.get(x, []) for x in (
                    "faces", "faces_tiles", "hum_ub", "hum_full", "pose")}}
        else:
            fn = run_wider.make(c, "coreml")
            res = {}
            for k in ks:
                img = cv2.imread(f"{FR}/{k}.png")
                res[k] = {"hw": list(img.shape[:2]), "dets": [run_wider.to_json(d) for d in fn(img)]}
        json.dump(res, open(f"{FD}/{c}.json", "w"))
        print("done", c)


def sheets(spec="yunet_multi:face@0.3|rtmo_tiles:head@0.3|yolox_tiles:head@0.3", tag="new"):
    """Grey = previous prototype's union (all 6 variants, YuNet>=0.3); colour = boxes of `spec` terms
    (dilated as rendered). Only frames that were reviewed by eye. Writes $WORK/sheets/<key>_<tag>.jpg."""
    import score
    prev = json.load(open(PREV))
    os.makedirs(f"{WORK}/sheets", exist_ok=True)
    cols = [(0, 220, 255), (255, 0, 255), (0, 255, 0), (255, 128, 0)]
    for k in [k for k in REVIEWED if not k.startswith("_")]:
        img = cv2.imread(f"{FR}/{k}.png")
        if img is None:
            continue
        h, w = img.shape[:2]
        lw = max(1, round(max(h, w) / 900))
        for c in prev[k]["clusters"]:
            if any(not (v[0] == "Y" and s < 0.3) for v, s in c["variants"].items()):
                x1, y1, x2, y2 = map(int, c["box"])
                cv2.rectangle(img, (x1, y1), (x2, y2), (160, 160, 160), lw + 1)
        for i, t in enumerate(spec.split("|")):
            src = t.split(":")[0]
            data = json.load(open(f"{FD}/{src}.json"))
            boxes = score.term_boxes_from(t, data[k])
            for b in boxes:
                x1, y1, x2, y2 = map(int, dilate(b))
                cv2.rectangle(img, (x1, y1), (x2, y2), cols[i % len(cols)], lw)
        s = min(1.0, 1800 / max(h, w))
        cv2.imwrite(f"{WORK}/sheets/{k}_{tag}.jpg", cv2.resize(img, None, fx=s, fy=s, interpolation=cv2.INTER_AREA),
                    [cv2.IMWRITE_JPEG_QUALITY, 85])
        print(k)


def _main():
    cmd = sys.argv[1]
    if cmd == "extract":
        extract()
    elif cmd == "pyobjc_vs_swift":
        pyobjc_vs_swift()
    elif cmd == "detect":
        detect(sys.argv[2:])
    elif cmd == "sheets":
        sheets(*sys.argv[2:])
    elif cmd == "new_only":
        new_only(sys.argv[2], None, *sys.argv[3:])


def new_only(spec, frames=None, tag="new"):
    """Chips of ensemble boxes that do not overlap any box of the previous prototype's union (IoS < 0.3):
    these are the only places where the new ensemble can have found a previously all-missed face."""
    import score
    from common import ios_matrix
    prev = json.load(open(PREV))
    frames = frames or [k for k, v in REVIEWED.items() if not k.startswith("_") and (v["missed"] or "bodycam" in k)]
    chips, idx = [], []
    for k in frames:
        img = cv2.imread(f"{FR}/{k}.png")
        old = [c["box"] for c in prev[k]["clusters"]
               if any(not (v[0] == "Y" and s < 0.3) for v, s in c["variants"].items())]
        for t in spec.split("|"):
            data = json.load(open(f"{FD}/{t.split(':')[0]}.json"))
            for b in score.term_boxes_from(t, data[k]):
                if old and ios_matrix([b[:4]], old).max() >= 0.3:
                    continue
                x1, y1, x2, y2 = map(int, b[:4])
                s = max(x2 - x1, y2 - y1)
                cx, cy = (x1 + x2) // 2, (y1 + y2) // 2
                c = img[max(0, cy - s):cy + s, max(0, cx - s):cx + s].copy()
                if c.size == 0:
                    continue
                c = cv2.resize(c, (128, 128))
                cv2.putText(c, f"{len(chips)} {t.split(':')[1][:5]}", (2, 12), cv2.FONT_HERSHEY_SIMPLEX, 0.4,
                            (0, 255, 255), 1)
                chips.append(c)
                idx.append((k, t, [round(v) for v in b[:4]]))
    cols = 10
    while len(chips) % cols:
        chips.append(np.zeros((128, 128, 3), np.uint8))
    for p in range(0, len(chips), 80):
        part = chips[p:p + 80]
        sheet = np.vstack([np.hstack(part[i:i + cols]) for i in range(0, len(part), cols)])
        cv2.imwrite(f"{WORK}/sheets/newonly_{tag}_{p // 80}.jpg", sheet, [cv2.IMWRITE_JPEG_QUALITY, 85])
    json.dump(idx, open(f"{WORK}/sheets/newonly_{tag}.json", "w"), indent=0)
    print(len(idx), "new-only boxes")


if __name__ == "__main__":
    _main()
