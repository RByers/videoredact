"""Q2: plate detector (open-image-models yolo-v9-t-640 end2end ONNX) on ~20 frames.

Runs full-frame (letterboxed to 640) and full+640 tiles, CoreML EP and CPU EP, renders
$WORK/plates/<key>.jpg (red = full-frame hit, yellow = tiles-only hit) + <key>_chips.jpg,
prints per-frame counts and latency.  Review by eye; notes go in review_plates.json.
"""
import json

from common import *

FRAMES = {
    "dashcam_markham_1080p.webm": [3, 8, 13, 18, 24],
    "dashcam_urban_1080p.ogv": [10, 30, 50, 70, 90, 110],
    "dashcam_millville_1080p.webm": [5, 15, 25],
    "mixkit_1599.mp4": [2, 8, 14],
    "crowd_protest_aberfeldy_4k.webm": [4],
    "portrait_krakow_protest_608x1080.webm": [14],
    "bodycam_lapd_1080p.webm": [230],
}
OUT = f"{WORK}/plates"
os.makedirs(OUT, exist_ok=True)


def main():
    cm, cpu = Plates("coreml", score=0.2), Plates("cpu", score=0.2)
    res, lat = {}, {"cm_full": [], "cpu_full": [], "cm_tiles": [], "cpu_tiles": []}
    for clip, times in FRAMES.items():
        for t, img in grab_frames_at(f"{SAMPLES}/{clip}", times):
            key = f"{clip.split('.')[0]}@{t:.1f}"
            for name, det, mode in [("cm_full", cm, "full"), ("cpu_full", cpu, "full"), ("cm_tiles", cm, "tiles"),
                                    ("cpu_tiles", cpu, "tiles")]:
                det.detect(img, mode) if not lat[name] else None  # warm-up once
                t0 = now()
                d = det.detect(img, mode)
                lat[name].append(now() - t0)
                if name == "cm_full":
                    full = d
                if name == "cm_tiles":
                    tiles = d
            fb = [d[:4] for d in full]
            vis = img.copy()
            chips = []
            for d in tiles:
                in_full = len(fb) and iou_matrix([d[:4]], fb)[0].max() > 0.3
                col = (0, 0, 255) if in_full else (0, 255, 255)
                cv2.rectangle(vis, (int(d[0]), int(d[1])), (int(d[2]), int(d[3])), col, 2)
                cv2.putText(vis, f"{d[4]:.2f}", (int(d[0]), int(d[1]) - 4), cv2.FONT_HERSHEY_SIMPLEX, 0.6, col, 2)
                cx, cy, s = (d[0] + d[2]) / 2, (d[1] + d[3]) / 2, max(d[2] - d[0], 20) * 1.5
                c = img[int(max(0, cy - s / 2)):int(cy + s / 2), int(max(0, cx - s)):int(cx + s)]
                if c.size:
                    c = cv2.resize(c, (192, 96))
                    cv2.putText(c, f"{d[4]:.2f}{'' if in_full else ' T'}", (2, 12), cv2.FONT_HERSHEY_SIMPLEX, 0.4, (0, 255, 255), 1)
                    chips.append(c)
            # full-frame-only hits (not in tiles result) — should be none after merge, drawn anyway
            h, w = img.shape[:2]
            s = min(1.0, 1600 / max(h, w))
            cv2.imwrite(f"{OUT}/{key}.jpg", cv2.resize(vis, None, fx=s, fy=s, interpolation=cv2.INTER_AREA),
                        [cv2.IMWRITE_JPEG_QUALITY, 80])
            if chips:
                rows = [np.hstack(chips[i:i + 6] + [np.zeros_like(chips[0])] * (6 - len(chips[i:i + 6])))
                        for i in range(0, len(chips), 6)]
                cv2.imwrite(f"{OUT}/{key}_chips.jpg", np.vstack(rows))
            res[key] = {"full": [[round(x, 1) for x in d[:5]] for d in full],
                        "tiles": [[round(x, 1) for x in d[:5]] for d in tiles], "w": w, "h": h}
            print(key, w, h, "full", len(full), "tiles", len(tiles), flush=True)
    for k, v in lat.items():
        print(k, f"{1000 * np.mean(v[1:]):.1f} ms/frame (n={len(v) - 1})", "coreml->cpu fallbacks:", cm.n_fallback)
    json.dump({"frames": res, "latency_ms": {k: 1000 * float(np.mean(v[1:])) for k, v in lat.items()}},
              open(f"{OUT}/plates.json", "w"), indent=1)


if __name__ == "__main__":
    main()
