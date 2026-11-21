"""Contact sheet of faces a config misses, to classify residual miss types by eye.

usage: python misses.py <config name or spec> [min_px=16] [n=48] [seed=0]
-> $WORK/misses_<name>_<min_px>.jpg : each chip = GT face (red) with 1x context; predicted mask tinted green.
"""
import random
import sys

import cv2
import numpy as np

import score
from wider import WORK, dilate, heights, imread, load_gt, union_mask


def main():
    name = sys.argv[1]
    min_px = float(sys.argv[2]) if len(sys.argv) > 2 else 16
    n = int(sys.argv[3]) if len(sys.argv) > 3 else 48
    seed = int(sys.argv[4]) if len(sys.argv) > 4 else 0
    spec = score.CONFIGS.get(name, name)
    gt = load_gt()
    r = score.evaluate(spec, gt)
    missed = [(rel, k) for (rel, k), h in r["per_face"].items() if not h and heights(gt[rel])[k] >= min_px]
    print(len(missed), "missed faces >=", min_px, "px")
    random.Random(seed).shuffle(missed)
    chips = []
    for rel, k in sorted(missed[:n]):
        img = imread(rel)
        h, w = img.shape[:2]
        boxes = []
        for t in spec.split("|"):
            boxes += [dilate(b) for b in score.term_boxes(t, rel)]
        m = union_mask(h, w, boxes)
        vis = img.copy()
        vis[m] = (0.6 * vis[m] + 0.4 * np.array([0, 255, 0])).astype(np.uint8)
        x1, y1, x2, y2 = gt[rel]["boxes"][k]
        cv2.rectangle(vis, (int(x1), int(y1)), (int(x2), int(y2)), (0, 0, 255), 1)
        bw, bh = x2 - x1, y2 - y1
        s = max(bw, bh)
        cx, cy = (x1 + x2) / 2, (y1 + y2) / 2
        a, b = int(max(0, cx - s)), int(max(0, cy - s))
        c = vis[b:int(min(h, cy + s)), a:int(min(w, cx + s))]
        c = cv2.resize(c, (160, 160), interpolation=cv2.INTER_NEAREST if s < 40 else cv2.INTER_AREA)
        cv2.putText(c, f"{int(bh)}px {len(chips)}", (2, 12), cv2.FONT_HERSHEY_SIMPLEX, 0.4, (255, 255, 255), 1)
        chips.append(c)
        print(len(chips) - 1, rel, k, int(bh))
    cols = 8
    while len(chips) % cols:
        chips.append(np.zeros((160, 160, 3), np.uint8))
    sheet = np.vstack([np.hstack(chips[i:i + cols]) for i in range(0, len(chips), cols)])
    out = f"{WORK}/misses_{name.replace('|', '_').replace(':', '-').replace('@', '')}_{int(min_px)}.jpg"
    cv2.imwrite(out, sheet, [cv2.IMWRITE_JPEG_QUALITY, 88])
    print(out)


if __name__ == "__main__":
    main()
