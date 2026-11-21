# Prototype: detect -> track (de-risking, Nov 2026)

Code: `prototypes/detect_track/` (README there). Machine: M1, 16 GB, macOS 27.2. Models: YuNet 2023mar
(cv2.FaceDetectorYN, CPU), Apple Vision `VNDetectFaceRectanglesRequest` rev 3 and
`VNDetectHumanRectanglesRequest` via pyobjc, yolo-v9-t-640 plate ONNX (ORT 1.32), SFace. Nothing installed.
**M** = measured, **I** = impression / by-eye judgement. No ground truth exists; all recall numbers come
from one reviewer looking at chip sheets, so treat them as +-15% and biased toward what *some* detector found.

## Q1 Face detection recall

Method: 44 frames from 13 clips, 6 variants each (codes below), boxes clustered across variants and numbered.
22 frames (118 faces) were reviewed by eye: each cluster marked face / not-face, faces with no box counted.
Back of head = not a face. Shibuya (mixkit_4401, 240-300 clusters/frame of 5-10 px faces) was not countable.
`Yf` YuNet full frame (long side 1280), `Yt` +native 640 px tiles, `Yu` +2x-upscaled 320 px tiles,
`Vf/Vt/Vu` same for Apple Vision.

**M** recall % / false positives per frame (22 reviewed frames: 7 crowd, 6 bodycam, 5 dashcam, 4 talking-head):

| YuNet score >= | Yf | Yt | Yu | Vf | Vt | Vu | Yt or Vf | Yu or Vu | all | missed by all |
|---|---|---|---|---|---|---|---|---|---|---|
| 0.3 | 71/1.5 | 82/2.7 | 88/7.6 | 8/0.0 | 19/0.0 | 28/0.0 | 82/2.7 | 88/7.6 | 92/8.6 | 9 of 118 |
| 0.5 | 46/0.3 | 55/0.6 | 61/2.0 | (same) | | | 55/0.6 | 62/2.0 | 64/2.2 | |
| 0.7 | 29/0.1 | 37/0.2 | 37/0.5 | | | | 37/0.2 | 39/0.5 | 44/0.5 | |

**M** recall by face height (score >= 0.3; true-face clusters only, n=109):

| height px | n | Yf | Yt | Yu | Vf | Vt | Vu |
|---|---|---|---|---|---|---|---|
| <16 | 11 | 55 | 73 | 100 | 0 | 0 | 0 |
| 16-32 | 47 | 74 | 87 | 94 | 0 | 2 | 21 |
| 32-64 | 28 | 82 | 89 | 96 | 0 | 29 | 36 |
| >=64 | 23 | 87 | 100 | 96 | 39 | 57 | 57 |

Findings:
- **M** Apple Vision face rectangles is nearly useless here: 8% recall full-frame, never under 32 px, and only
  39% of faces >= 64 px. Revisions 1/2 found 0 of ~10 clear faces on a 1080p crop where rev 3 found 3; same
  result via CGImage and via file URL, CPU-only or not; it works on a single close face (confidence ~0.74).
  **I** This contradicts tech-options.md. It may be a pyobjc/OS-27 quirk; re-check once with a Swift CLI before
  dropping it, but do not plan on it. In the union it added 0 faces that YuNet-tiles missed.
- **M** YuNet scores for real small faces are low (0.3-0.6): the useful threshold is ~0.3, not 0.5-0.9.
  Tiling (Yt) adds +11 pts recall for 4.3x the cost at 1080p; 2x-upscaled tiles (Yu) add another +6 pts but
  triple the false positives (fabric prints, candles, lamps, signs) and cost 4x Yt.
- **I** Classes missed by every variant: faces under ~10 px (Shibuya), billboard/poster faces cropped at the frame
  edge, dark faces in night handheld footage, partially occluded faces at the frame border, heavy motion blur.
  Backs of heads are frequently boxed by YuNet at 0.3 (good for privacy, counted as FP above).
- **M** `VNDetectHumanRectanglesRequest` found 0 persons in all 6 bodycam frames (a person is visible from behind at
  80 s) and 0-8 per crowd frame against dozens of people. **I** A person/head detector fallback IS necessary
  (bodycam backs-of-head, tiny crowds, night), but Vision humans is not good enough; evaluate a permissive person
  detector (RF-DETR-nano Apache-2.0 or similar) with an "upper 30% of person box" policy.
- **M** Display-aspect trap is real: Krakow (coded 1920x1080, SAR 19:60) must be rescaled to 608x1080 before
  detection or faces are squashed 3x.

## Q2 Plates (20 frames: 3 dashcams, bodycam, parking/traffic portrait, 4K street, Krakow)

- **M** Full-frame (letterbox to 640) found 1 plate in 20 frames (Krakow, close car). With 640 tiles: 4K street
  3 real plates (+1 street-name sign), urban dashcam 1 distant plate at 0.21, bodycam 2 trailer plates.
- **M** False positives at high score: burned-in dashcam timestamp OSD (0.8+ in every urban frame), subtitles
  (0.85), house-number/street signs. These are text, so over-redaction of overlays is likely; plan an OSD mask.
- **I** The sample set has very few readable plates (markham/millville night, mixkit_1599/2037 show none), so
  plate recall is **not measured**. Tiling is mandatory at 1080p+ (plates are 15-40 px).
- **M** Speed: CoreML EP is 1.5-9x faster than CPU (table in Q4); tiles are ~106 ms at 1080p, ~730 ms at 4K.
  **M** ORT CoreML EP crashes when the end2end NMS has zero candidates (dynamic
  0-length shape); the prototype falls back to a CPU session per call. Fix properly by exporting without
  end2end NMS and doing NMS in numpy.

## Q3 Tracking and leak prevention

Own ByteTrack-style tracker (`track.py`): high/low score split (0.6/0.3), Hungarian IoU match on 1.6x-scaled
constant-velocity predictions, low-score second association (IoU 0.5), no confirmation step (every detection
belongs to a track), max age 1 s. Post: merge co-temporal duplicates (IoS > 0.5 on >= 60% shared frames, union box),
link fragments (end->start gap <= 1.5 s, extrapolated box overlap), linear gap interpolation <= 1.5 s,
pad 0.5 s before/after with extrapolated motion, dilate 25% (+15% upward).
Flicker metric: (t, face) events where detections at t-k and t+k (k<=3) overlap but frame t is not covered.

**M** on every-frame `Yt+Vf` detections (all detections >= 0.3 / only >= 0.6):

| clip (frames) | raw tracks | after merge+link | tracks max>=0.8 & >=5 dets | flicker raw | +tracker+interp | final | final dilated |
|---|---|---|---|---|---|---|---|
| tessa 720p (250) | 813 / 97 | 401 / 76 | 35 / 32 | 760 / 194 | 347 / 59 | 117 / 41 | 50 / 18 |
| nyc 1080x1920 (428) | 1470 / 227 | 683 / 176 | 43 / 30 | 1001 / 184 | 543 / 104 | 144 / 84 | 52 / 43 |
| 4437 street (500) | 1465 / 239 | 728 / 194 | 64 / 59 | 1127 / 231 | 696 / 152 | 309 / 141 | 208 / 120 |
| bodycam night (899) | 391 / 24 | 238 / 23 | 1 / 0 | 105 / 0 | 55 / 0 | 4 / 0 | 2 / 0 |

- **M** Second association cuts raw tracks 2-3x (tessa 2525 -> 813 at >= 0.3). Fragment linking halves tracks
  again. Every raw detection stays covered by the plan (0 uncovered frames, by construction).
- **M** Gap filling + padding + dilation removes 93-95% of flicker events on nyc/tessa, 82% on 4437.
  **I** I rendered 8 random remaining events on 4437: all 8 were metric artefacts (pairing two *different*
  neighbouring faces, or texture FPs), the real faces were covered. Next metric should pair by track id.
- **M** Cost: covered area 4-20x the raw detection area (padding of hundreds of short FP tracks dominates).
- **M/I** Operator burden is the real problem: 76-194 tracks per 10-20 s of crowd at >= 0.6, 400-700 at >= 0.3.
  Hiding "suspect fragments" (<= 2 dets, max < 0.6) removes ~45% of the >= 0.3 tracks. UI must batch-review.
- **SFace person clustering** (operator-visible tracks only; average-linkage, cosine >= 0.363, cannot-link for
  co-occurring tracks): **M** tessa 47 -> 20 groups, nyc 37 -> 25, 4437 84 -> 35. **I** By eye: on sharp 720p
  faces most multi-track groups were pure (7 of 11), with some under-merging (one man in 3 groups); on blurry or
  small faces (4437) at least 6 of 17 multi-track groups mixed different people, including big "junk" groups.
  So grouping roughly halves clicks but **un-redacting a person group can leak other people**: groups must be
  shown as suggestions with per-track thumbnails, and "un-redact person" must expand to its tracks for review.

## Q4 Throughput (M, nothing else running; YuNet uses OpenCV DNN CPU threads)

| per frame | 1080p | 4K |
|---|---|---|
| decode+BGR (PyAV sw, threaded) | 1.5-3 ms (H.264 300 fps, VP9 520, AV1 390) | 18 ms (VP9 55 fps; VideoToolbox 94 fps) |
| YuNet full / +tiles / +2x tiles | 23 / 98 / 388 ms | 44 / 470 / 1311 ms |
| Vision faces full / +tiles | 15 / 80 ms | 20 / 415 ms |
| Vision humans | 12 ms | 34 ms |
| Plates full / tiles (CoreML; CPU) | 43 / 106 ms (CPU 64 / 756)* | 17 / 733 ms (CPU 158 / 2237) |

\* includes CoreML->CPU fallbacks on empty frames, hence 1080p slower than 4K full-frame.
- **M** End-to-end decode + Yt + Vf every frame: 8.1-8.9 fps at 1080p, 12.8 fps at 720p. Per minute of 30 fps
  video: **~3.5 min at 1080p**, ~15 min at 4K (tiles scale with area). Adding plate tiles: ~6.5 min/min at 1080p.
- **I** Detecting every frame with tiles is affordable at 1080p for an overnight batch, not interactively.
  Proposed (untested) hybrid: full-frame YuNet every frame (23 ms) + tiles every 3rd frame (small faces move few
  px per frame) + tracker interpolation; ~50 ms/frame -> ~1.5 min/min at 1080p. Decode is never the bottleneck.

## Q5 Track format sketch

Dense per-frame export (what the prototype writes) is ~750 KB per 14 s clip (~3 MB/min, ~200 MB/h): too big.
Store detections as keyframes and derive the rest:
```json
{"version":1,"video":{"sha256":"...","n_frames":428,"time_base":"1/1000","fps":"30/1","w":1080,"h":1920,
  "sar":"1/1","frame_pts":"<sidecar array or URL, pts per decoded frame index>"},
 "params":{"detector":"yunet-2023mar:tiles640@0.3","pad_frames":15,"dilate":0.25,"max_gap_frames":45},
 "persons":[{"id":"p3","label":"Person C","tracks":["t17","t42"],"source":"sface-avg-0.363","confirmed":false}],
 "objects":[{"id":"t17","class":"face","person":"p3","redact":true,"review":"unreviewed|kept|removed",
   "first":12,"last":96,"max_score":0.91,"n_det":61,"merged_from":["t17","t88"],
   "keys":[[12,0.400,[634.8,1280.6,723.1,1388.8],0.61,"yunet"],[13,0.433,[...],0.66,"yunet+vision"]],
   "manual":[[50,[...]]],"interp":"linear","pad":[15,15],"pad_motion":"extrapolate"}]}
```
Frame index is primary key, pts carried alongside (VFR). Each materialised box carries
`kind: det|interp|pad|manual` so the renderer and the audit log can show provenance.

## Recommended configuration (for the next step)
YuNet full + 640 tiles at score >= 0.3 on every frame (or the hybrid above, after validating it); plates with
640 tiles on CoreML (fix the end2end export); tracker as prototyped with all leak-prevention steps on;
a real person/head detector as the recall net; SFace grouping only as reviewable suggestions.
Drop Apple Vision faces unless a Swift re-test shows a pyobjc problem.

## Risks
1. Recall on tiny/dark/blurred faces: 9/118 faces missed by everything, and the GT is biased toward detectable faces.
2. Operator overload in crowds (hundreds of tracks/min) from low thresholds; needs batch review UI or person boxes.
3. Person grouping merges different people on low-quality faces -> leak if used to un-redact.
4. Plate recall unmeasured (no suitable footage); text overlays cause high-score plate FPs.
5. 4K throughput (~15 min per minute with tiles); ORT CoreML EP fragility.

## What the owner should supply
- 5-10 representative clips of *their* footage (bodycam/dashcam/phone, day+night, 4K if used), 30-60 s each.
- Labels for 3-5 of them: face/head boxes every 10th frame (CVAT, ~2-4 h) so recall can be measured, not eyeballed.
- Dashcam/parking footage with readable plates in daylight and at night.
- Policy decisions: is back-of-head / whole-person redaction required? Acceptable over-redaction?
