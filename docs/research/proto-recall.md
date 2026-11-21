# Prototype: face/head recall with ground truth (Nov 2026)

Code: `prototypes/recall_eval/` (README there). M1 16 GB, ORT 1.32, OpenCV 5.1. **M** = measured, **I** = by-eye judgement.
Follow-up to `proto-detect-track.md`: replaces its by-eye recall numbers with WIDER FACE ground truth.

## Method
- **Data**: WIDER FACE val (HF mirror `CUHK-CSE/wider_face`, sha256 matches the LFS oid; easy/medium/hard lists from the
  official `eval_tools.zip`). License **CC BY-NC-ND 4.0**, research only: used locally for evaluation, never
  committed or redistributed. Fixed random subset: **500 images (seed 0), 4,617 valid faces** (invalid-flagged faces ignored).
- **Redaction match** (not IoU): a GT face counts as covered when its centre pixel and >= 70% of its area lie inside the
  union of all predicted boxes, each dilated by 25% (+15% of height upward). No NMS across tiles: the union is what is drawn.
- **out%** = share of image pixels blacked out that are outside every (equally dilated) GT face. Upper bound on
  over-redaction: WIDER crowds have unannotated faces and backs of heads count as "outside".
- Images are ~1024 px wide, so buckets are in absolute face pixels, as in 1080p video. Tiles = native 640 px (25% overlap);
  `up2` = 320 px tiles upscaled 2x; `multi` = full + tiles + up2; YuNet `small` = whole image at long side 640 (big faces).
- Head boxes from pose (`headk`): square around nose/eyes/ears, size max(1.3 x keypoint span, 0.6 x shoulder width),
  only when >= 1 head keypoint >= 0.3 (the "top of person box" fallback added 2-3x the false area for little recall).

## Results: recall % by face height (n = 495 / 903 / 1234 / 1157 / 828 faces; >=10 px n = 4,122)

| config (score thr) | <10 | 10-16 | 16-32 | 32-64 | 64+ | >=10 | easy | med | hard | out% |
|---|---|---|---|---|---|---|---|---|---|---|
| Yf YuNet full (0.3) | 51 | 68 | 84 | 91 | 96 | 84.8 | 95.5 | 92.7 | 85.1 | 3.0 |
| Yt +640 tiles (0.3) = previous recommendation | 55 | 72 | 87 | 92 | 96 | 87.0 | 96.1 | 93.6 | 87.2 | 4.3 |
| Yt (0.2) | 68 | 80 | 92 | 94 | 98 | 91.0 | 97.6 | 95.3 | 91.1 | 8.4 |
| Yu full+2x tiles (0.3) | 74 | 83 | 91 | 95 | 98 | 91.6 | 97.4 | 95.7 | 91.7 | 11.7 |
| Ym multi (0.3) | 75 | 83 | 92 | 95 | 98 | 92.1 | 97.4 | 96.0 | 92.3 | 12.3 |
| Ym (0.2) | 85 | 90 | 96 | 97 | 99 | 95.3 | 98.8 | 97.6 | 95.4 | 23.6 |
| Apple Vision faces full / +tiles (Swift) | 0 / 0 | 0 / 0 | 2 / 7 | 38 / 58 | 78 / 85 | 27.0 / 35.4 | 71 / 81 | 52 / 67 | 28 / 36 | 0.9 / 1.0 |
| Vision upper-body box (top half) | 4 | 9 | 30 | 67 | 76 | 45.0 | 77.0 | 69.4 | 45.8 | 13.3 |
| Vision body-pose head box | 1 | 3 | 21 | 56 | 67 | 36.2 | 67.3 | 59.4 | 36.9 | 2.6 |
| RTMO-m full -> head (0.3) | 2 | 9 | 41 | 78 | 94 | 54.9 | 92.7 | 83.5 | 56.1 | 6.1 |
| RTMO-m tiles -> headk (0.3) | 8 | 15 | 51 | 85 | 98 | 61.8 | 96.4 | 89.3 | 63.0 | 5.0 |
| YOLOX-m full + RTMPose-m -> head (0.3) | 25 | 32 | 67 | 87 | 96 | 70.7 | 94.1 | 90.1 | 71.7 | 6.2 |
| **R = Ym (0.3) + YuNet small (0.3) + RTMO tiles headk (0.3)** | 78 | 86 | 95 | 98 | **99.9** | **94.6** | 99.6 | 98.6 | 94.7 | 16.1 |
| R with YuNet at 0.25 | 82 | 88 | 96 | 98 | 99.9 | 95.5 | 99.6 | 98.8 | 95.7 | 20.6 |
| R + Vision faces full+tiles | 78 | 86 | 95 | 98 | 99.9 | 94.6 | 99.6 | 98.6 | 94.8 | 16.2 |
| R + YOLOX-full/RTMPose heads | 81 | 86 | 95 | 98 | 99.9 | 94.8 | 99.6 | 98.7 | 95.0 | 17.2 |
| *SCRFD-10G tiles (0.2), NON-COMMERCIAL* | 69 | 82 | 94 | 98 | 99 | 93.5 | 97.6 | - | - | **1.9** |
| *SCRFD-10G multi (0.2), NON-COMMERCIAL* | 77 | 86 | 95 | 98 | 99.5 | 95.0 | - | - | - | 3.3 |
| *SCRFD-34G tiles (0.2), NON-COMMERCIAL* | - | 87 | 96 | 98 | 99 | 95.1 | - | - | - | 4.1 |
| *SCRFD-10G multi (0.2) + RTMO headk* | - | 87 | 96 | 99 | 99.8 | 95.6 | - | - | - | 7.3 |

Sensitivity of R (**M**): dilation 0 / 25% / 50% / 100% -> >=10 px recall 92.2 / 94.6 / 96.0 / 97.2, out% 9.4 / 16.1 /
22.2 / 32.8. Coverage criterion 50% / 70% / 90% -> 95.4 / 94.6 / 93.2. Threshold sweeps: `score.py curve`.

Findings:
- **M** YuNet recall is a threshold/area trade-off, not a ceiling: multi-scale at 0.2 reaches 95% (>=10 px) but blacks out
  ~24% of each image outside faces. Every 0.1 of threshold is worth ~3-4 pts recall on 10-32 px faces.
- **M** The permissive price is **precision, not recall**: SCRFD (non-commercial) gets the same ~95% at 3% out-area
  instead of 24%; at equal out-area (~3%) YuNet-multi recall is ~85% vs SCRFD's 95%. On >=32 px faces the permissive
  ensemble R (98-99.9%) is as good as SCRFD.
- **M** Apple Vision is genuinely weak, not a binding bug: on all 44 project frames the Swift CLI and pyobjc return the
  identical face count (full frame), and on WIDER it never finds a face < 16 px and gets 71% of "easy". Adding it to R gains
  +0.0 pts. Vision humans/pose are worse than RTMO. **Drop Vision.**
- **M** Pose-derived head boxes add the largest faces (64+: 97.6 -> 99.9%, 32-64: 95.0 -> 97.9%: occluded, profile,
  looking down) at +4 pts out-area. They are no help for faces < 16 px (person/pose models do not see small people).
- **I** On project frames (chips of every R box outside the old union, on the 5 frames holding the 9 old "missed-by-all" faces + 6 bodycam frames): R newly covers
  the profile face with glasses (tessa@5), the masked woman looking down (krakow@14) and probably 2 tiny faces in
  mixkit_4332@12 (~4-5 of the 9; not re-identified rigorously). RTMO head boxes also cover many **backs of heads** in
  tessa, and the bodycam person seen from behind at 80 s (Vision humans found 0 there). Night bodycam frames still produce
  some head boxes on dark clutter.

## Residual misses of R (**I**, 48 random of 93 misses >= 16 px, 2.9%)
Motion/defocus blur (~25%), dark/low-light faces (~15%), face only partly inside a box (coverage < 70%; bigger dilation
fixes most) (~20%), heavy occlusion by hands/objects/flags (~15%), printed/poster/screen faces (~10%), turned away (~10%).
Plus faces < 10 px: 22% missed (n=495), and 10-16 px: 14% missed.

## Throughput (M, 1080p mixkit_4437, 5 frames, machine idle; ms/frame)
| candidate | CoreML EP | CPU |
|---|---|---|
| YuNet full / tiles / up2 / multi (OpenCV CPU) | - | 20 / 77 / 318 / 376 |
| SCRFD-10G full / tiles | 56 / 497 | 108 / 965 |
| SCRFD-34G full / tiles | 59 / 503 | 376 / 3372 |
| RTMO-m full / tiles | 132 / 1170 | 253 / 2204 |
| YOLOX-m full (+RTMPose-m) | fails (end2end NMS) | 275 (351 w/ pose on CoreML batch 1) |
| YOLOX-m tiles (+RTMPose) | fails | 2547 (2891) |
| Apple Vision face / +tiles / humans / pose | 33 / 46 / 6 / 9 (OS-chosen) | |

Recommended ensemble R every frame: ~376 + ~10 + 1170 = **~1.56 s/frame = ~47 min per minute of 1080p30**. Too slow.
Proposed schedule (**unverified**, relies on tracking/interpolation from proto-detect-track): YuNet full every frame
(20 ms) + YuNet tiles+up2 every 3rd frame (~120 ms avg) + RTMO tiles every 6th frame (~195 ms avg) + YuNet small
every frame (~8 ms) -> ~345 ms/frame -> **~10 min per minute of 1080p30**. Small faces move < 2 px per frame, persons
are slow; tracking should recover most per-frame misses (a face missed in one frame but hit in neighbours gets interpolated),
so video recall should exceed these static-image numbers, but this is not measured.

## Recommendation
1. **Default detector ensemble (permissive)**: YuNet 2023mar multi-scale (full + 640 tiles + 2x 320 tiles + long-side-640
   pass) at score >= 0.3, union with RTMO-m (tiles) pose -> head boxes at person score >= 0.3 (keypoint-only boxes).
   Dilation 25% + 15% upward (50% if the owner accepts ~22% out-area: +1.4 pts). Offer a "sensitive" preset with YuNet 0.2-0.25.
2. **Ask the owner about SCRFD**: it buys ~7x less over-redaction at equal recall. InsightFace pretrained weights are
   non-commercial; a commercial licence from InsightFace or retraining SCRFD (code MIT) on a commercially usable face set
   would be needed. Note also: YuNet weights (MIT) were trained on WIDER FACE (non-commercial dataset); RTMO/RTMPose
   (Apache-2.0) on Body7 (includes datasets with research-only terms). Get the owner's legal view on "weights trained on
   NC data" before shipping any of them.
3. **Operator workflow must cover the residual**: (a) "person-level redaction" toggle that redacts the head region of
   every tracked person (RTMO head box, fallback top of person box) - covers backs of heads, blur and occlusion at the cost
   of more area; (b) miss-hunting aids: show person tracks with no face/head box, frames where track coverage drops, a
   low-threshold (0.1-0.2) "possible face" layer shown but not applied, and a zoomed tile-by-tile review mode for crowds;
   (c) a "redact region" brush for posters/screens/crowds of < 10 px faces (whole-crowd blur is the only safe answer there).
4. Plates/OSD unchanged from the previous doc.

## Dependencies and downloads (nothing added to the venv)
- Python packages: **none added**. (`rtmlib` 0.0.16, Apache-2.0, was tried and uninstalled: it requires `opencv-python`,
  which conflicts with the installed `opencv-contrib-python-headless`; its pre/post-processing is re-implemented in ~80 lines.)
- Models (scratch only, `work/proto-recall/models/`): RTMO-m body7 640, YOLOX-m human-art, RTMPose-m body7 256x192,
  RTMDet-nano person (unused) - all from `download.openmmlab.com`, **Apache-2.0**. SCRFD `det_10g.onnx` (HF
  `public-data/insightface` mirror of buffalo_l) and `scrfd_34g_gnkps` (HF `immich-app`, labelled MIT by the mirror but
  originally InsightFace) - **NON-COMMERCIAL, reference only, owner approval needed**.
- Tools: `swiftc` (Xcode) for `vision_cli.swift`.
- No reputable Apache/MIT CrowdHuman head detector found (HF results are AGPL Ultralytics, unlicensed, or CC-BY-NC; and
  CrowdHuman itself is non-commercial); pose -> head boxes are the substitute. MediaPipe not tested (BlazeFace full-range
  is 192 px input; unlikely to help small faces).

## Not done / caveats
- **Dropped for time**: YOLOX-m *tiled* + RTMPose run (2.2 s/img on CPU) was killed half-way; only its full-frame variant
  is scored. MediaPipe not tested. Bench is 5 frames of one clip. WIDER timings were taken with two runs in parallel.
- WIDER is photos (sharper, better lit than bodycam/night video); recall on the owner's footage will be lower.
  Project-frame rescoring is by eye on chips only. Temporal gains are argued, not measured.
- out% counts unannotated faces/backs of heads as false area, so it overstates over-redaction in crowds.
