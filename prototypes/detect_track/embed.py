"""Q3b: SFace embeddings -> group tracks into persons (so the operator toggles a person once).

usage: MIN_SCORE=0.6 python embed.py <cache.json> [sim_thr=0.363]
Only "operator-visible" tracks are clustered (max score >= 0.6 and >= 5 detections).
Per track: up to 3 best detections are re-detected with YuNet inside a 2x crop to get the
5 landmarks, aligned with FaceRecognizerSF.alignCrop, embedded, averaged.
Clustering: greedy average-linkage on cosine similarity with a cannot-link constraint
(tracks that coexist in a frame are different people).
Writes $WORK/tracks/persons_<clip>.jpg: one row per person cluster, one thumbnail per track.
"""
import sys

from common import *
import track

cache = sys.argv[1]
THR = float(sys.argv[2]) if len(sys.argv) > 2 else 0.363
res, tracks, data = track.run(cache, verbose=False, write=False)
vis_tracks = [t for t in tracks if max(o[1] for o in t.obs.values()) >= 0.6 and len(t.obs) >= 5]
print(f"tracks total {len(tracks)}, operator-visible {len(vis_tracks)}")

want = {}  # frame -> [(track_idx, box)]
for ti, t in enumerate(vis_tracks):
    best = sorted(t.obs.items(), key=lambda kv: -kv[1][1] * (kv[1][0][2] - kv[1][0][0]) * (kv[1][0][3] - kv[1][0][1]))[:3]
    for f, (b, s, src) in best:
        want.setdefault(f, []).append((ti, b))

rec = cv2.FaceRecognizerSF.create(f"{MODELS}/face_recognition_sface_2021dec.onnx", "")
yn = cv2.FaceDetectorYN.create(f"{MODELS}/face_detection_yunet_2023mar.onnx", "", (320, 320), 0.4, 0.3, 50)
emb = {i: [] for i in range(len(vis_tracks))}
thumbs = {}
aligned_n = unaligned_n = 0
last = max(want) if want else -1
for i, _, img in iter_frames(f"{SAMPLES}/{data['clip']}", last + 1, data["start"]):
    for ti, b in want.get(i, []):
        H, W = img.shape[:2]
        cx, cy, s = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2, max(b[2] - b[0], b[3] - b[1])
        x0, y0 = int(max(0, cx - s)), int(max(0, cy - s))
        crop = img[y0:int(min(H, cy + s)), x0:int(min(W, cx + s))]
        if crop.size == 0:
            continue
        if crop.shape[0] < 160:  # upscale small crops so YuNet can find landmarks
            crop = cv2.resize(crop, None, fx=160 / crop.shape[0], fy=160 / crop.shape[0], interpolation=cv2.INTER_CUBIC)
        yn.setInputSize((crop.shape[1], crop.shape[0]))
        _, faces = yn.detect(crop)
        if faces is not None and len(faces):
            c = np.array([crop.shape[1] / 2, crop.shape[0] / 2])
            f = min(faces, key=lambda r: np.linalg.norm(r[:2] + r[2:4] / 2 - c))
            al = rec.alignCrop(crop, f)
            aligned_n += 1
        else:
            h2, w2 = crop.shape[:2]
            al = cv2.resize(crop[h2 // 4:3 * h2 // 4, w2 // 4:3 * w2 // 4], (112, 112))
            unaligned_n += 1
        e = rec.feature(al).flatten()
        emb[ti].append(e / np.linalg.norm(e))
        if ti not in thumbs:
            thumbs[ti] = cv2.resize(al, (64, 64))
print(f"crops aligned {aligned_n}, unaligned fallback {unaligned_n}")

ids = [i for i in emb if emb[i]]
E = {i: np.mean(emb[i], 0) / np.linalg.norm(np.mean(emb[i], 0)) for i in ids}
frames_of = {i: set(vis_tracks[i].obs) for i in ids}
clusters = [[i] for i in ids]


def csim(a, b):
    return float(np.mean([E[x] @ E[y] for x in a for y in b]))


def conflict(a, b):
    fa = set().union(*(frames_of[x] for x in a))
    fb = set().union(*(frames_of[x] for x in b))
    return bool(fa & fb)


while True:
    best = None
    for x in range(len(clusters)):
        for y in range(x + 1, len(clusters)):
            s = csim(clusters[x], clusters[y])
            if s >= THR and (best is None or s > best[0]) and not conflict(clusters[x], clusters[y]):
                best = (s, x, y)
    if not best:
        break
    _, x, y = best
    clusters[x] += clusters[y]
    del clusters[y]
clusters.sort(key=len, reverse=True)
print(f"tracks embedded {len(ids)} -> person clusters {len(clusters)} (thr {THR}); sizes {[len(c) for c in clusters]}")

rows = []
for n, c in enumerate(clusters):
    if len(c) < 2 and n > 25:
        continue
    row = np.full((70, 64 * 14 + 40, 3), 30, np.uint8)
    cv2.putText(row, str(n), (3, 40), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 255, 255), 1)
    for k, ti in enumerate(c[:14]):
        row[3:67, 40 + 64 * k:40 + 64 * (k + 1)] = thumbs[ti]
    rows.append(row)
out = f"{WORK}/tracks/persons_{data['clip'].split('.')[0]}.jpg"
if rows:
    cv2.imwrite(out, np.vstack(rows))
print(out)
