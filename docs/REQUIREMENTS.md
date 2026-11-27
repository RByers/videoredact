# Requirements: offline video redaction tool (v1)

Status: owner-confirmed 2026-11-21 (decisions 1-12 in ARCHITECTURE §2). Companion docs: `ARCHITECTURE.md`,
`VALIDATION_PLAN.md`, `CONTRACTS.md`. **NON-COMMERCIAL DEMO**: default models carry non-commercial terms (`licenses.json`).
Evidence keys: **MF** `research/market-features.md`, **TO** `research/tech-options.md`, **SV** `research/sample-videos.md`,
**ML** `research/model-licenses.md`, **PDT** `research/proto-detect-track.md`, **PRV** `research/proto-render-verify.md`,
**PUI** `research/proto-review-ui.md`, **PRC** `research/proto-recall.md`. Tags: **[M]** measured in a prototype,
**[A]** assumed / not yet measured. Owner decisions: ARCHITECTURE.md §2; still open: §20 (O1-O4).

## 1. Scope

Reliably remove sensitive visual content (faces, licence plates; later screens/text) and, by explicit decision, audio from
videos on an **air-gapped Apple-silicon Mac**, so that an **independent professional redaction audit finds no issues**.
Primary success metric: zero audit findings. Secondary: operator minutes per minute of video.
Guiding rule (TO preamble, MF §3): leaks are failures, over-redaction is a cost. Every stage fails closed.

In scope v1: macOS arm64 (M1 16 GB reference); the whole pipeline run and managed from a localhost web app **and**
the CLI (same library); batch queue with overnight unattended processing and time prediction; faces (SCRFD) by default with an optional
RTMO head fallback (off by default), plates and text optional/experimental; manual keyframed regions with follow-scene /
follow-object; pixelate (default) / solid styles; audio keep (default) / drop / mute ranges; metadata-clean MP4;
self-verification; stick deployment. Scale: ~10 min of video per night.

## 2. Personas and workflow

| Persona | Goal | Touches |
|---|---|---|
| Operator | Turn a stick of raw clips into audited-clean redacted clips with minimal time | `redact` CLI, web review app |
| Owner / policy holder | Set scope (what counts as sensitive), style, audio, output policy | batch settings, ARCH §2 decisions |
| Deployer | Build the bundle on the online dev Mac, install by folder copy on the air-gapped Mac | `scripts/install_deps.sh`, `redact deploy`, `install.sh` |
| Downstream auditor (external, not us) | Independently checks outputs; we never see their pipeline | receives video (+ optional report) |

Workflow (decision 1): (1) insert stick, open the web app, pick volume + files, preset, threshold, classes,
detect/motion switches; read the predicted finish time; start the batch; (2) overnight the worker runs ingest ->
motion -> detect -> track -> draft plan per file, resumable; (3) morning: review each video (risk-ranked queue, miss
hunting, manual regions, audio), render, verify, export back to the stick (gated); (4) purge. Every step has a CLI
equivalent (`redact run|ingest|motion|detect|track|plan|render|verify|export|purge`).

## 3. Requirements

Priorities: MUST / SHOULD / COULD / WON'T (v1). Acceptance criteria (AC) are tested per `VALIDATION_PLAN.md` section in brackets.

### 3.1 MUST

| ID | Requirement | Basis | Acceptance criterion |
|---|---|---|---|
| R-01 | No network use at runtime; all code, models, binaries local; web app binds 127.0.0.1 only; no CDN/remote assets | Brief; MF R-01 | Full ingest→export run under a deny-network sandbox succeeds; socket guard logs 0 non-loopback connects [V-G] |
| R-02 | Originals are never modified: sources opened read-only, hashed at ingest and re-hashed at export | Brief; MF F18 | SHA-256 of every source identical before/after a full run; stick diff shows writes only under the chosen output dir [V-G] |
| R-03 | All working data on the internal disk in a per-video job dir; only final outputs (+ optional report) written to the stick; `purge` removes a job | Brief | After `export`, stick contains only sources + outputs; after `purge`, job dir gone and no other files created outside job/vendor [V-G] |
| R-04 | Detect faces automatically with SCRFD-10G multi-scale on a preset cadence (fast / balanced / thorough, ARCH §7), low thresholds, candidates ≥ 0.1 stored; default scope = faces only; plates (YOLOv9-t ONNX) and text/documents (Apple Vision) optional and labelled experimental; screens via manual regions | Decision 5; MF R-02; PRC [M]: SCRFD multi 95.0 % (≥ 10 px, lenient ≥ 70 %-area rule), +RTMO heads 95.6 % | SCRFD path reproduces PRC numbers on the same WIDER subset (±1 pt); V-A video targets met |
| R-05 | Recall net beyond the face detector: RTMO pose-keypoint head boxes (backs of heads, profiles, occluded) as part of the faces class, on by default in the balanced and thorough presets; person-level head toggle | PRC [M]: heads lift ≥64 px recall 97.6→99.9%, no help < 16 px; Vision humans/pose weaker | Head boxes present on V-A clips with backs of heads; ≥64 px coverage ≥ 99.5% on WIDER |
| R-06 | Leak-prevention tracking chain on by default: low-score association, no confirmation, fragment linking, gap interpolation, temporal pad, spatial dilation + motion margin, no linking across shot cuts | MF F1-F3; PDT Q3 [M] | Every raw detection ≥ threshold covered by plan (0 uncovered); 0 **chain leaks** on the V-A video set (leaked frames of a GT track within ±1.5 s of a frame where that face was detected, same shot) [V-A]. Leaks of never-detected faces are R-10/V-H territory |
| R-07 | Default-on: every detected object is redacted unless the operator turns it off | MF R-04; ARCH §2 (decision 10) | A batch with zero operator input yields a plan with every object `enabled=true` [unit] |
| R-08 | Manual regions (region brush): a keyframed track with explicit start/end, operator keyframes at any frames (motion path, linear between), follow mode none / scene (precomputed global motion, only with motion data) / object (on-demand tracker forward + backward -> editable keys with "track lost" markers); operator keyframes always win | Brief; MF R-10; decisions 6, 12 | Golden vectors identical in Python and JS (incl. follow-scene); follow-object covers ≥ 95 % of GT frames before the first lost marker, drift < 10 % of box size [A, V-A]; a follow-scene region stays on a static scene object within 4 px over 5 s of pan [A, V-A] |
| R-09 | Web review: frame-accurate overlay on a proxy; per-object on/off; drag/resize creates keyframes; timeline span shrink/expand; undo/redo; autosave | Brief; PUI [M] | Self-test 0 mismatches in 100 seeks + 200 steps + playback in Chrome and Safari [V-F]; edit round-trip tests pass [V-F] |
| R-10 | Risk-ranked review queue, keyboard flow, bulk actions, miss-hunting aids ("possible face" layer 0.1-0.3, person tracks without face/head box, scan view, crowd tile review), region brush for crowds/posters/screens | MF toil 2/5, F16; PDT Q3 [M] (76-700 tracks per crowd clip); PRC [M] residual misses (blur, dark, <10 px) | Operator-time protocol V-H meets target (≤ 3 min/min on crowd clips, ≤ 1 min/min on sparse clips) [A, V-H] |
| R-11 | Redaction settings: style pixelate (default, 32×32 px blocks, block mean of the source over the dilated region) or solid black; buffer/margin; temporal pad; exact server-rendered preview frame | Decision 7; PRV §9.3 | Preview PNG pixel-identical to the rendered frame before encode; verify confirms every pixelate cell equals the source block mean within codec tolerance [V-C] |
| R-12 | Audio included by default (decoded + re-encoded, never packet copy); per video drop or mute ranges; a P1 review item reminds the operator that audio is kept | Decision 9; MF F11/F12; PRV §4 [M] | Output audio packets never identical to source packets; muted ranges RMS exactly 0; drop leaves no audio stream [V-C] |
| R-13 | Re-encode every output frame from decoded frames; preserve per-frame PTS and frame count; bake rotation; preserve 10-bit/HDR colour tags | MF F14/F15; PRV §1 [M] | V-E corpus: frame count equal, max PTS diff 0, verify PASS on all supported inputs; unsupported inputs hard-stop with a clear message |
| R-14 | Output hygiene: new MP4, whitelist 1 video + ≤1 audio stream, no source metadata/chapters/thumbnails/timecode/data, encoder SEI stripped, output name not derived from source name | MF F9/F10/F13; PRV §5 [M] | V-D audit: ffprobe + exiftool + raw byte scan show zero source-derived values on the metadata kitchen-sink input |
| R-15 | Independent verify (frames/PTS, fill coverage incl. pixelate cells, outside-box fidelity, container audit) + re-detection on the output with YuNet, a different model family from the SCRFD pipeline (incremental on re-renders); export blocked until the deterministic checks PASS; re-detection hits are informational (the operator decides which faces to redact; unredacted faces in the output are not an error) | MF R-12; PRV §6-7 [M] | Fault-injection suite: 100% caught [V-C]; seeded leaks caught by re-detection [V-B] |
| R-16 | Append-only, hash-chained audit log and per-job manifest (hashes, versions, model hashes, settings, operator actions) | MF R-11, F18/F19 | Tampering with any log line breaks `redact log --check` [unit] |
| R-17 | Idempotent, resumable stages run by one persistent queue + background worker, driven from the web app or the CLI (`redact run`); cancel, retry, per-stage logs; machine-readable exit codes | Brief; decision 1; MF R-13 | `kill -9` of the worker or a reboot mid-stage -> the stage re-runs/resumes automatically and completes; cancel takes effect < 2 s; per-stage logs in UI and CLI [V-E] |
| R-18 | Packaging: rootless, brew-free install script into `vendor/`; nothing vendored in git; `redact deploy <stick>` copies the full app; offline install by folder copy (+ `install.sh`) with checksums | Brief; TO §2.8 | Install from stick as a different macOS user, network off, passes `redact selftest` [V-G] |
| R-19 | Handle nasty inputs: VFR, rotation 0/90/180/270, B-frames + start offset/edit lists, non-square SAR, 10-bit/HDR, odd pixel formats; anything else (flips, MV-HEVC 2nd view, field-coded interlace, >1 video stream) is a hard stop, never silently mishandled | MF R-14; PRV §1/§9.5 [M]; PDT Q1 (SAR trap) [M] | V-E corpus: each case either PASS or explicit refusal; 0 silent failures |
| R-20 | Throughput on M1 16 GB: ~10 min of 1080p30 per night (8 h) at the balanced preset incl. ingest; GPU/ANE via CoreML EP and VideoToolbox; review app responsive (overlay < 1 ms/frame) | Decisions 3, 8; PRC per-op [M]; balanced ≈ 0.57 s/frame [A] | Benchmark on SV clips; P13 results [V-H] |
| R-33 | Web-managed batches: pick source volume/files on the stick and settings (preset, threshold, classes, detect/motion switches, style, audio), start; queue dashboard with live progress, ETA, cancel/retry, logs; review, render, verify, export from the same app | Decision 1 | Full stick -> stick run on 3 SV clips without touching the CLI [V-G, V-H] |
| R-34 | Time prediction: before starting, per-file and total processing time and the finish clock time for the chosen files + settings; calibrated on the machine (bench < 3 min) and refined from history; live ETA while running | Decision 2 | Prediction within ±25 % of actual for a 3-clip batch after calibration, ±15 % after 5 runs of history [V-H] |
| R-35 | Detect and motion switches: either can be off; skipped stages show "skipped" and cost ~0 in the ETA; both off = ingest -> review (manual flow); every stage and the UI work without detections and/or motion data | Decision 11 | Manual-only fixture and an SV clip with both off: render + verify PASS, export works; the UI hides follow-scene without motion [unit, V-C] |
| R-36 | Licence transparency: one machine-readable `licenses.json` (all packages, binaries, models, datasets: licence + source URL, NON-COMMERCIAL notice) rendered in the README and the web app's Licences page | Decision 4 | Test: every `requirements.txt` package and every model listed; README and UI show the same list [unit] |

### 3.2 SHOULD

| ID | Requirement | Basis |
|---|---|---|
| R-21 | Person grouping (SFace clusters) as suggestions only; group "off" expands to per-track thumbnails for confirmation | PDT Q3 [M]: grouping mixes people on small/blurry faces |
| R-22 | Static region objects (burned-in OSD/timestamp, fixed screen) for the whole clip in one action (brush, R-10) | PDT Q2 [M]: OSD triggers plate FPs; O3 |
| R-23 | Text/document detection (Apple Vision text rectangles) as an experimental class, off by default; plates likewise; screens via manual regions only | Decision 5; MF table stakes; TO §2.4 [A] |
| R-25 | Redaction reason tag per object + SWGDE-style worksheet export (JSON/CSV) | MF R-20 |
| R-26 | Audio mute-range editing in the UI (waveform, padded ranges) | MF F11 |
| R-27 | Second-decoder check in verify (VideoToolbox/AVFoundation decode of output) | PRV §9.7 |

### 3.3 COULD

| ID | Requirement |
|---|---|
| R-28 | Offline ASR (whisper.cpp) with word timestamps → keyword mute suggestions (TO §2.4) |
| R-29 | SAM 2.1-tiny / Vision `VNTrackObjectRequest` upgrade for follow-object (TO §2.3); heavier detector backends on stronger hardware (pluggable, decision 3) |
| R-30 | Inverse redaction ("keep only these, redact everything else") (MF R-16) |
| R-31 | WebCodecs exact-frame mode in the UI (PUI: not needed so far) |
| R-32 | Ellipse shape option (box remains default: strictly larger coverage) |

### 3.4 WON'T (v1) and explicit non-goals

| ID | Non-goal | Reason |
|---|---|---|
| N-01 | Any cloud, telemetry, accounts, auto-update, license checks | Air-gap (R-01) |
| N-02 | Face recognition / matching to named identities | Privacy risk; in-clip grouping suffices (MF R-32) |
| N-03 | Multi-user server, RBAC, case management, remote access | Single local operator |
| N-04 | Live/real-time redaction; still images; PDFs | Scope |
| N-05 | Voice scrambling / pitch shift | Reversible or weak (MF F12); drop or mute instead |
| N-06 | Guaranteeing detection of every sensitive pixel without operator review | Impossible: best ensemble ~95% per frame ≥10 px, 78% <10 px (PRC [M]); see V-I |
| N-07 | Intel Macs, Windows, Linux | Not the target (decision 10) |
| N-08 | Model training / fine-tuning UI | Scope |
| N-09 | Matching the source codec/container byte-for-byte or keeping Dolby Vision RPU | Re-encode is mandatory (R-13) |

## 4. Threat model: "the tool is not trusted, the machine is air-gapped"

Assets: raw video content (faces, plates, speech, location), source metadata (GPS, device serials, dates, filenames),
intermediate data (proxies, crops, thumbnails, detections), and the integrity of the redacted output.
Trust assumptions: the air-gapped Mac's OS and the operator are trusted; the tool and its third-party dependencies are **not**
(they could be buggy or malicious); the stick is a transport medium; the downstream audit is the final arbiter.

| ID | Threat | Mitigation | How it is verified |
|---|---|---|---|
| T-01 | Tool exfiltrates data over a network | Air gap; no code path opens non-loopback sockets; runs under a deny-network `sandbox-exec` profile by default (no root needed) | V-G: run with Wi-Fi off **and** under sandbox; `lsof -i`/`nettop` monitoring shows only 127.0.0.1 |
| T-02 | Tool modifies or deletes originals | Sources opened read-only; working copy `chmod 0444`; hashes at ingest and export; stick written only under output dir | V-G stick diff + hash check |
| T-03 | Confidential data left on the stick (temp files, `._*` AppleDouble, caches) | No temp files on the stick; output written via temp name on internal disk then copied; `--no-xattr` copy | V-G listing of stick before/after |
| T-04 | Confidential data left on the internal disk (job files, browser cache of proxy/thumbs/PNGs, Spotlight index, Time Machine, TMPDIR, deleted-but-unerased SSD blocks) | Everything in `~/RedactWork/<job>` incl. TMPDIR and a per-job Chrome profile; `Cache-Control: no-store`; Spotlight + Time Machine exclusion; sandbox denies writes elsewhere; `redact purge`; FileVault precondition (decision 10) | V-G: `find ~ /private/var/folders -newer <marker>` after purge, incl. browser cache dirs; `mdfind` finds nothing |
| T-05 | Output carries source metadata (GPS, make/model, dates, names, encoder strings, thumbnails, extra streams, chapters, timecode) | New container, stream/tag whitelist, SEI strip, fixed epoch dates, neutral output name | V-D with two independent readers + raw byte scan |
| T-06 | Output carries content the operator marked for redaction unredacted (off-by-one frame, box not painted, hidden frames, second view, cover art). Faces the operator chose not to redact are not a threat | Leak-prevention chain, verify coverage, re-detection, stream whitelist, frame-count equality | V-A, V-B, V-C, V-E |
| T-07 | Reversible obscuring (blur/mosaic reconstruction, multi-frame super-resolution) | Pixelate default with coarse 32 px cells (owner-accepted, decision 7; small faces collapse to 1-4 cells); solid black selectable; true blur not offered | V-C pixelate check; V-B3 blind audit judges identifiability |
| T-08 | Local web attack (other local pages/apps reading the API) | 127.0.0.1, random port, per-launch token, Host/Origin check, strict CSP, no CORS | V-F security tests |
| T-09 | Supply chain (tampered wheel, model, ffmpeg) | Downloads only on the dev Mac, SHA-256 pinned in `scripts/deps.lock`, `SHA256SUMS` re-checked at install and startup; model hashes in manifest | V-G install test; startup refuses on mismatch |
| T-10 | Logs/report leak content | Logs hold IDs, frame numbers, boxes, hashes; never pixels or source tag values; report written to stick is opt-in and sanitised (decision 10) | V-D scan of report for source strings |
