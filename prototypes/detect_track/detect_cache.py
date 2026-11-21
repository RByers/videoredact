"""Detection pass: decode a clip, run the face detector config on EVERY frame, cache detections.

usage: python detect_cache.py <clip> [start_s] [dur_s] [config]
config: 'Yt+Vt' (default) | 'Yf+Vf' | 'Yt' | ...  (codes as in study_faces.py)
Output: $WORK/cache/<clip>_<start>_<dur>_<config>.json
  {"clip","fps","w","h","frames":[{"i","pts","dets":[[x1,y1,x2,y2,score,src],...]}], "timing"}
Also prints decode vs detect time per frame.
"""
import json
import sys

from common import *


def run(clip, start=0.0, dur=None, config="Yt+Vt"):
    y, v = YuNet(score=0.3), VisionFaces()
    c, s = open_video(f"{SAMPLES}/{clip}")
    fps = float(s.average_rate)
    c.close()
    maxf = int(dur * fps) if dur else None
    frames, tdec, tdet = [], 0.0, 0.0
    t0 = now()
    it = iter_frames(f"{SAMPLES}/{clip}", maxf, start)
    w = h = None
    while True:
        a = now()
        try:
            i, pts, img = next(it)
        except StopIteration:
            break
        b = now()
        tdec += b - a
        h, w = img.shape[:2]
        dets = []
        for code in config.split("+"):
            mode = {"f": "full", "t": "tiles", "u": "up2"}[code[1]]
            det = y if code[0] == "Y" else v
            dets += det.detect(img, mode)
        dets = merge_dets(dets, 0.4, 0.75)
        tdet += now() - b
        frames.append({"i": i, "pts": round(pts, 4) if pts is not None else None,
                       "dets": [[round(float(x), 1) for x in d[:4]] + [round(float(d[4]), 3), d[5]] for d in dets]})
    n = len(frames)
    timing = {"frames": n, "decode_ms": 1000 * tdec / n, "detect_ms": 1000 * tdet / n, "wall_s": now() - t0}
    os.makedirs(f"{WORK}/cache", exist_ok=True)
    out = f"{WORK}/cache/{clip.split('.')[0]}_{start:g}_{dur}_{config}.json"
    json.dump({"clip": clip, "start": start, "fps": fps, "w": w, "h": h, "config": config, "frames": frames,
               "timing": timing}, open(out, "w"))
    print(out, timing, flush=True)
    return out


if __name__ == "__main__":
    a = sys.argv[1:]
    run(a[0], float(a[1]) if len(a) > 1 else 0.0, float(a[2]) if len(a) > 2 else None, a[3] if len(a) > 3 else "Yt+Vt")
