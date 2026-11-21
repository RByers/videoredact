"""WIDER FACE validation ground truth + "redaction" scoring.

Dataset (CC BY-NC-ND 4.0, research/non-commercial; used only for local evaluation, never redistributed)
is expected under $DATA = /Users/rbagent/code/videoredact/work/proto-recall/data:
  WIDER_val/images/<event>/<file>.jpg
  wider_face_split/wider_face_val_bbx_gt.txt
  gt_mat/wider_{easy,medium,hard}_val.mat     (from the official eval_tools.zip)

Redaction match: a GT face is "covered" when its centre pixel is inside the union mask of the
(dilated) predicted boxes AND >= COVER (default 0.7) of the GT box area is inside that mask.
GT faces flagged invalid in the annotation are ignored (neither hits nor misses).
"""
from __future__ import annotations

import os
import random

import cv2
import numpy as np

ROOT = "/Users/rbagent/code/videoredact"
WORK = os.environ.get("RECALL_WORK", f"{ROOT}/work/proto-recall")
DATA = f"{WORK}/data"
BUCKETS = [(0, 10), (10, 16), (16, 32), (32, 64), (64, 1e9)]
BUCKET_NAMES = ["<10", "10-16", "16-32", "32-64", "64+"]


def load_gt():
    """-> dict rel_path -> {"boxes": float32[N,4] x1y1x2y2, "invalid": bool[N], "sets": {"easy": set(idx)...}}"""
    gt = {}
    with open(f"{DATA}/wider_face_split/wider_face_val_bbx_gt.txt") as f:
        lines = [l.strip() for l in f]
    i = 0
    while i < len(lines):
        path = lines[i]
        n = int(lines[i + 1])
        rows = lines[i + 2:i + 2 + max(n, 1)]
        i += 2 + max(n, 1)
        boxes, inv = [], []
        for r in rows[:n]:
            v = [int(x) for x in r.split()]
            x, y, w, h = v[:4]
            boxes.append([x, y, x + w, y + h])
            inv.append(bool(v[7]) or w <= 0 or h <= 0)
        gt[path] = {"boxes": np.array(boxes, np.float32).reshape(-1, 4), "invalid": np.array(inv, bool), "sets": {}}
    try:
        import scipy.io as sio
        for lvl in ("easy", "medium", "hard"):
            m = sio.loadmat(f"{DATA}/gt_mat/wider_{lvl}_val.mat")
            for e in range(len(m["event_list"])):
                ev = str(m["event_list"][e][0][0])
                for j in range(len(m["file_list"][e][0])):
                    fn = str(m["file_list"][e][0][j][0][0])
                    keep = m["gt_list"][e][0][j][0].reshape(-1)
                    key = f"{ev}/{fn}.jpg"
                    if key in gt:
                        gt[key]["sets"][lvl] = {int(k) - 1 for k in keep}
    except Exception as ex:  # easy/medium/hard are optional
        print("no easy/medium/hard split:", ex)
    return gt


def subset(gt, n=500, seed=0):
    keys = sorted(gt)
    random.Random(seed).shuffle(keys)
    return sorted(keys[:n])


def imread(rel):
    return cv2.imread(f"{DATA}/WIDER_val/images/{rel}", cv2.IMREAD_COLOR | cv2.IMREAD_IGNORE_ORIENTATION)


def dilate(box, d=0.25, up=0.15):
    """Grow width/height by d (half each side) plus `up` x height extra at the top (hair/forehead)."""
    x1, y1, x2, y2 = box[:4]
    w, h = x2 - x1, y2 - y1
    return (x1 - w * d / 2, y1 - h * d / 2 - h * up, x2 + w * d / 2, y2 + h * d / 2)


def union_mask(h, w, boxes):
    m = np.zeros((h, w), bool)
    for b in boxes:
        x1, y1 = max(0, int(np.floor(b[0]))), max(0, int(np.floor(b[1])))
        x2, y2 = min(w, int(np.ceil(b[2]))), min(h, int(np.ceil(b[3])))
        if x2 > x1 and y2 > y1:
            m[y1:y2, x1:x2] = True
    return m


def score_image(g, hw, boxes, cover=0.7):
    """boxes: already thresholded + dilated predictions. Returns (hit bool[N], masked_frac, masked_outside_gt_frac)."""
    h, w = hw
    m = union_mask(h, w, boxes)
    gb = g["boxes"]
    hit = np.zeros(len(gb), bool)
    for k, b in enumerate(gb):
        x1, y1 = max(0, int(b[0])), max(0, int(b[1]))
        x2, y2 = min(w, int(np.ceil(b[2]))), min(h, int(np.ceil(b[3])))
        if x2 <= x1 or y2 <= y1:
            continue
        cx, cy = min(w - 1, int((b[0] + b[2]) / 2)), min(h - 1, int((b[1] + b[3]) / 2))
        hit[k] = m[cy, cx] and m[y1:y2, x1:x2].mean() >= cover
    # area outside any GT face (GT grown with the same default dilation so normal padding is not penalised)
    gm = union_mask(h, w, [dilate(b) for b in gb])
    return hit, float(m.mean()), float((m & ~gm).mean())


def heights(g):
    return g["boxes"][:, 3] - g["boxes"][:, 1]


def bucket_of(hgt):
    for i, (a, b) in enumerate(BUCKETS):
        if a <= hgt < b:
            return i
    return len(BUCKETS) - 1
