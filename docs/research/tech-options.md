# Technical options: offline video redaction on Apple Silicon

Status: research only, nothing installed. Date: 2026-11-21.
Guiding rule: **recall over precision**. The auditor penalises leaks, not over-redaction, so every stage
must fail closed: pad, dilate, interpolate, and flag anything uncertain for the operator.
Speed figures marked "~" are estimates for this machine. Prototype experiments P1–P12 must confirm them.

## 1. Machine inventory (read-only, observed)

| Item | Value | Implication |
|---|---|---|
| Model | MacBook Pro 13" M1 (MacBookPro17,1) | 8 CPU cores (4P+4E), 8-core GPU (Metal 4), 16-core Neural Engine |
| RAM | 16 GB unified | SAM2-tiny / whisper large are feasible. Keep 1080p/4K frames streaming, never all in RAM |
| OS | macOS 27.2.1 (build 26B131), arm64 | Vision framework + Core ML present. Xcode + Swift 6.4.2 + `coremlcompiler` installed |
| Disk | 228 GiB, **only ~19 GB free** | **Tight.** A 4K iPhone clip is ~400 MB/min, and the proxy + output + work files roughly triple that. Process a session's files straight from the USB stick and clean `work/` aggressively |
| ffmpeg / ffprobe | **Not installed** | Must be added (static build in `vendor/`, or Homebrew by its owner) |
| exiftool | 13.50 (Homebrew) | Already usable for metadata audits |
| Python | `/usr/bin/python3` 3.9.6 (Apple CLT), Homebrew 3.12.4 and 3.14.6 | Use 3.12 (best wheel coverage for onnxruntime/torch/opencv). 3.14 wheels are still patchy |
| Node | `/usr/local/bin/node` v24.13 (root-owned), Homebrew node 26.8.1 | Not needed with the no-build frontend |
| uv | Not installed | Recommended (single static binary, can go in `vendor/`) |
| Other | cmake 4.4, wget, sqlite 3.53, openjdk, dotnet, gh | cmake helps if whisper.cpp is built from source |
| **Homebrew ownership** | `/opt/homebrew` is owned by user `rick` (group admin). The agent user `rbagent` is **not** in `admin`, and `brew list` already hits `Permission denied` on lock files | **`brew install` will fail as this user.** Either the owner runs brew, or (recommended) everything goes project-local under `vendor/`. Project-local is also what the thumb-drive deployment needs anyway |

## 2. Recommendations by area

### 2.1 Face detection (highest risk area)
| Option | License (code / weights) | Size | ~Speed on M1 | Accel path | Notes |
|---|---|---|---|---|---|
| **YuNet 2023mar** (OpenCV Zoo) — DEFAULT detector A | MIT / MIT | 0.23 MB ONNX | ~3–8 ms at 640 px on CPU (OpenCV DNN) | CPU NEON is plenty. ONNX Runtime CoreML EP is an option | Weak on faces under ~10 px and on strong profiles. Compensate with tiling/upscaling (below). The 2026may dynamic-shape variant has the same weights |
| **Apple Vision `VNDetectFaceRectanglesRequest`** (rev 3) — DEFAULT detector B | OS framework (free, no redistribution) | 0 (in OS) | ~10–30 ms/frame at 1080p on the Neural Engine | ANE/GPU automatically | Good on profile faces and low light, and returns roll/yaw. Call it from a small Swift CLI (`swiftc`, already present) or via `pyobjc-framework-Vision` (MIT). Combines naturally with `VNDetectHumanRectanglesRequest` / `VNTrackObjectRequest` |
| SCRFD-10G/2.5G (InsightFace) | MIT code / **weights non-commercial research only** | 4–17 MB | ~10–25 ms with CoreML EP | ORT CoreML EP | Best WIDER-hard recall per FLOP. **Owner approval needed** (flag) |
| RetinaFace-R50 (biubug6 PyTorch) | MIT code. Weights trained on WIDER FACE (dataset is non-commercial research) | 105 MB | ~80–150 ms (MPS) | PyTorch MPS / ONNX→CoreML | Strong recall. Weight licensing is ambiguous, so flag it |
| YOLOv8/11-face variants | **AGPL-3.0** (Ultralytics) | 6–50 MB | fast | CoreML export | **Avoid.** The AGPL contaminates the tool if it is ever shared or networked |

**Default:** run **YuNet and Apple Vision together and take the union** (two different families, so they
fail differently). Small faces: run each detector on the full frame resized to ≤1280 px **plus**
overlapping 640 px tiles at native resolution (SAHI-style), then merge with NMS at IoU 0.3.
Thresholds: low (YuNet score ≥0.5 instead of 0.9). Over-detections cost only operator clicks.
SCRFD is an optional third member if the owner accepts the non-commercial license.

### 2.2 License plates
| Option | License | Size | ~Speed | Notes |
|---|---|---|---|---|
| **open-image-models `yolo-v9-t-640/512-license-plate-end2end`** — DEFAULT | MIT (repository). Weights shipped by the same MIT repo. Training data not stated, so **verify the weight license and data provenance** | ~8 MB ONNX (t), ~30 MB (s-608) | ~15–30 ms at 640 px (ORT CoreML EP) | mAP50-95 0.758 (t-640), 0.772 (s-608). Not Ultralytics (YOLOv9 lineage is GPL-3 for the original WongKinYiu code), so check headers. Pip package `open-image-models`, used by `fast-alpr` |
| RF-DETR (Roboflow), fine-tuned on plates | Apache-2.0 (nano/small/medium) | 30–120 MB | ~40–100 ms | Needs our own fine-tune (Open Images "Vehicle registration plate", CC-BY). Fallback if the open-image-models weights prove unclear |
| Apple Vision `VNRecognizeTextRequest` | OS | 0 | ~50–200 ms | Catches plates as text regions. Good as the second-family validator for plates |
| Generic two-stage: vehicle detect (RF-DETR COCO car/truck/bus/motorcycle) then plate search in the lower half | Apache-2.0 | | | Raises recall on far plates. Optionally redact whole far-away vehicles at small scale |

Plates are small. Use the same tiling as faces, and run plate detection only inside dilated vehicle boxes at native resolution.

### 2.3 Tracking, identity, and leak-proofing
| Option | License | Notes |
|---|---|---|
| **ByteTrack** (via `supervision` MIT, or the ~300-line reference, MIT) — DEFAULT | MIT | Keeps low-score detections, which suits recall. Pure Python/numpy, so it is free next to detection cost |
| OC-SORT | MIT | Better through non-linear motion and occlusion. Good alternative |
| BoT-SORT | MIT | Adds camera-motion compensation and ReID. Heavier |
| norfair | BSD-3 | Simple, flexible distance functions |
| **boxmot** | **AGPL-3.0** | **Avoid** (packages all of the above under AGPL) |

Leak-proofing, all on by default, so the redaction plan is a superset of the raw tracks:
1. **Bidirectional pass.** Track forward and backward over the cached per-frame detections, then union the tracks (catches the first frames before a face is "confirmed").
2. **Gap fill.** Interpolate boxes linearly (or with a constant-velocity Kalman) across detector gaps up to N frames (e.g. 1 s). Longer gaps are flagged.
3. **Temporal padding.** Extend each track ±K frames (default 0.5 s) beyond the first and last detection.
4. **Spatial dilation.** Grow boxes by 20–40% plus a motion-dependent margin (|velocity| × 1 frame). Faces use the head ellipse: grow upward for hair and ears.
5. **Never trust confirmation.** Unconfirmed one-frame detections are still redacted by default. The operator can only *remove* them explicitly.
6. **Hidden frames.** Detect on every decoded frame, including ones outside MP4 edit lists, and verify the output frame count.

Manual operator regions are propagated between keyframes by:
- **OpenCV CSRT** (`opencv-contrib-python`, Apache-2), ~20–40 fps CPU at 1080p crop. Simple, drifts.
- **Apple `VNTrackObjectRequest`**: free, ANE-accelerated, good default. `VNGenerateOpticalFlowRequest` warps polygons.
- **SAM 2.1 tiny/small** (Apache-2.0, 39/46M params; Apple publishes Core ML fp16 `coreml-sam2.1-tiny`). ~100 ms/frame MPS on an M2 Max (~10 fps), so expect ~4–6 fps on an M1 at 720p. Feasible for operator-initiated objects, not for whole videos. EdgeTAM / EfficientTAM are faster successors (check their licenses).
- Always keyframe-interpolate the operator's boxes as a floor, union with the tracker output, and show drift for review.

**Person grouping** (toggle a person once): face embeddings with **SFace** (OpenCV Zoo, Apache-2.0, 37 MB,
~5 ms/crop). Agglomerative clustering on cosine distance per video gives "Person A/B/C" groups the operator can
merge or split. ArcFace/InsightFace `buffalo_l` is more accurate but non-commercial (flag). Body appearance
(OSNet, MIT, via torchreid) is optional for when the face is invisible.

### 2.4 Later categories
- **Text/screens/documents:** Apple Vision `VNRecognizeTextRequest` (accurate mode, free, ANE) as the default. Alternative: RapidOCR + PaddleOCR PP-OCRv4/v5 det ONNX (Apache-2.0, ~5 MB det). Screens: RF-DETR COCO classes `tv`, `laptop`, `cell phone` (Apache-2.0) plus a quad/rectangle heuristic.
- **Persons/heads fallback when faces are missed:** RF-DETR person (Apache-2.0), or Apple `VNDetectHumanRectanglesRequest` (upper body). Policy option: "redact the upper 30% of every person box with no confirmed face" (recall net for backs of heads, tiny or blurred faces).
- **Audio:** whisper.cpp (MIT. OpenAI weights MIT). `base.en` 142 MB (~10–20× realtime on M1), `large-v3-turbo` 1.6 GB (~2–4× realtime with Metal + Core ML encoder). Word timestamps let the operator search the transcript for names or numbers and add mute/beep ranges with ±150 ms padding. Note: speaker voice is itself biometric. Ask whether the full audio must be dropped or pitch-shifted.

### 2.5 Rendering
**Recommendation: a Python frame pipeline with PyAV (BSD-3) for decode → numpy/OpenCV fill → encode**, not
ffmpeg filter scripts. Reasons: exact per-frame identity (we key on decoded frame index *and* pts),
arbitrary shapes (ellipses, polygons), one code path shared with detection, and easy per-frame verification.
- *ffmpeg-only alternatives:* `drawbox` with per-box `enable='between(n,a,b)'` generates huge filter graphs and cannot interpolate per frame. `sendcmd` can retarget a box per timestamp, but it is time-based (VFR rounding) and fragile. Usable only as an independent cross-check renderer (P9).
- *Raw pipe alternative:* `ffmpeg -f rawvideo | python | ffmpeg` is simple, but **pts are lost across the pipe**, so VFR needs a timestamp side channel (mkv timecodes v2, re-muxed). PyAV avoids this.
- **VFR:** keep the source pts per frame (`frame.pts` → output with the same time_base). No frame is dropped or duplicated. Optional CFR output only if the auditor prefers it (open question).
- **Rotation:** PyAV does *not* autorotate. Read the DISPLAYMATRIX side data, rotate pixels upright **before** detection, so all boxes are in display space. Write upright output with no rotation tag.
- **HDR/10-bit (iPhone HLG / Dolby Vision 8.4):** decode to `yuv420p10le`/`p010` and fill **in YUV** (no RGB round trip, no tone mapping). Encode HEVC Main10 (`hevc_videotoolbox -profile main10` or `libx265`) and re-tag primaries/trc/matrix. Dolby Vision RPU is dropped by re-encoding (accepted). The proxy is SDR tone-mapped 8-bit (zscale/tonemap or `colorspace`).
- **Spatial video / MV-HEVC (iPhone 15 Pro+):** a second eye view exists. Decode both views or output only the base view, and verify that no second layer survives. Treat any extra video stream or layer as a hard stop.
- **Encoder:** `libx264 -crf 16 -preset slow` (GPL) or `libx265 -crf 18` for best quality per bit at ~20–60 fps for 1080p on M1. `h264/hevc_videotoolbox` is ~3–5× faster with lower quality per bit (use `-q:v 65–75` or a high bitrate). Default: VideoToolbox HEVC at a generous bitrate for speed, libx264 as the "archival quality" option. Which encoders exist must be verified in whichever PyAV/ffmpeg build we ship (P2).
- **Audio:** decode and re-encode (AAC 192k or PCM), never copy packets. This permits mute ranges and strips per-packet side data.
- **Irreversibility:** default **solid fill** (opaque, mean-free colour such as black or a fixed grey) over the dilated ellipse/box. Pixelation and Gaussian blur are reversible or attackable: brute-force matching of mosaics (Hill et al. 2016, "On the (in)effectiveness of mosaicing"), CNN de-obfuscation (McPherson et al. 2016, "Defeating Image Obfuscation with Deep Learning"), Depix for pixelated text, and **multi-frame super-resolution** of a moving blurred face across video frames. If a "soft" look is wanted, compute it from a heavily *downsampled* copy (≤4×4 cells per face), add random noise, quantise, **and** lay it over a solid fill so no source high-frequency data survives. Treat it as cosmetic only.
- **Encoder bleed:** lossy coding can smear a few pixels of the neighbourhood into the box edges but cannot reconstruct the hidden content. Fill on the full-resolution decoded frame before encoding. Never use a "redact on the proxy, upscale" shortcut.

### 2.6 Output hygiene
- New container written from scratch. Never `-c copy`, never remux original packets, never copy audio packets.
- `-map 0:v:0 -map 0:a:0? -map_metadata -1 -map_chapters -1 -sn -dn -fflags +bitexact -flags:v +bitexact -flags:a +bitexact`, MP4 `-movflags +faststart`. Do not write `udta`, `meta`, `©xyz` (GPS), `com.apple.quicktime.*` keys, `creation_time`, encoder string, `attached_pic`/thumbnails, or timecode (`tmcd`) tracks. Filenames are also metadata: output names are operator-chosen or hash-based, not the source name.
- **Audit (automatic, blocking):** `ffprobe -show_format -show_streams -show_chapters -show_programs -of json`, allow-listing exactly 1 video + ≤1 audio stream and an empty tag set except a fixed allow-list (`handler_name`, `vendor_id` normalised). `exiftool -a -G1 -s -ee` must report no GPS/Make/Model/Date/Software keys. Optional raw byte scan (`strings`) for the source filename, serial-like strings, and `+xx.xxxx` ISO6709 GPS patterns.
- Also check: frame count and pts list equal to the plan, duration matches, no frames before the first or after the last.

### 2.7 Review web UI
- **Server:** Python stdlib `http.server` is possible, but **FastAPI + uvicorn** (MIT/BSD) gives clean JSON APIs and **HTTP Range** via `FileResponse` (needed for `<video>` seeking). Flask + Werkzeug (BSD-3) is an equal alternative. Bind `127.0.0.1` only. No auth needed on an air-gapped single-user machine, but add a random per-launch token in the URL to block other local pages.
- **Frontend:** vanilla ES modules + plain CSS served from `ui/`. No npm, no CDN, no build step. Any small library (e.g. none planned) is vendored as a file.
- **Frame accuracy recipe:** render a **proxy** per source with **exactly one proxy frame per source frame** (same order), stamped CFR (`pts = n / F`, F = nominal rate). Use H.264 8-bit, ≤1280 px, short GOP (`-g 12`, no B-frames: `-bf 0`) for quick seeks. The UI addresses everything by frame index `n`. Seek with `video.currentTime = (n + 0.5) / F`. Read the presented frame with `requestVideoFrameCallback` → `metadata.mediaTime`, n = `floor(mediaTime·F + 1e-3)`. Draw boxes on an absolutely positioned `<canvas>` or SVG overlay scaled from source → proxy coordinates. Because the proxy is CFR and index-aligned, VFR and B-frame reordering in the source no longer matter. The source ↔ index map lives in our DB.
- **Pitfalls:** Safari and Chrome may report `currentTime` off by up to half a frame, and B-frames + long GOPs make seeks slow and inexact (hence `-bf 0 -g 12`). Edit lists and negative start pts shift frame 0 (normalise in the proxy). Mid-stream VFR in the source breaks any time-based mapping, hence the index-based one.
- **WebCodecs alternative:** `VideoDecoder` over an MP4 demuxed in JS (needs vendoring mp4box.js, BSD-3) gives true per-frame decode. More work. Keep in reserve for a "frame-step exact" mode. Also offer a "render actual redacted frame n" server endpoint (PNG) as ground truth for preview.
- **Preview of the final result:** render a low-res redacted preview with the *same* renderer code path as the final output.

### 2.8 Packaging for folder-copy deployment
- **Python:** `uv` (Apache-2.0/MIT, ~35 MB) with `uv python install 3.12` fetches **python-build-standalone** (PSF + MPL deps, ~60–80 MB unpacked). Then `uv venv --relocatable` and `uv pip install --no-index --find-links vendor/wheels` for offline reinstall. Alternative: ship the unpacked standalone interpreter with `site-packages` directly (no venv) and launch via `vendor/python/bin/python3 -I app/main.py`.
- **ffmpeg:** a static arm64 build with VideoToolbox (e.g. osxexperts.net, Martin Riedl's build server, or evermeet.cx, the long-standing static macOS build source. Verify the arm64 + VideoToolbox + libx264/libx265 flags). GPL-licensed when built with x264/x265 (free to use; source offer obligations if redistributed outside the team). Alternatively rely on PyAV's bundled LGPL libav* for decode, plus VideoToolbox encode, and skip the CLI except for audit (ffprobe).
- **Models** in `models/` with SHA-256 manifest checked at start-up.
- **Gatekeeper/quarantine:** files copied with `cp`/Finder from a local USB stick normally get **no** `com.apple.quarantine` xattr. It *is* applied if the bundle was downloaded by a browser or AirDropped, and it propagates on unzip. Fix without root: `xattr -dr com.apple.quarantine <app>` (own files). All arm64 Mach-O code must carry at least an **ad-hoc signature**. python-build-standalone, wheels and static ffmpeg are already signed. Re-sign with `codesign -s - -f` if we patch any binary (e.g. `install_name_tool`).
- **USB filesystem:** exFAT/FAT32 **has no symlinks and no Unix permissions**. python-build-standalone and venvs use symlinks, and xattrs become `._*` AppleDouble files. Ship the app as **one `.tar.zst` or a read-only `.dmg`** (hdiutil, no root) on the stick and extract on the target, or format the stick APFS/HFS+.
- **Target arch:** assume arm64 macOS ≥ 13 (Core ML EP and Vision revisions). Intel Macs would need a second wheel set plus an x86_64 ffmpeg. State it as unsupported unless the owner says otherwise.
- **Size budget:** Python ~80 MB + wheels (onnxruntime ~40 MB, opencv ~60 MB, numpy/av/fastapi ~80 MB) + ffmpeg ~60 MB + models ~50–150 MB (+1.6 GB if whisper large) ≈ **0.4 GB core**.

### 2.9 Self-validation and recall measurement
1. **Different-family re-detection on output:** run detectors *not used for planning*, or the same ones at a more sensitive threshold and with heavier tiling, over the rendered output (e.g. plan with YuNet+Vision, validate with SCRFD/RetinaFace if approved, else Vision at a low threshold + RF-DETR person/head + Vision text). Any detection that is not ≥90% inside a redaction region → **frame flagged, export blocked** until the operator signs off.
2. **Coverage check:** decode the output and, for every plan box, assert the fill pixels match the expected solid colour within codec tolerance (e.g. ≥98% of pixels within ΔY≤6). This proves the renderer actually painted every frame. Index by frame count + pts.
3. **Pixel-diff outside the mask:** compare output vs. the original decoded at the same frame. Outside the dilated masks, the difference should match codec noise (PSNR > 40 dB vs. a control re-encode). Large diffs indicate frame misalignment (off-by-one = leak risk).
4. **Metadata audit** (2.6), and **stream audit:** 1 video + ≤1 audio, no extra layers or views.
5. **Report artefact:** a JSON/HTML report per file (detector versions, thresholds, frames flagged, operator overrides, hashes) for the auditor.

Datasets (for offline recall tests. All licenses must be checked before use and kept out of git, since `samples/` is ignored):
| Dataset | Content | License | Size |
|---|---|---|---|
| WIDER FACE (val) | 3.2k images, tiny/occluded/profile faces | Non-commercial research | ~350 MB val |
| DARK FACE / ExDark | Low-light faces/objects | Research only | ~1–5 GB |
| UFDD | Faces under rain/snow/haze/blur | Research only | ~1 GB |
| MOT17 / MOT20 | Pedestrian tracking video with GT | CC BY-NC-SA 3.0 | ~5 GB |
| CCPD (2019/2020) | 300k Chinese plates, varied conditions | MIT (repo). Images: check | ~12 GB (use a subset) |
| UFPR-ALPR / RodoSol-ALPR | Brazilian plates in video frames | Request form, academic only | ~2–4 GB |
| Open Images V7, "Vehicle registration plate" + "Human face" | Diverse plates/faces | Annotations CC BY 4.0, images CC BY 2.0 (mostly) | Pick-and-download a subset |
| **Own clips** (owner-recorded, consenting people) | Representative of real inputs, labelled with our own UI | Ours | — |
No public *redaction-specific* video benchmark with frame-level "must-redact" GT is known. Build a small internal set
of ~20 representative clips labelled in our own UI. This is the real acceptance test, with frame-level recall as the KPI.

## 3. Proposed default stack

| Layer | Choice |
|---|---|
| Runtime | Python 3.12 (python-build-standalone via uv), relocatable venv in `vendor/` |
| Decode/encode | PyAV (bundled FFmpeg libs). Static `ffmpeg`/`ffprobe` CLI for proxies and audits |
| Face detection | YuNet (OpenCV DNN) ∪ Apple Vision face rects. Multi-scale + tiles. Low thresholds |
| Plate detection | open-image-models YOLOv9-t-640 (ONNX Runtime + CoreML EP), within vehicle ROIs + full frame |
| Vision bridge | Small Swift CLI `vtool` (swiftc, no Xcode project) reading frames (PNG/raw via stdin) → JSON. Alternative: pyobjc |
| Tracking | ByteTrack (vendored, MIT) + bidirectional union + interpolation + padding + dilation |
| Grouping | SFace embeddings + agglomerative clustering → "persons" |
| Manual propagation | Apple VNTrackObjectRequest, CSRT fallback. SAM2.1-tiny Core ML as a later upgrade |
| Data store | One SQLite file per project (tracks, boxes per frame, decisions, audit log) + JSON export |
| Renderer | PyAV decode → numpy solid-fill ellipse/box (YUV domain) → HEVC VideoToolbox or libx264. Audio re-encoded AAC |
| UI | FastAPI + uvicorn on 127.0.0.1. Vanilla JS + `<video>` CFR proxy + canvas overlay + rVFC |
| Validation | Output re-detection + fill coverage + pixel diff + ffprobe/exiftool audit, blocking export |
| CLI | `redact ingest/detect/track/review/render/verify` (one script per stage, idempotent, resumable) |

## 4. Install list (nothing installed yet)

| Name | Source | License | ~Size | Install method |
|---|---|---|---|---|
| uv | github.com/astral-sh/uv releases | Apache-2.0 / MIT | 35 MB | Binary into `vendor/bin` |
| Python 3.12 (python-build-standalone) | github.com/astral-sh/python-build-standalone (via `uv python install`) | PSF (+ bundled OpenSSL Apache-2, etc.) | 80 MB | uv, into `vendor/python` |
| numpy | PyPI | BSD-3 | 20 MB | pip wheel |
| opencv-contrib-python-headless | PyPI | Apache-2.0 (bundles FFmpeg LGPL) | 60 MB | pip wheel |
| onnxruntime (CoreML EP included in macOS arm64 wheel) | PyPI | MIT | 40 MB | pip wheel |
| av (PyAV) | PyPI | BSD-3 (bundles FFmpeg, LGPL/GPL per build: verify) | 40 MB | pip wheel |
| fastapi, uvicorn, starlette, pydantic | PyPI | MIT / BSD-3 | 15 MB | pip wheel |
| open-image-models (or just its ONNX file) | PyPI / GitHub ankandrew | MIT (weights: verify) | 10 MB | pip / download |
| supervision (optional, ByteTrack impl.) | PyPI | MIT | 5 MB | pip, or vendor the ~300 lines |
| scikit-learn or scipy (clustering, Hungarian) | PyPI | BSD-3 | 40 MB | pip wheel |
| pyobjc-framework-Vision (alternative to the Swift CLI) | PyPI | MIT | 10 MB | pip wheel |
| ffmpeg + ffprobe static arm64 (with videotoolbox, libx264, libx265, zimg) | osxexperts.net / Martin Riedl / evermeet.cx | GPL-3 (with x264/x265) | 60–80 MB | Download into `vendor/bin`, verify sha256 + `codesign -v` |
| YuNet `face_detection_yunet_2023mar.onnx` | github.com/opencv/opencv_zoo | MIT | 0.2 MB | Download into `models/` |
| SFace `face_recognition_sface_2021dec.onnx` | opencv_zoo | Apache-2.0 | 37 MB | Download |
| YOLOv9-t-640 plate ONNX | open-image-models releases | MIT (verify) | 8 MB | Download |
| RF-DETR nano/small COCO ONNX (person/vehicle/screens) | Roboflow / open-image-models | Apache-2.0 | 30–120 MB | Download (phase 2) |
| *Optional:* SAM 2.1 tiny Core ML | huggingface.co/apple/coreml-sam2.1-tiny | Apache-2.0 | 80 MB | Download (phase 2) |
| *Optional:* whisper.cpp + ggml `base.en` / `large-v3-turbo` | github.com/ggml-org/whisper.cpp, HF ggerganov/whisper.cpp | MIT / MIT | 5 MB + 142 MB / 1.6 GB | Build with cmake (present) or release binary (phase 3) |
| *Optional, needs owner approval:* SCRFD / InsightFace buffalo_l | github.com/deepinsight/insightface | **Weights non-commercial research only** | 17–300 MB | Download |
| *Optional:* RapidOCR + PP-OCR det ONNX | PyPI rapidocr-onnxruntime | Apache-2.0 | 15 MB | pip (phase 3) |
| Already present: exiftool 13.50, Xcode/Swift 6.4.2, cmake 4.4, sqlite | Homebrew/system | Perl Artistic/GPL, Apple, BSD | — | — |
Explicitly **avoid**: Ultralytics YOLO (AGPL-3.0), boxmot (AGPL-3.0), any CDN-loaded JS.

## 5. Prototype experiments (de-risk before building)

| # | Question | Method | Success criterion |
|---|---|---|---|
| P1 | Which face detector combination maximises recall on *our* footage? | 3–5 representative clips, hand-label faces every 10th frame. Run YuNet, Vision, YuNet∪Vision (± tiling, ± SCRFD) | Union+tiling ≥99% frame-level face recall at ≤1 false positive/frame. Report per-detector misses (profile, small, dark) |
| P2 | Does the PyAV wheel decode iPhone HEVC/HDR/rotated/VFR and encode with VideoToolbox / libx264? | List `av.codecs_available`. Round-trip 4 test files and compare frame count + pts lists vs ffprobe | Bit-identical pts lists, frame counts match, correct orientation, HDR tags preserved |
| P3 | End-to-end throughput on M1 for 1080p30 and 4K30 | Time decode → detect (all models) → render per minute of video | Detect ≤3× realtime at 1080p, render ≤1× realtime (otherwise add frame-skip + interpolation, with Vision at every frame) |
| P4 | Is index-based proxy seeking frame-exact in Safari and Chrome? | Proxy with burnt-in frame numbers. The UI steps ±1 and jumps to random n, and reads the overlay digit | 100% of 500 random seeks show the expected frame number in both browsers |
| P5 | Do bidirectional tracking + padding + dilation close all gaps? | On the P1 GT, compute leaked frames = GT face pixels not covered by the plan | 0 leaked frames on the test set. Over-redaction area reported |
| P6 | Plate detector quality and weight provenance | Run YOLOv9-t-640 on Open Images plate subset + own clips. Confirm the weight license with the upstream author | ≥95% plate recall at plate width ≥20 px. License confirmed in writing |
| P7 | Is the Swift Vision CLI fast enough and easy to bundle? | 50-line `swiftc` tool reading raw BGRA frames from stdin and emitting JSON | ≥30 fps at 1080p on the Neural Engine. Single binary runs from a copied folder |
| P8 | Is the output metadata-clean? | Render iPhone, Android, GoPro, DJI samples (with GPS). Run the audit scripts | exiftool/ffprobe show no GPS/make/model/date/thumbnail/chapters/timecode/data streams |
| P9 | Independent verification catches deliberate errors | Inject faults (shift plan by 1 frame, drop one box, skip padding) and run the verify step | Every injected fault flagged |
| P10 | Folder-copy deployment works | Build the bundle, put it on exFAT stick as .tar.zst and as .dmg, extract as another user, airplane mode | App starts, detects, renders with no network, no Gatekeeper prompt (or one documented `xattr` step) |
| P11 | Manual-region propagation quality | Operator draws on 1 frame. Compare VNTrackObject vs CSRT vs SAM2-tiny over 10 s | Drift < 10% box size, or flagged. SAM2 ≥3 fps at 720p |
| P12 | Fill irreversibility | Apply the cosmetic "pixel" mode and try a simple brute-force/SR attack (match against a candidate face set) | Solid fill: impossible by construction. Cosmetic mode documented as non-default |

## 6. Open questions for the project owner

1. **Licensing:** is the tool and its output strictly non-commercial or internal? If so, may we use non-commercial weights (SCRFD/InsightFace, RetinaFace-WIDER) to raise recall, or as the independent validator? GPL ffmpeg (x264/x265) is OK internally. Is it OK if the folder is ever handed to third parties?
2. **Homebrew:** `/opt/homebrew` belongs to another macOS user (`rick`), so this account cannot `brew install`. Confirm the project-local `vendor/` approach (recommended), or have the owner install ffmpeg/uv via brew.
3. **Disk:** only ~19 GB free. Can we work directly off the USB stick or an external SSD, and what is the typical input volume (minutes, resolution, 4K/HDR share) per batch?
4. **Redaction style** the auditor expects: solid black box, ellipse, a specific colour? Is blur or pixelation acceptable at all? (Recommendation: solid fill only.)
5. **Output format:** must it match the input codec/container/resolution/frame rate? Is VFR → CFR conversion acceptable? Is HDR → SDR acceptable? Must audio be kept (and voices altered)?
6. **Scope of "sensitive":** faces only of bystanders, or everyone? Children? Tattoos, name badges, house numbers, screens, documents? This sets phase-2 priorities.
7. **Source devices:** iPhone (HEVC/HDR/spatial), Android, dashcam, body-cam, CCTV (interlaced, odd containers)? Sample files for P1–P3 are needed.
8. **Target machines:** always Apple Silicon macOS ≥13? Will the operator have admin rights? Which browser (Safari only?)
9. **Audit trail:** what does the independent pipeline want from us: plan JSON, per-frame masks, logs, operator identity?
10. **Throughput target:** hours of video per day, and the acceptable turnaround (decides frame-skip vs. full per-frame detection).
