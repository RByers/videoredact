"""Run one candidate over the fixed WIDER FACE val subset and cache raw detections.

usage: python run_wider.py <candidate> [--n 500] [--provider coreml|cpu]
candidates: yunet_{full,tiles,up2,multi}  scrfd10_{full,tiles,up2,multi}  scrfd34_{full,tiles}
            yolox_{full,tiles}  (YOLOX-m person + RTMPose-m keypoints on boxes >= 0.3)
            rtmo_{full,tiles}
            vision  (Apple Vision via the Swift CLI: faces full + 640 tiles, humans, body pose)
Output: $WORK/dets/<candidate>.json  {rel: {"hw": [h, w], "ms": float, "dets": [[x1,y1,x2,y2,score(,kps)]...]}}
"""
import json
import os
import subprocess
import sys
import time

import numpy as np

from wider import WORK, DATA, imread, load_gt, subset

ROOT_DIR = os.path.dirname(os.path.abspath(__file__))


def make(cand, provider):
    import detectors as D
    fam, mode = cand.rsplit("_", 1)
    if fam == "yunet":
        d = D.YuNetRaw()
        return lambda img: d.detect(img, mode)
    if fam in ("scrfd10", "scrfd34"):
        p = f"{D.RMODELS}/scrfd/" + ("det_10g.onnx" if fam == "scrfd10" else "scrfd_34g_gnkps.onnx")
        d = D.SCRFD(p, provider)
        return lambda img: d.detect(img, mode)
    if fam == "rtmo":
        d = D.RTMO(provider)
        return lambda img: d.detect(img, mode)
    if fam == "yolox":
        d, pose = D.YOLOXPerson("cpu"), D.RTMPose("cpu")  # CoreML EP fails on end2end NMS / dynamic batch

        def f(img):
            ps = d.detect(img, mode)
            strong = [p for p in ps if p[4] >= 0.3]
            kps = pose(img, strong) if strong else []
            return [(*p[:5], k) for p, k in zip(strong, kps)] + [p for p in ps if p[4] < 0.3]
        return f
    raise SystemExit(f"unknown candidate {cand}")


def to_json(d):
    out = [round(float(v), 2) for v in d[:4]] + [round(float(d[4]), 4)]
    if len(d) > 5 and d[5] is not None:
        out.append(np.round(np.asarray(d[5], np.float32), 2).tolist())
    return out


def run_vision(keys, out_path):
    """Swift CLI: one JSON line per image; faces full + tiles stored as separate 'candidates' later."""
    exe = f"{WORK}/vision_cli"
    if not os.path.exists(exe):
        subprocess.check_call(["swiftc", "-O", f"{ROOT_DIR}/vision_cli.swift", "-o", exe])
    lst = f"{WORK}/vision_list.txt"
    with open(lst, "w") as f:
        f.write("\n".join(f"{DATA}/WIDER_val/images/{k}" for k in keys))
    res = {}
    p = subprocess.Popen([exe, lst, "640"], stdout=subprocess.PIPE, text=True)
    for line in p.stdout:
        r = json.loads(line)
        rel = r["path"].split("/images/", 1)[1]
        res[rel] = {"hw": [r["h"], r["w"]], "ms": r["ms"], "faces": r.get("faces", []),
                    "faces_tiles": r.get("faces_tiles", []), "hum_ub": r.get("hum_ub", []),
                    "hum_full": r.get("hum_full", []), "pose": r.get("pose", [])}
    p.wait()
    json.dump(res, open(out_path, "w"))
    print("vision done", len(res))


def main():
    cand = sys.argv[1]
    n = int(sys.argv[sys.argv.index("--n") + 1]) if "--n" in sys.argv else 500
    provider = sys.argv[sys.argv.index("--provider") + 1] if "--provider" in sys.argv else "coreml"
    keys = subset(load_gt(), n)
    os.makedirs(f"{WORK}/dets", exist_ok=True)
    out_path = f"{WORK}/dets/{cand}.json"
    if cand == "vision":
        return run_vision(keys, out_path)
    fn = make(cand, provider)
    fn(imread(keys[0]))  # warm-up (CoreML compile)
    res, tot = {}, 0.0
    for i, k in enumerate(keys):
        img = imread(k)
        t0 = time.perf_counter()
        dets = fn(img)
        dt = (time.perf_counter() - t0) * 1000
        tot += dt
        res[k] = {"hw": list(img.shape[:2]), "ms": round(dt, 1), "dets": [to_json(d) for d in dets]}
        if i % 100 == 0:
            print(cand, i, f"{dt:.0f} ms", len(dets), flush=True)
    json.dump(res, open(out_path, "w"))
    print(cand, "done", len(res), f"mean {tot / len(keys):.0f} ms/img")


if __name__ == "__main__":
    main()
