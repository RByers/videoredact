# Architecture: offline video redaction tool (v1 demo)

Status: owner-confirmed design, 2026-11-21 (M0). Requirements: `REQUIREMENTS.md` (R-xx, T-xx). Validation:
`VALIDATION_PLAN.md` (V-x). Frozen interfaces: `CONTRACTS.md` (§ references "C§x"). Evidence keys as in REQUIREMENTS.md
(MF, TO, SV, ML, PDT, PRV, PUI, PRC). **[M]** measured, **[A]** assumed.

> **NON-COMMERCIAL DEMO.** The default face detector (InsightFace SCRFD-10G weights) is licensed for non-commercial
> research use only, and several models were trained on non-commercial datasets. The bundle ships GPL-3.0 ffmpeg.
> All licences: `licenses.json` (shown in `docs/LICENSES.md` and in the web app's Licences page).

## 1. Principles
1. **Fail closed.** Leaks are failures; over-redaction is a cost. Uncertain cases are redacted *and* queued for review.
2. **Frame index is the identity.** Everything is keyed by decoded-frame index `n` and display-space source pixels.
3. **One library, two front ends.** The web app and the CLI call the same stage functions through `pipeline.run_stage`.
4. **Stages are files.** Each stage reads/writes documents in the job directory atomically; idempotent, resumable.
5. **One paint function, one materialisation rule** (`common.paint`, `common.plan`) used by render, verify-reference
   and the exact preview; the UI mirrors the rule in JS against golden vectors.
6. **Machine output is immutable; the operator edits the plan** through an undoable op log.

## 2. Owner decisions (2026-11-21)
| # | Decision | Where |
|---|---|---|
| 1 | Whole pipeline runnable and manageable from the web app and the CLI: batch from a thumb drive, unattended overnight run (ingest → motion → detect → track → draft plan), morning review → render → verify → export to the stick. Persistent queue, background worker, progress, resume after crash, cancel/retry, per-stage logs | §3-§5 |
| 2 | Settings screen predicts processing time and finish clock time for the chosen files + settings; live ETA while running | §15 |
| 3 | Scale target ~10 min of video per night; detector backends pluggable for heavier hardware later (not built) | §7, §15 |
| 4 | Non-commercial licences accepted (demo is NON-COMMERCIAL ONLY); GPL fine (code public). One `licenses.json` → README table + web Licences page | §17 |
| 5 | SCRFD-10G is the default face detector, RTMO head boxes as face recall fallback; YuNet is the independent post-render checker (old D13 resolved). Default scope = faces only. Plates (existing ONNX) and text/documents (Apple Vision) optional, marked experimental; screens = manual region only | §7 |
| 6 | Region brush / manual regions + motion tracking: precomputed global scene motion ("follow scene") and an on-demand object tracker ("follow object") | §9 |
| 7 | Default style: pixelation, 32×32 px blocks, block mean of the source over the dilated region (verify checks it); solid black selectable | §11 |
| 8 | Use the M1 GPU/Neural Engine (CoreML EP, VideoToolbox); throughput experiment P13 is part of WS-DETECT | §7, §13 |
| 9 | Audio included by default (re-encoded, never stream-copied); per video drop / mute ranges | §12 |
| 10 | All other recommended defaults accepted (default-on redaction, MP4 H.264/HEVC, working copy on internal disk, FileVault + per-job Chrome profile hygiene, no video or other huge files in git) | throughout |
| 11 | Batch switches `detect.enabled` and `motion.enabled`. Both off = ingest builds proxy + frame map only, job goes straight to review (fully manual flow). Skipped stages are `skipped`, never `failed`; ETA cost ~0 | §5, §9 |
| 12 | Manual regions are keyframed tracks (position + size keyframes, linear between, explicit start/end) = operator motion paths, usable without motion data; follow mode `none` / `scene` (only with motion data) / `object`; operator keyframes always win | §9 |

## 3. Operator workflow
1. **Evening.** Insert the stick, `bin/redact serve` (or the desktop launcher) opens Chrome on `127.0.0.1`. *Setup*
   screen: pick the volume, tick files (ffprobe summary per file), choose preset (fast / balanced / thorough), face
   threshold, classes (faces; plates, text experimental), detect/motion switches, style, audio default. The screen
   shows predicted time per file, total, and **expected finish time**; the operator trims files or changes the preset
   to fit the night. *Start batch*.
2. **Night.** The worker copies each file to the internal disk (hash, index, proxy), then motion, detect, track,
   draft plan, job after job, unattended. A crash or reboot resumes where it stopped (`serve` restarts the worker).
3. **Morning.** *Queue* screen shows each job's status, logs, actual vs predicted time. *Review* each video: risk-ranked
   items, miss hunting, manual regions with follow modes, audio decision; *Render* → *Verify* (priority jobs on the same
   queue, minutes per clip) → *Export* back to the stick (gated). CLI equivalents: `redact run|ingest|...|export`.

## 4. Components and processes
```
 browser (vanilla ES modules, no CDN) ──HTTP/SSE──> server (FastAPI, 127.0.0.1, token)  ──spawns──> worker process
        setup / queue / review / licences           REST (C§9), preview PNG, follow-*         run_stage loop over the
                                                     ETA service, volume discovery             job.json queue (C§3)
 CLI (python -m videoredact ...) ──────────────────> pipeline.run_stage ───> stage packages (ingest, motion, detect,
                                                                              track, render, verify, export)
 all of them ──> common/ (paths, jobs, plan, paint, video, eta, presets, log) + contracts/ (pydantic documents)
```
- **Worker**: one process (GPU/ANE contention makes parallel stages pointless at this scale); picks the highest
  priority runnable queued stage; interactive stages (render/verify/export) have priority 10 so morning work jumps
  ahead of leftover overnight work. Heartbeat in `worker.json`; the server restarts a dead worker.
- **Server**: never runs long stages in the HTTP process; short interactive calls only (preview frame ≤ 0.3 s,
  follow-scene instant, follow-object ≤ ~10 s in a thread pool). SSE pushes progress/job/batch events (C§9).
- Package map: `videoredact/{contracts,common}` (M0, frozen), `ingest render verify export` (WS-RENDER),
  `motion detect track bench` (WS-DETECT), `pipeline server` (WS-SERVER), `web/static` (WS-WEB), `cli.py`, `bin/redact`.

## 5. Jobs, batches and the state machine (C§2-§3)
- Work root `~/RedactWork` (internal disk; Spotlight + Time Machine excluded). One directory per source file
  (`jobs/j_<10 hex>`; no source names in paths); one JSON per batch. The queue is the set of `queued` stages in
  all `job.json` files; claiming happens under a file lock, so the CLI and the server never double-run a stage.
- Stage states `pending → queued → running → done | failed | cancelled`, `skipped` (decision 11), `done → stale`
  when inputs change (re-run upstream, or plan edits for render/verify/export). Job status is derived
  (`queued, processing, review, rendering, verified, exported, failed, cancelled`).
- **Resumability**: outputs appear only by atomic rename; on start the worker re-queues stages whose process died;
  detect checkpoints per chunk so a 3-hour detect resumes, not restarts. Cancel = flag file seen within 1 s.
  Retry re-queues the failed stage and its downstream. Per-stage logs `logs/<stage>.log`; hash-chained `audit.jsonl`.
- **Detect/motion switches**: `detect` off ⇒ `detect`, `track` skipped and the plan stage writes an empty plan;
  `motion` off ⇒ `motion` skipped (no follow-scene, no global-motion margin, tracker without cut information, which
  adds a P1 review item). Both off ⇒ ingest + empty plan ⇒ review (manual flow demo).

## 6. Frame identity and coordinates (C§4)
`n` = 0-based PyAV decode order of video stream 0 (**[M]** equals ffmpeg CLI passthrough on all PRV inputs incl. VFR,
B-frames, start offsets). `index.json` holds pts per frame, keyframes, rational fps, display size (rotation applied,
SAR corrected), colour/HDR flags. Every decoding stage asserts the frame count (exit 5 on mismatch). Proxy: CFR,
1 proxy frame per source frame, ≤ 1080p, H.264 `-g 12 -bf 0`, rotation baked; the UI seeks to `(n + 0.5)/F` and
reads `n = round(mediaTime·F)` (PUI **[M]** 0 mismatches).

## 7. Detection
**Profile (default, NON-COMMERCIAL):** SCRFD-10G (CoreML EP, Neural Engine) multi-scale for faces (PRC **[M]** WIDER subset: 95.0 %
recall ≥ 10 px at 3.3 % non-face area; with RTMO heads 95.6 % / 7.3 %), RTMO-m pose → keypoint head boxes as the
faces class's recall fallback (backs of heads, profiles, looking down; ≥ 64 px 97.6 → 99.9 %). Candidates ≥ 0.1 are
stored for the "possible face" layer; apply threshold 0.5 (settings). Presets (`common.presets.PRESETS`; s/frame
1080p measured end to end on a 1080p clip **[M]**, SCRFD on the ANE and RTMO on the GPU concurrently):
| Preset | Faces (SCRFD) | Head fallback (RTMO) | ≈ s/frame 1080p | 10 min 1080p30 |
|---|---|---|---|---|
| fast | full every frame, 640 tiles every 3rd | off (optional) | 0.03 | ~0.1 h |
| balanced (default) | full every frame, tiles every 2nd | on: full every 2nd, tiles every 6th | 0.14 | ~0.7 h |
| thorough | full + tiles every frame, 2x-upscaled 320 tiles every 4th | on: full every frame, tiles every 3rd | 0.22 | ~1.1 h |
At shot cuts (+2 frames) and frames with global motion above the preset limit, every enabled pass runs.
**Head fallback under "faces"**: on by default in balanced and thorough, off in fast (settings may force it).
**Optional classes (experimental, off by default):** plates = YOLOv9-t plate ONNX (re-exported without built-in NMS
for CoreML, PDT/PRC **[M]**; recall unmeasured); text/documents = Apple Vision text rectangles (macOS built-in,
pyobjc); screens/monitors = manual region only (no cheap detector).
**Backends are pluggable**: an adapter = id, model file + sha256 (`presets.MODELS`, checked at load), provider,
`detect(bgr) → boxes`; detections are stored per detector id (C§5.6), so a heavier backend later is a new adapter
plus a preset. **Validator** (verify only): YuNet 2023mar multi-scale at 0.2 — a different model family from the
pipeline (old D13 resolved: independent checker). Advisory only: its uncovered faces are reported, never blocking,
because the operator decides which faces to redact.
**Accelerators (decision 8):** ONNX models on the CoreML EP (`MLComputeUnits=ALL`: GPU + ANE), the verify validator
(YuNet) too, VideoToolbox decode where it helps and VT encode for proxy/render. The CoreML EP only takes a graph
whole when its shapes are static: SCRFD's input is fixed to 1x3x640x640 at load (all nodes in one CoreML partition,
~21 ms per tile on the GPU vs ~59 ms with dynamic H/W); RTMO is split after its last Conv into a static backbone on CoreML and
its dynamic TopK/NMS/keypoint tail on the CPU (~53 ms vs ~220 ms, and no CoreML crash on frames without people);
plates are cut before NMS. Detections are unchanged (balanced on two clips: every box matched, same scores).
**SCRFD on the Neural Engine:** compiled in the CoreML *NeuralNetwork* format (`ModelFormat=NeuralNetwork`,
`MLComputeUnits=ALL`) CoreML runs SCRFD on the ANE in fp16. Its three ResNet-D shortcut AveragePools have
`ceil_mode=1`, which that format rejects (the graph then splits into 4 partitions with CPU hops: ~11 ms per tile, and
erratic with 2 lanes, 60-185 ms stalls); on the static 640 input every pooled map has even H/W, so they are set to
`ceil_mode=0` at load (bit-identical on the CPU EP) and all 137 nodes run in one ANE partition: ~6 ms per call, 2
lanes ~4 ms per tile of throughput (with pre/post-processing 5.7 vs 18-21 ms on the GPU, MLProgram). MLProgram with
CPU+ANE compute units is the slow ANE path (2-6x slower); a mixed ANE+GPU lane pool is worse than 2 ANE lanes (the GPU
lane holds tiles back). The ANE also frees the GPU for RTMO. Accuracy: scores within ~0.003 of CPU on random input
(p99 0.01-0.02 on real clips); WIDER subset (500 images, product adapter full+tiles+up2, redaction criterion) recall
identical within noise (≥ 0.3: 89.08 % GPU vs 89.08 % ANE, with RTMO heads 91.23 vs 91.27; 3 faces hit only on the
GPU, 3 only on the ANE); clip boxes ≥ 0.5: 928 vs 927 (balanced 1080p), 1535 vs 1534 (720p crowd). The differences
are threshold crossers and merge order flips (`boxes.merge_dets` anchors on the top score, so a 0.001 change can swap
which box absorbs its neighbours). If the ANE session fails, SCRFD falls back to the GPU (MLProgram), then to the CPU;
`VIDEOREDACT_SCRFD_ACCEL=gpu` forces the GPU path; detect/meta.json `stats.accel` records which ran. Edited models
are written to `<work>/cache/coreml/models/` so the CoreML compile cache applies (the edits live in
`common/onnx_edit.py`, shared by detect and verify). YuNet (verify) gets the same treatment in its own wrapper
(`verify/redetect.py`, no detect import): stale output shapes dropped, input fixed per call shape (full frame
1x3xHxW padded to 32, and all tiles of a frame as one batch Bx3x640x640), 106/106 nodes in one CoreML partition
(1080p frame: full pass ~9 ms, 8 tiles ~30 ms batched vs ~57 ms per frame with cv2 on the CPU); post-processing
reproduces OpenCV's FaceDetectorYN, each new session is cross-checked once against the CPU EP, and any failure falls
back to cv2 on the CPU. Re-detections are unchanged (7 renders, 9521 detections: all matched within 0.01 px/score,
identical reports). P13 (in WS-DETECT, judged by
thorough-as-reference, V-A): CPU/CoreML concurrency, batched tiles, RTMO full-frame vs tiles, static-camera tile skip.
**Detect loop:** a decode thread (PyAV, software decode) feeds frames; each detector has its own worker thread and
TileCache, so SCRFD and RTMO of a frame run concurrently and either may run up to 4 frames ahead of the other.
Results are written and checkpointed strictly in frame order (a cancel first finishes the frames already
submitted), so outputs, resume and cancel are unchanged (byte-identical detections). 1080p ms/frame: balanced
379 → 333, thorough 759 → 703, 720p balanced 233 → 198, fast unchanged (one detector), all with SCRFD on the GPU.
With SCRFD on the ANE the two detectors no longer share an accelerator: 1080p fast 81 → 26, balanced 326 → 137,
thorough 680 → 220, 720p balanced 196 → 90, thorough 386 → 164 ms/frame. RTMO (GPU) is now the longer detector of a
frame, so a third SCRFD lane (or a single one, balanced) changes nothing measurable; 2 lanes stay for fast. Decode is not on the critical
path (the loop waits < 1 ms/frame for frames; software decode + BGR conversion ~4 ms/frame at 1080p, ~50 at 4K VP9,
in its own thread). VideoToolbox decode via PyAV `hwaccel` works here (H.264, VP9 incl. 10-bit 4K; same frame set,
identical BGR on sampled frames) but is not used by detect because it buys nothing there.

## 8. Tracking and the leak-prevention chain
Tracker = PDT Q3 ByteTrack-style port **[M]**: split 0.6/0.3, Hungarian IoU on 1.6× CV predictions, low-score second
association, **no confirmation**, max age 1 s, duplicate merge, fragment link + gap fill ≤ 1.5 s (longer: bridged,
flagged `long_gap`), explicit pad keys 0.5 s; never links or interpolates across a shot cut. Det keys are compacted
for easy path editing: a detection is dropped when the line between the kept keys cuts into it by at most half the
class's render buffer (it may overshoot by up to a full buffer), and while the segment's motion margin stays within one
buffer; across detector-cadence gaps up to `long_gap` (`tracker.compact`, `key_buffer` 0.5). Last, overlapping
face/head objects are deduplicated: one that overlaps a more reliable object (IoS >= 0.5, sizes within 3x) on >= 60 %
of its frames (`Settings.merge_overlap`) is merged into it as a box union, so one person is one object. Merge guards
(head absorption and dedup): two objects clearly apart (IoS < 0.1) for > 0.5 s while both are detected are never
merged (a tracker identity switch), and a pad guess is never unioned with the other object's detections.
Head absorption and dedup build the union from every detection of both objects and compact it again.
| Link | Mechanism | Evidence |
|---|---|---|
| L1 | Multi-scale + low thresholds; candidates ≥ 0.1 kept for review | PRC **[M]** |
| L2 | Every detection ≥ threshold belongs to a redacted object (no confirmation) | PDT Q3 **[M]** 0 uncovered frames |
| L3 | Gap fill + fragment link + pad + dilation (25 %, +15 % up) + motion margin on non-measured frames | PDT Q3 **[M]**; margin **[A]** |
| L4 | RTMO head boxes; person-level head toggle | PRC **[M]** |
| L5 | Min margin 8 px, even-rounded boxes (chroma), fill before encode | PRV §6 **[M]** |
| L6 | Operator review queue + miss hunting + manual regions | **[A]**, V-H |
| L7 | Verify on every render, incl. YuNet re-detection on the output | PRV §7 **[M]** |
| L8 | Export gate | R-15 |
Materialisation (dilation, motion margin `mm`, even rounding, clipping) is normative in C§5.2.

## 9. Motion analysis, manual regions and follow modes (decisions 6, 11, 12)
**Global scene motion (stage `motion`, WS-DETECT):** one decode pass at ¼ scale: Shi-Tomasi corners + pyramidal LK
to the next frame, `estimateAffinePartial2D` with RANSAC (ECC fallback on low-texture frames), confidence = inlier
ratio, `mag` = median point displacement, shot cuts by histogram distance. Stored per frame as affine n−1 → n in full-
resolution display pixels (`motion.json`, C§5.5); ~2-4 ms/frame **[A]**. Uses: cuts for tracking/cadence, `mag`
for the motion margin, global motion for follow-scene regions.
**Manual regions are keyframed tracks**: region brush `B` draws a box at frame n with a start/end frame (default: the
shot); placing the box on other frames adds operator keyframes (a motion path; linear between keys). Follow mode:
- `none`: keyframes only (static region = one keyframe over a span). Works with no motion data.
- `scene`: the box rides the precomputed camera motion between and around keyframes: between keys a and b the
  box is the blend `fa + t·(fb − fa)` of key a carried forward and key b carried backward through the composed
  affines, so both keyframes are met exactly ("operator keyframes always win"); before the first / after the last
  key it is carried from the nearest key. Never across a cut or an unreliable frame (falls back to `none`). Instant:
  computed at materialisation from cumulative transforms; no stored propagation. Offered only when motion exists.
- `object`: the server runs OpenCV CSRT (optical-flow fallback) from the drawn frame forward and backward until
  lost, a cut, 10 s or the clip end; the result is stored as ordinary editable keys (`prop`) with lost markers;
  operator corrections are `manual` keys. Works without motion data.
Render, verify and the server preview compute boxes with the same `common.plan` function; the UI uses its golden-
tested JS mirror (it fetches `motion.json` incl. transforms).

## 10. Review UI (R-09, R-10)
Screens: setup, queue, review, licences (C§10). Review is ported from `prototypes/review_ui` (PUI **[M]**
frame-accurate): proxy player with DOM overlay, timeline with spans/keys/cuts, object list, risk-ranked items:
| Prio | Items | Action |
|---|---|---|
| P0 blocking | verify failures (deterministic checks only; validator hits on the final render are informational, never P0 — unredacted faces are an operator choice) | fix the plan / re-render |
| P1 must-visit | `track_lost`, `long_gap`, edge-of-frame span ends, manual/follow-object regions, `no_cut_info`, audio | accept / fix / continue tracking |
| P2 miss-hunt | possible-face layer (0.1-0.3) not covered; coverage drops; scan view | `R` redact, `Enter` dismiss |
| P3 optional | heads without face track, short low-score tracks, plate/text false positives | bulk off only via thumbnail sheet |
Keys: `J/K` next/prev item, `Enter` accept, `D` toggle, `R` redact-this, `B` region, `T` follow object, `[ ]` trim
span, `, .` prev/next key, `Space` play, `←/→` (Shift ±10), `Z`/`Shift+Z` undo/redo. Edits are ops (C§5.4); every op
autosaves, bumps `rev`, is undoable and audited. Exact preview: server PNG from the render paint path.

## 11. Redaction styles (decision 7)
Default **pixelate**: boxes split into ≈ 32×32 px cells (`nx = max(1, round(w/32))`), each cell = the rounded mean of
the source pixels in that cell over the dilated region; chroma likewise (C§5.3). Small boxes (< ~48 px) become one
flat cell. **Solid** black (Y 16/0, UV 128) selectable per job/object; solid wins overlaps. Blur not offered.
Verify recomputes each cell's expected value from the source with the same function and checks flatness and value.

## 12. Audio (decision 9)
Default **keep**: decoded and re-encoded to AAC (never packet copy, PRV §4 **[M]**), same layout. Per video in the
plan: `drop`, or keep with mute ranges (samples zeroed, ±150 ms pad; **[M]** RMS 0). A P1 "audio" review item
reminds the operator that audio passes through by default.

## 13. Renderer (R-13, R-14; from PRV renderer A)
PyAV decode → frame n → 4:2:0 planes (8-bit `yuv420p`, 10-bit `p010le`) → rotate (np.rot90; flips = exit 4) → paint
→ encode with source pts/time base (exact VFR, start offset kept **[M]**). Encoders: SDR `h264_videotoolbox`, HDR
`hevc_videotoolbox` Main10 `hvc1`; `archival` quality = libx264 crf 18 / libx265. VT ≈ 154 fps 1080p **[M]**. Hygiene:
new MP4, streams added before first mux, `+bitexact`, `+faststart`, no metadata/chapters, colour tags copied, SEI
stripped (HDR10 static metadata WARN until selective SEI handling, PRV §9.1). Interlaced frame pictures → `bwdif`;
field-coded → exit 4.

## 14. Verify and export gate (R-15)
`verify` must not import `render` (import test); source frames via the ffmpeg CLI, output via PyAV. Checks: frame
count + pts; per-box coverage (solid flat / pixelate cells = source block means within codec tolerance, 4 px ring);
outside-box fidelity (luma PSNR ≥ 28 dB); container whitelist, exiftool forbidden keys, zero dates, raw byte scan for
source tag values, name, GPS, encoder strings; audio per decision; re-detection with YuNet (independent model): any
hit < 90 % inside a fill → P0. Incremental re-detection on re-renders (frames whose coverage shrank). Works for jobs
with no detections or motion data. Concurrency: re-detection runs on a worker thread (YuNet on CoreML, §7) while the
main thread does the pixel checks of the same frame; the whole-file work (ffprobe per-frame timestamps, which decodes
the source: ~12 s for 937 1080p frames; container, exiftool, byte scan, audio) runs in the background during the
frame loop and its findings are applied afterwards in the same order. Export gate: current PASS report (render + plan hashes match), no open P0, all P1
visited, source re-hash = ingest hash; copy via temp name + rename to the stick, no AppleDouble/xattrs; manifest +
audit entry. The stick receives only `redacted_<jobid>.mp4` (+ sanitised report only if requested).

## 15. ETA model and performance budget (decision 2, 3)
`seconds(file, stage) = per_file[stage] + cost[preset][stage] × Mpx × frames (+ head/plate/text extras) + bytes /
copy_rate (ingest, export)` × history factor; skipped stages cost 0 (C§5.9). Frame counts and size come from
ffprobe (no decode, ~50 ms/file). Coefficients: defaults from PRC/PRV per-op timings **[A]**; `redact bench` (or the
setup screen's *Calibrate*, < 3 min) measures them on the machine; every finished stage appends actual vs estimate to
`history.jsonl` and the median ratio of the last 20 runs per (stage, preset) scales later estimates. The setup screen
shows per-file and total time and the finish clock time (start = now + current queue remaining). Live ETA per job =
remaining queued stages' estimates + the running stage's `(total − done)/rate`.
| Stage (1080p30, per video minute) | Default estimate | Basis |
|---|---|---|
| Ingest (copy 80 MB/s, index, proxy) | ~0.3 min | PUI/PRV **[M]** per op |
| Motion | ~0.1 min | **[A]** |
| Detect fast / balanced / thorough | ~0.8 / ~4 / ~7 min | WS-DETECT 1080p clip **[M]** (detectors concurrent, SCRFD on the ANE) |
| Track + plan | < 0.1 min | **[A]** |
| Render (VT) / verify incl. re-detection | 0.2 / ~1.2 min | PRV **[M]** / 1080p clip **[M]** (YuNet on CoreML; ~2.2 on CPU) |
Ten minutes of 1080p30 detect in ~0.7 h at balanced and ~1.1 h at thorough; 4K costs ~4× (thorough 4K ~4.5 h, fits one night).

## 16. Web security and host hygiene (T-04, T-08)
127.0.0.1 only, random port, per-launch token cookie, Host/Origin checks, CSP `default-src 'self'`, no CORS, no
external assets, `Cache-Control: no-store` everywhere. Chrome is launched with a per-session profile under the work
root (purged with it); Safari works but keeps its own cache (documented residual). Work root gets
`.metadata_never_index` + `tmutil addexclusion`; TMPDIR and model caches point into the job/work dir; FileVault is a
precondition (SSD deletes are not secure erase). The setup screen shows `export.hygiene_audit()` warnings.

## 17. Licences (decision 4)
`licenses.json` (repo root) lists every Python package (pinned versions), binary (ffmpeg GPL-3.0, exiftool, uv,
CPython), model (SCRFD **non-commercial**, RTMO Apache-2.0 / NC-data, YuNet MIT / NC-data, plates MIT / GPL lineage,
SFace Apache-2.0), system framework (Apple Vision) and dataset (WIDER FACE CC BY-NC-ND, sample clips: never
distributed) with licence and source URL, plus the NON-COMMERCIAL notice. The README table (`redact licenses
--markdown`) and the web Licences page (`GET /api/licenses`) are generated from it; a test checks it covers
`requirements.txt` and every model. Project code licence: GPL-3.0-or-later proposed (open decision O1).

## 18. Packaging and deployment (R-18)
Dev Mac (online): `scripts/install_deps.sh` (idempotent, rootless) fetches uv, CPython 3.12, wheels (+ offline wheel
cache), ffmpeg/ffprobe 9.1, exiftool 13.64 (Perl, runs on `/usr/bin/perl`), and models (YuNet, SFace, plates,
SCRFD-10G, RTMO-m); every download SHA-256 pinned in `scripts/deps.lock`; download cache deleted afterwards.
`scripts/deploy_to_usb.sh` (integration stream) builds a tarball (git archive + vendor + models + `SHA256SUMS` +
`install.sh`) onto the stick; target install verifies sums, removes quarantine, checks code signatures, runs
`redact selftest`. Runtime `bin/redact` runs the project venv; network denied by a `sandbox-exec` profile **[A]**.

## 19. Implementation plan
**M0 (done, this commit):** design docs, `CONTRACTS.md`, `contracts/` + `common/` (paths, jobs, jsonio, progress,
log/audit, video, paint, plan/materialise/ops, presets, eta, licenses), CLI + `bin/redact`, stage stubs, minimal
`pipeline.run_stage`, fixture job generator (detector and manual-only variants), golden vectors, 70+ unit tests,
installer additions (SCRFD, RTMO, exiftool, httpx).
**M1 — four parallel workstreams** (strict file ownership, C§1; each codes against the fixture job and C§7-§9):
| Stream | Owns | Builds | Done when |
|---|---|---|---|
| WS-DETECT | `videoredact/{detect,track,motion,bench}/**` + `tests/detect/` | detector adapters (SCRFD, RTMO heads, plates, Vision text), preset cadence, checkpointing; global motion + cuts; tracker + leak chain; draft plan + review items (incl. empty plan); `follow_object`; `bench.calibrate`; P13 | PRC recall reproduced on the WIDER subset (±1 pt); fixture source → valid motion/detect/tracks/plan; follow-object on SV clips; calibrate < 3 min |
| WS-RENDER | `videoredact/{ingest,render,verify,export}/**` + `tests/render/` | ingest (copy/hash/probe/index/proxy, refusals), renderer, `preview_frame`, verify incl. pixelate check + its own YuNet validator (verify may not import detect), export gate + stick write-back, hygiene audit; fault-injection suite | PRV results reproduced; preview == rendered frame bit-exact; fault suite 100 % caught; fixture + manual-only fixture verify PASS |
| WS-SERVER | `videoredact/{server,pipeline}/**` + `tests/server/` | REST + SSE per C§9, auth, queue/worker/recovery/cancel/retry, ETA service, volume/file discovery, plan ops/undo/redo, review merge, licences endpoint | API tests on both fixture jobs; kill -9 worker mid-stage resumes; CLI `run` drains a batch |
| WS-WEB | `videoredact/web/static/**` + `tests/web/` | setup screen with live estimate, queue dashboard, review UI (from prototype), region brush with keyframes and follow modes, render/verify/export controls, licences page, `materialize.js` + golden self-test | golden vectors match in Chrome and Safari; frame-accuracy self-test 0 mismatches; full manual flow on the manual-only fixture |
**M2 integration (1 agent):** wire real stages end to end on SV clips, `deploy_to_usb.sh`, README (licence table),
`tests/e2e/`, contract fixes requested by streams. **M3 validation:** VALIDATION_PLAN V-A..V-J. **M4 SHOULDs:** person
grouping, scan view, worksheet export, audio waveform UI.

## 20. Open decisions
| # | Open item | Recommendation |
|---|---|---|
| O1 | Licence for the project's own code | GPL-3.0-or-later (compatible with the bundled GPL-3.0 ffmpeg) |
| O2 | Representative clips + the auditor's checklist/tools (was D10) | Owner supplies 5-10 clips and whatever is known of the audit; biggest de-risking input (V-J) |
| O3 | Burned-in timestamps/OSD (was D7) | Keep by default; one-click static region; confirm with the auditor |
| O4 | Design-review open items #11 (scan gate budget), #12 (draft residuals as P0 vs auto-objects), #20 (90 % vs 95 % coverage), #22 (simplifications) | Decide after the first end-to-end run on SV clips (M2) |
