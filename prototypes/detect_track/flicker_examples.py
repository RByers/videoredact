"""Render remaining flicker events after the full leak-prevention pipeline (for eyeballing whether
they are real holes or metric artefacts).  usage: python flicker_examples.py <cache.json> [n]
Each row: frame t-k | t | t+k crops around the event; green = plan boxes (dilated), red = expected midpoint."""
import random
import sys

from common import *
import track

cache = sys.argv[1]
n = int(sys.argv[2]) if len(sys.argv) > 2 else 8
res, tracks, data = track.run(cache, verbose=False, write=False)
nf, fps = len(data["frames"]), data["fps"]
cov = {}
for t in tracks:
    for f, (b, _) in track.track_boxes(t, nf, fps).items():
        cov.setdefault(f, []).append(track.dilate(b))
ev = []
track.flicker(data["frames"], cov, events=ev)
random.seed(0)
ev = random.sample(ev, min(n, len(ev)))
need = sorted({e[0] + d for e in ev for d in (-e[1], 0, e[1])})
imgs = {}
for i, _, img in iter_frames(f"{SAMPLES}/{data['clip']}", max(need) + 1, data["start"]):
    if i in need:
        imgs[i] = img
rows = []
for t, k, a, b, mid in ev:
    cells = []
    for f in (t - k, t, t + k):
        im = imgs[f].copy()
        for bb in cov.get(f, []):
            cv2.rectangle(im, (int(bb[0]), int(bb[1])), (int(bb[2]), int(bb[3])), (0, 255, 0), 1)
        cv2.rectangle(im, (int(mid[0]), int(mid[1])), (int(mid[2]), int(mid[3])), (0, 0, 255), 1)
        cx, cy, s = (mid[0] + mid[2]) / 2, (mid[1] + mid[3]) / 2, max(mid[2] - mid[0], 16) * 3
        H, W = im.shape[:2]
        x0, y0 = int(min(max(0, cx - s), W - 2 * s)), int(min(max(0, cy - s), H - 2 * s))
        c = cv2.resize(im[max(0, y0):y0 + int(2 * s), max(0, x0):x0 + int(2 * s)], (200, 200))
        cv2.putText(c, f"f{f}", (3, 14), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (255, 255, 255), 1)
        cells.append(c)
    rows.append(np.hstack(cells))
out = f"{WORK}/tracks/flicker_{os.path.basename(cache)[:20]}.jpg"
cv2.imwrite(out, np.vstack(rows))
print(out, len(ev))
