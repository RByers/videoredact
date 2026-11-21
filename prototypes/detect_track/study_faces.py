"""Q1: face-detector recall study without ground truth.

For ~44 frames sampled across the diverse clips, runs every variant, clusters all boxes
across variants (IoU>0.3 or IoS>0.6), numbers the clusters and renders an annotated JPEG per
frame (plus zoomed crops for big frames). A human (or Claude) then looks at each sheet and
records: number of real faces visible, which cluster ids are false positives, and how many
real faces have no box at all.  `score_faces.py` turns those notes into a recall table.

Variant codes:  Yf = YuNet full frame (long side 1280)   Yt = Yf + native 640 tiles
                Yu = Yf + 2x-upscaled 320 tiles           Vf = Apple Vision full frame
                Vt = Vf + 640 tiles                        Vu = Vf + 320 tiles
Person fallback: H = Vision VNDetectHumanRectanglesRequest (drawn thin magenta, not clustered)
Outputs: $WORK/faces/<frame>.jpg (+ _z<k>.jpg crops) and $WORK/faces/clusters.json
"""
import json
import sys

from common import *

FRAMES = {
    "crowd_tessa_demo_720p.webm": [1, 3, 5, 7],
    "crowd_protest_aberfeldy_4k.webm": [1, 4, 7, 10],
    "portrait_nyc_protest_1080x1920.webm": [1, 4, 7, 10, 13],
    "portrait_krakow_protest_608x1080.webm": [2, 6, 10, 14],
    "mixkit_4401.mp4": [2, 7, 12, 17],
    "mixkit_4437.mp4": [3, 12, 21, 30],
    "mixkit_4332.mp4": [2, 7, 12, 17],
    "bodycam_lapd_1080p.webm": [30, 80, 130, 180, 230, 280],
    "interview_mabille_720p.webm": [30, 150],
    "mixkit_4834.mp4": [5],
    "mixkit_42323.mp4": [8],
    "dashcam_millville_1080p.webm": [10, 20, 28],
    "dashcam_urban_1080p.ogv": [30, 90],
}
YUNET_THR = 0.3  # low on purpose; per-variant scores are stored so higher thresholds can be applied later
OUT = f"{WORK}/faces"
os.makedirs(OUT, exist_ok=True)


def cluster(all_dets):
    """all_dets: list of (box..., score, variant). Greedy: largest-score seeds."""
    items = sorted(all_dets, key=lambda d: -d[4])
    boxes = np.array([d[:4] for d in items], np.float32).reshape(-1, 4)
    iou, ios = iou_matrix(boxes, boxes), ios_matrix(boxes, boxes)
    used = np.zeros(len(items), bool)
    out = []
    for i in range(len(items)):
        if used[i]:
            continue
        g = np.where((~used) & ((iou[i] > 0.3) | (ios[i] > 0.6)))[0]
        used[g] = True
        var = {}
        for k in g:
            var[items[k][5]] = max(var.get(items[k][5], 0), items[k][4])
        out.append({"box": [round(float(v), 1) for v in items[i][:4]], "variants": var})
    # stable left-to-right, top-to-bottom numbering
    out.sort(key=lambda c: (round(c["box"][1] / 150), c["box"][0]))
    for n, c in enumerate(out):
        c["id"] = n
    return out


def main():
    only = sys.argv[1:]  # optional clip filter
    y, v, hu = YuNet(score=YUNET_THR), VisionFaces(), VisionHumans()
    res = {}
    if os.path.exists(f"{OUT}/clusters.json"):
        res = json.load(open(f"{OUT}/clusters.json"))
    for clip, times in FRAMES.items():
        if only and not any(o in clip for o in only):
            continue
        for t, img in grab_frames_at(f"{SAMPLES}/{clip}", times):
            key = f"{clip.split('.')[0]}@{t:.1f}"
            h, w = img.shape[:2]
            timings, dets = {}, []
            for code, fn in [("Yf", lambda: y.detect(img, "full")), ("Yt", lambda: y.detect(img, "tiles")),
                             ("Yu", lambda: y.detect(img, "up2")), ("Vf", lambda: v.detect(img, "full")),
                             ("Vt", lambda: v.detect(img, "tiles")), ("Vu", lambda: v.detect(img, "up2"))]:
                t0 = now()
                d = fn()
                timings[code] = round((now() - t0) * 1000, 1)
                dets += [(*b[:5], code) for b in d]
            t0 = now()
            hum = hu.detect(img)
            timings["H"] = round((now() - t0) * 1000, 1)
            cl = cluster(dets)
            res[key] = {"clip": clip, "t": t, "w": w, "h": h, "timings_ms": timings, "clusters": cl,
                        "humans": [[round(float(x), 1) for x in b[:5]] for b in hum]}
            # render
            vis = img.copy()
            lw = max(1, round(max(h, w) / 1200))
            for b in hum:
                cv2.rectangle(vis, (int(b[0]), int(b[1])), (int(b[2]), int(b[3])), (200, 0, 200), lw)
            for c in cl:
                fam = {k[0] for k in c["variants"]}
                col = (0, 255, 0) if fam == {"Y", "V"} else ((0, 220, 255) if fam == {"Y"} else (255, 120, 0))
                x1, y1, x2, y2 = map(int, c["box"])
                cv2.rectangle(vis, (x1, y1), (x2, y2), col, lw + 1)
                cv2.putText(vis, str(c["id"]), (x1, max(12, y1 - 4)), cv2.FONT_HERSHEY_SIMPLEX, 0.5 * lw + 0.2, col, lw + 1)
            s = min(1.0, 1500 / max(h, w))
            cv2.imwrite(f"{OUT}/{key}.jpg", cv2.resize(vis, None, fx=s, fy=s, interpolation=cv2.INTER_AREA),
                        [cv2.IMWRITE_JPEG_QUALITY, 80])
            if max(h, w) > 1500:  # zoomed crops so small faces are visible when reviewing
                k = 0
                cw, ch = (w + 1) // 2, (h + 1) // 2
                for yy in (0, h - ch):
                    for xx in (0, w - cw):
                        crop = vis[yy:yy + ch, xx:xx + cw]
                        s2 = min(1.0, 1400 / max(crop.shape[:2]))
                        cv2.imwrite(f"{OUT}/{key}_z{k}.jpg", cv2.resize(crop, None, fx=s2, fy=s2, interpolation=cv2.INTER_AREA),
                                    [cv2.IMWRITE_JPEG_QUALITY, 80])
                        k += 1
            print(key, w, h, len(cl), "clusters", len(hum), "humans", timings, flush=True)
            json.dump(res, open(f"{OUT}/clusters.json", "w"), indent=1)


if __name__ == "__main__":
    main()
