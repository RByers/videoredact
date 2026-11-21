# Validation plan: proving the independent audit will find nothing

Status: draft, 2026-11-21. Requirements `REQUIREMENTS.md` (R-xx, T-xx), design `ARCHITECTURE.md` (§x, Dx).
Evidence keys as in REQUIREMENTS.md. **[M]** measured, **[A]** assumed. Targets marked **PENDING proto-recall** get their
baselines from `research/proto-recall.md`. All results go to `docs/validation/<V-x>.md` with raw JSON in `work/` (gitignored).

We cannot see the downstream audit, so we emulate it with strictly stronger checks than we use in the pipeline, measure on
ground truth (GT) that is **independent of our detectors** (PDT's by-eye GT was biased toward detectable faces, PDT §Q1), and
state plainly what remains for the operator.

## V-A Detector and track recall (quantitative)

| Set | Content | Licence / use | Purpose |
|---|---|---|---|
| WIDER FACE val | 3.2k images, small/occluded/profile faces | Non-commercial research, internal eval only (TO §2.9) | Per-size image recall of detector ensemble (PRC) |
| Owner clips (V-J) | 5-10 representative clips, 30-60 s | Owner's | **Primary acceptance set** |
| SV clips (talking head, crowd, dashcam, bodycam night) | 16 clips, labelled by us | CC0/PD/CC-BY-SA/Mixkit (SV) | Video GT until owner clips arrive |
| ChokePoint / 300-VW | faces entering/leaving, video | Research only (SV) | Track start/end behaviour (F1) |
| Open Images "Vehicle registration plate", CCPD subset, owner dashcam | plates | CC BY / MIT / owner | Plate recall (currently **unmeasured**, PDT Q2) |

GT protocol: label faces, heads (incl. backs of heads, per D2) and plates in our own review UI as manual objects with
keyframes every 5th frame plus all entry/exit frames, interpolated and checked frame-by-frame at entry/exit. Two labellers on
20% of clips; disagreements adjudicated. Labelling starts from an empty plan (no detector boxes shown) to avoid bias.

Metrics (computed by `tests/e2e/recall.py` from GT + materialised plan, same dilation as the renderer):
| Metric | Definition |
|---|---|
| Coverage recall | fraction of GT boxes ≥ 95% of whose area lies inside redacted pixels, by GT height bucket <16, 16-32, 32-64, ≥64 px |
| Leaked frames per GT track | frames of the GT track whose coverage < 95%; also max consecutive leaked run |
| Leaked-track rate | GT tracks with ≥1 leaked frame / all GT tracks |
| Flicker | uncovered runs inside a GT track's span, paired by GT track id (fixes PDT's cross-face pairing artefact) |
| Burden | objects/min, P1+P2 queue items/min, redacted area / GT area |

Targets (proposed; baselines PENDING proto-recall):
| Stage | Target |
|---|---|
| Unattended `auto` plan | coverage recall ≥ 99% for faces ≥ 32 px, ≥ 97% for 16-32 px; plates ≥ 95% at width ≥ 20 px (TO P6); <16 px reported, not targeted |
| Hybrid cadence vs every-frame tiles | no loss > 0.5 pt in any bucket, else hybrid is not default (ARCH §6) |
| After operator review | **0 leaked frames** for faces ≥ 16 px and plates ≥ 20 px wide on the acceptance set |
| Manual propagation (P11) | ≥ 95% of GT frames covered before first `track_lost`; drift < 10% of box size |

## V-B End-to-end leak tests on output videos (auditor emulation)

1. **Different detectors, higher cost.** On every rendered output, run the validator set (ARCH §6/§15, PENDING proto-recall;
   candidates: SCRFD-10G and/or RetinaFace-R50 if D1 allows, a person/head detector, YuNet with 2x-upscaled 320 px tiles at
   score 0.2, Apple Vision text) on **every frame**. A hit < 90% inside a fill = finding.
2. **Seeded leaks** (tests the test): from a good plan, disable 1 object, shrink one box by 8/16 px, delete 1/3/10 frames from a
   track, offset the plan by 1 frame. Target: re-detection or coverage catches 100% of seeds whose hidden region contains a GT
   face ≥ 16 px; misses are listed as residual risk.
3. **Blind human audit.** A person who did not do the review watches each acceptance output at 1x and 0.25x on its worst 60 s
   (most objects) plus 10 random frames per minute at full resolution, logging any identifiable content. Target: 0 findings.
4. Different decoder: decode output with VideoToolbox/AVFoundation as well as libavcodec; frame counts and fills must agree (R-27).

## V-C Render correctness

- `redact verify` checks (i)-(v) (ARCH §15) run on every render; thresholds from PRV §6 [M].
- Fault-injection regression suite `tests/faults/` (pytest), baseline = PRV's 8 faults, all caught [M]: plan +1 frame, one box
  dropped, metadata left in, `Lavf` tag, extra subtitle stream, missing frame, pts +10 ms, rotation tag re-added, content delayed.
  New: margin below 8 px, style swapped, wrong rotation direction, HDR colour tags lost, x264 SEI left in, audio packets copied,
  mute range shifted 200 ms, audio stream present when decision = drop, preview PNG ≠ final frame, draft render exported.
  Target: 100% caught, clean baselines 100% PASS.
- Preview equivalence: `GET /api/frame/n.png?mode=final` array equals the renderer's pre-encode filled frame (bit-exact).
- Pixelate check: per-box unique colours ≤ 16 cells, no energy above cell frequency (PRV §9.3 is only a heuristic today).

## V-D Container and metadata hygiene

Inputs: PRV metadata kitchen sink (d) [M clean], synthetic cover art as real `attached_pic`/`covr` (missing in PRV §5),
owner's real iPhone/Android/GoPro/dashcam files with GPS (SV gap). Tools on every output and on the optional report:
`ffprobe -show_format -show_streams -show_chapters -show_programs -show_frames(side data) -of json`; `exiftool -a -G1 -s -ee -u`;
MP4 atom dump (PyAV-independent parser) against an atom allow-list; raw byte scan for every source tag value (≥4 chars),
the source filename and path, GPS ISO 6709 / decimal patterns, serial-like strings from the source, `Lavf|Lavc|x264|x265|
HandBrake|Apple`, and dates ≠ epoch 0. Pass = 0 source-derived values; known constants (`ftyp` brands, `HandlerVendorID: Apple`,
`handler_name`) documented in an allow-list (PRV §5).

## V-E Nasty-input corpus (`tests/corpus/make_corpus.sh` + owner files)

| Case | Source | Expected |
|---|---|---|
| VFR random gaps; B-frames + 2.5 s start offset; negative start pts; edit list | synthetic (PRV b, f) | PASS, pts exact |
| Rotation 90/180/270 | synthetic + owner phone | PASS, baked, no matrix |
| Mirrored display matrix, arbitrary angle | synthetic | refuse (exit 4) |
| HDR10 PQ, HLG, 10-bit SDR, Dolby Vision 8.4 | synthetic (PRV c, e) + owner iPhone | PASS; HDR10 static metadata WARN until fixed |
| 4:2:2 / 4:4:4 / ProRes, yuvj full range, odd sizes (1919x1079), tiny 160x120 | synthetic | PASS (4:2:0 out) or refuse |
| Non-square SAR (Krakow 19:60) | SV | PASS, boxes correct in display space |
| Interlaced tff/bff (H.264 PAFF, MPEG-2) | synthetic | PASS with deinterlace, frame count kept [A] |
| Multiple video streams, MV-HEVC spatial | synthetic + owner iPhone 15 Pro+ | refuse unless base view proven sole output |
| Multi audio, subtitles, tmcd, data, chapters, cover art | synthetic (PRV d) | PASS, all dropped |
| AV1, VP8/9, Theora; MKV/WebM/Ogg/MOV/AVI | SV | PASS |
| Corrupt/truncated frames, decoder-dropped frames | synthetic | refuse on index mismatch (exit 5), never shifted plan |
| 60 min 1080p, 10 min 4K60 | synthetic | PASS within memory (< 4 GB RSS) and R-20 budget |
| Audio longer than video, no audio, mono, 5.1 | synthetic | PASS, layout kept |
Target: every case PASS or explicit refusal; **0 silent mis-handling**. Each stage resumable after `kill -9` (R-17).

## V-F UI correctness

- Frame accuracy: `?selftest=1` (barcode proxy) in **Chrome and Safari** on the target Mac: 100 random seeks, 200 steps, 1x and
  0.25x playback, on GOP-12 and all-intra, landscape, portrait, 4K→1080p60, VFR source. Target 0 mismatches (PUI [M]: 0 in all
  cells). Re-run after every browser/OS update and proxy-encoder change.
- Materialisation: golden vectors produce identical boxes in Python and `materialize.js` (tolerance 1e-6 px).
- Edit round trip: scripted op sequences via API (drag at display scale 0.197 and 1.0, Shift-drag, span trim/extend, merge/split,
  manual add + propagate) → `edits.json` → reload → same state hash; undo all → initial hash; screenshots vs server PNG.
- Security: requests without token, wrong Host, foreign Origin → 403; page loads with CSP violations = 0.

## V-G Offline / air-gap proof

1. Install from stick (tar.gz on exFAT) as a second macOS user, Wi-Fi off, no Ethernet: `redact selftest --full` PASS (P10).
2. Full run (ingest → auto → review session → final render → verify → export → purge) on 3 clips under the deny-network
   `sandbox-exec` profile **and** with monitoring: `lsof -i -n -P` sampled every second + `nettop -L 0` for all tool processes,
   pytest socket guard in tests. Pass = only 127.0.0.1 listeners/connections, 0 DNS lookups.
3. Integrity: SHA-256 of every stick file before/after; new files on stick ⊆ expected outputs; no `._*` files written by us.
4. Residue: marker file before run; after `purge`, `find ~ /private/tmp /private/var/folders -newer marker` lists nothing of ours
   beyond `~/RedactWork` (empty) and the install dir.

## V-H Operator-time measurement

Protocol: 4 strata (talking head, street crowd, dashcam/plates, bodycam night), 2 clips each, 1-3 min; operator briefed once
(15 min) on the keys; the UI logs active time (gaps > 60 s idle excluded), keys, clicks, queue items, scan tiles; stopwatch as
cross-check. Result counts only if V-B finds 0 leaks in that output (else time + leaks are both reported).
Metrics: operator min per video min (overall and per stratum), actions per video min, % time in P0/P1/P2/P3/scan.
Targets: ≤ 1 min/min sparse scenes, ≤ 3 min/min crowds [A]; baseline = same clips with queue/scan disabled (linear watch).

## V-I Residual-risk register

Honest statement: **automatic detection cannot guarantee that every identifying pixel is found.** PDT [M] found 9 of 118 faces
missed by every detector variant, and that GT was biased toward detectable faces. The design therefore relies on default-on
redaction, fallbacks, operator miss-hunting and an output re-scan; the operator review is a required, not optional, step.

| # | Residual risk | Why automation cannot close it | Operator must cover | Mitigation |
|---|---|---|---|---|
| RR1 | Faces < ~10 px, very dark, heavy motion blur | Below detector capability (PDT Q1) | Scan view on crowd/night segments | Head/person fallback (PENDING PRC) |
| RR2 | Faces in reflections, screens, posters, photos | Not modelled (MF F4) | Scan view | Text/screen candidates (R-23) |
| RR3 | Backs of heads, hair, tattoos, clothing, gait | Not "faces"; policy-dependent (D2) | Per policy | Fallback boxes |
| RR4 | Plates: recall unmeasured; OSD text false positives | No footage (PDT Q2) | All plate segments until V-A done | V-A plate set, owner dashcam |
| RR5 | Names, badges, documents, house numbers, burned-in OSD/location | No OCR policy in v1 (D7) | Visual check | R-22/R-23 |
| RR6 | Speech, voices, background audio | Speech content not analysed in v1 | Audio decision per video | Drop by default (D6) |
| RR7 | Single-frame events between scan samples | Scan is sampled | — | Tracking, re-detection on every frame |
| RR8 | Shared blind spot of planning and validator detectors | Same failure classes | Scan view | Different-family validator (V-B) |
| RR9 | Auditor decoder shows frames ours does not | Decoder differences | — | Frame-count equality, second decoder (V-B4) |
| RR10 | HDR10 static metadata lost; quality loss from VT | PRV §9.1/§9.4 | — | Selective SEI strip; `--archival` |
| RR11 | Contextual identification (vehicle, location, companion) | Outside scope | Per policy | Owner policy |

## V-J What the owner should supply

1. 5-10 representative clips of real input types (phone/bodycam/dashcam/CCTV; day + night; 4K/HDR if used), 30-60 s, plus one
   real GPS-tagged phone/GoPro/dashcam file for V-D.
2. Permission to label 3-5 of them (or labels: face/head/plate boxes every 10th frame, ~2-4 h, PDT).
3. Whatever is known of the downstream audit: tools, checks, pass criteria, preferred format/codec/fill colour (D4, D5).
4. Policy decisions D1-D12 (ARCHITECTURE §20), especially scope (D2), audio (D6), overlays (D7), volume (D9).
5. Access to the actual air-gapped target Mac (or its exact model/macOS/browser versions) for V-F and V-G (D8).
