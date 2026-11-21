"""Throughput of each candidate on real 1080p frames (run alone; nothing else on the machine).

usage: python bench.py [clip] [n_frames]      default: mixkit_4437.mp4 (1080p street crowd), 15 frames
Prints mean ms/frame per candidate x provider. Vision numbers come from the Swift CLI's own timers.
"""
import os
import subprocess
import sys
import time

import cv2
import numpy as np

import detectors as D
from wider import WORK

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "detect_track"))
from common import SAMPLES, iter_frames  # noqa: E402


def frames(clip, n):
    out = []
    for i, t, img in iter_frames(f"{SAMPLES}/{clip}", max_frames=n * 10):
        if i % 10 == 0:
            if img.shape[0] != 1080 and img.shape[1] != 1080:
                img = cv2.resize(img, (1920, 1080), interpolation=cv2.INTER_AREA)
            out.append(img)
    return out[:n]


def timeit(fn, imgs):
    fn(imgs[0])  # warm-up / CoreML compile
    ts, nd = [], 0
    for im in imgs:
        t0 = time.perf_counter()
        r = fn(im)
        ts.append(time.perf_counter() - t0)
        nd += len(r)
    return 1000 * float(np.mean(ts)), nd / len(imgs)


def main():
    clip = sys.argv[1] if len(sys.argv) > 1 else "mixkit_4437.mp4"
    n = int(sys.argv[2]) if len(sys.argv) > 2 else 15
    imgs = frames(clip, n)
    print(clip, imgs[0].shape, len(imgs), "frames")
    rows = []
    y = D.YuNetRaw()
    for m in ("full", "tiles", "up2", "multi"):
        rows.append((f"yunet_{m}", "cpu(OpenCV)", *timeit(lambda im: y.detect(im, m), imgs)))
    for prov in ("coreml", "cpu"):
        for nm, path in (("scrfd10", "det_10g.onnx"), ("scrfd34", "scrfd_34g_gnkps.onnx")):
            s = D.SCRFD(f"{D.RMODELS}/scrfd/{path}", prov)
            for m in ("full", "tiles"):
                rows.append((f"{nm}_{m}", prov, *timeit(lambda im: s.detect(im, m), imgs)))
        r = D.RTMO(prov)
        for m in ("full", "tiles"):
            rows.append((f"rtmo_{m}", prov, *timeit(lambda im: r.detect(im, m), imgs)))
        pose = D.RTMPose(prov)
        yx = D.YOLOXPerson("cpu")
        bs = 1 if prov == "coreml" else 8  # CoreML EP rejects the dynamic batch
        for m in ("full", "tiles"):
            rows.append((f"yolox_{m} (det only)", "cpu", *timeit(lambda im: yx.detect(im, m), imgs)))

            def f(im):
                ps = [p for p in yx.detect(im, m) if p[4] >= 0.3]
                return pose(im, ps, batch=bs) if ps else []
            rows.append((f"yolox_{m}+rtmpose", f"det cpu, pose {prov}", *timeit(f, imgs)))
    # Apple Vision via Swift CLI (its own per-request timers)
    os.makedirs(f"{WORK}/bench", exist_ok=True)
    paths = []
    for i, im in enumerate(imgs):
        p = f"{WORK}/bench/{i}.png"
        cv2.imwrite(p, im)
        paths.append(p)
    open(f"{WORK}/bench/list.txt", "w").write("\n".join([paths[0]] + paths))
    import json
    out = subprocess.run([f"{WORK}/vision_cli", f"{WORK}/bench/list.txt", "640"], capture_output=True, text=True).stdout
    recs = [json.loads(l) for l in out.splitlines()][1:]
    for k in ("face", "face_tiles", "hum_ub", "hum_full", "pose"):
        rows.append((f"vision_{k}", "OS-chosen", float(np.mean([r["ms"][k] for r in recs])), float("nan")))
    print("| candidate | provider | ms/frame | dets/frame |\n|---|---|---|---|")
    for r in rows:
        print(f"| {r[0]} | {r[1]} | {r[2]:.0f} | {r[3]:.1f} |")


if __name__ == "__main__":
    main()
