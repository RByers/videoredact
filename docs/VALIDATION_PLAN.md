# Validation plan: proving the independent audit will find nothing

Status: updated for the owner decisions (ARCHITECTURE §2), 2026-11-21. Requirements `REQUIREMENTS.md` (R-xx, T-xx), design `ARCHITECTURE.md` (§x, Dx). Evidence keys as in REQUIREMENTS.md. **[M]** measured, **[A]** assumed. Detector baselines: PRC (WIDER FACE, ARCH §7). Results go to `docs/validation/<V-x>.md` with raw JSON in `work/` (gitignored).

We cannot see the downstream audit, so we emulate it with strictly stronger checks than we use in the pipeline, measure on ground truth (GT) that is **independent of our detectors** (PDT's by-eye GT was biased toward detectable faces, PDT §Q1), and
state plainly what remains for the operator.

## V-A Detector and track recall (quantitative)

| Set | Content | Licence / use | Purpose |
|---|---|---|---|
| WIDER FACE val (PRC's fixed 500-image subset, seed 0, 4,617 faces) | small/occluded/profile faces | CC BY-NC-ND 4.0, local eval only, never committed | Detector regression vs PRC numbers; preset/threshold changes |
| Owner clips (V-J) | 5-10 representative clips, 30-60 s | Owner's | **Primary acceptance set** |
| SV clips (talking head, crowd, dashcam, bodycam night) | 16 clips, labelled by us | CC0/PD/CC-BY-SA/Mixkit (SV) | Video GT until owner clips arrive |
| ChokePoint / 300-VW | faces entering/leaving, video | Research only (SV) | Track start/end behaviour (F1) |
| Open Images "Vehicle registration plate", CCPD subset, owner dashcam | plates | CC BY / MIT / owner | Plate recall (currently **unmeasured**, PDT Q2) |

GT protocol: label faces, heads (incl. backs) and plates in our UI from an empty plan (no detector boxes: avoids bias), keys every
5th frame + all entry/exit frames checked frame-by-frame; two labellers on 20% of clips, disagreements adjudicated. Crowd clips
(> 20 faces/frame) are labelled on 1 frame/s plus 2 s windows around shot cuts and fast pans only (full labelling is days per clip).

Metrics (computed by `tests/e2e/recall.py` from GT + materialised plan, same dilation as the renderer):
| Metric | Definition |
|---|---|
| Coverage recall | detector level: PRC rule (centre + ≥70% area inside 25%-dilated boxes); acceptance: ≥95% of GT area inside final redacted pixels; buckets <10, 10-16, 16-32, 32-64, ≥64 px |
| Leaked frames per GT track | frames of the GT track whose coverage < 95%; also max consecutive leaked run |
| Leaked-track rate | GT tracks with ≥1 leaked frame / all GT tracks |
| Flicker | uncovered runs inside a GT track's span, paired by GT track id (fixes PDT's cross-face pairing artefact) |
| Chain leaks (R-06) | leaked frames within ±1.5 s (same shot) of a frame where that GT face was detected: isolates tracking/margin failures |
| Thorough-as-reference | share of `--thorough` detections ≥ 0.3 not covered by a cheaper plan (staggered cadence, P13 ideas); no GT needed, every frame |
| Burden | objects/min, P1+P2 queue items/min, redacted area / GT area |

Targets. **Per-frame detector recall is a ceiling of ~95% (≥10 px) on sharp, well-lit photos** (PRC [M]: P 94.6%, N 95.6%; <10 px 78%); video (blur, night) will be lower. Tracking, default-on, head boxes and operator miss-hunting must close the rest:
| Stage | Target |
|---|---|
| Detector, WIDER subset | ≥ PRC − 1 pt per bucket for the SCRFD (+RTMO) path (regression gate) |
| Unattended overnight batch, video GT (frame-level) | ≥ 99% for faces ≥ 64 px, ≥ 97% for 32-64, ≥ 93% for 16-32 [A: assumes tracking beats static recall]; <16 px reported only; plates ≥ 95% at width ≥ 20 px (TO P6) |
| Staggered cadence vs `--thorough` | no loss > 0.5 pt in any GT bucket **and** thorough-as-reference uncovered < 0.1% of detections ≥ 16 px, else not default (ARCH §7) |
| After operator review | **0 leaked frames** for faces ≥ 16 px and plates ≥ 20 px wide on the acceptance set |
| Follow-object (P11) | ≥ 95% of GT frames covered before first `track_lost`; drift < 10% of box size |
| Follow-scene | region on a static scene object (poster, screen) stays within 4 px over 5 s of pan/shake on SV bodycam/phone clips; never crosses a cut |
| Presets | fast / balanced vs thorough on the same clips: report recall loss per bucket (thorough-as-reference); balanced must lose ≤ 0.5 pt ≥ 16 px |

## V-B End-to-end leak tests on output videos (auditor emulation)

1. **Different detector family.** On every output the validator is YuNet 2023mar (multi-scale, score 0.2, full every
   frame + tiles every 2nd), a different model family from the SCRFD pipeline (decision 5); for acceptance runs also
   `--thorough` RTMO heads and an eval-only SCRFD-34G reference (dev Mac only, never shipped). A hit < 90% inside a fill is
   reported informationally, not as a finding: unredacted faces are often intended (the operator decides which to redact).
2. **Seeded leaks** (tests the test): from a good plan, disable 1 object, shrink one box by 8/16 px, delete 1/3/10 frames from a
   track, offset the plan by 1 frame. Render-side seeds (offset, shrunken fill) must be caught 100% by coverage; plan-side seeds
   (object off, frames deleted) are visible only to re-detection, so the catch rate ≈ validator recall: target ≥ 95% for GT faces
   ≥ 32 px, measured and listed (not 100%) below that.
3. **Blind human audit.** A person who did not do the review watches each acceptance output at 1x and 0.25x on its worst 60 s
   (most objects) plus 10 random frames per minute and every shot-cut ±3 frames at full resolution, logging any content the operator marked for redaction that is still identifiable. Target: 0 findings. Faces the operator left unredacted are not findings.
4. Different decoder: decode output with VideoToolbox/AVFoundation as well as libavcodec; frame counts and fills must agree (R-27).

## V-C Render correctness

- `redact verify` checks (i)-(v) (ARCH §14) run on every render; thresholds from PRV §6 [M].
- Fault-injection regression suite `tests/faults/` (pytest), baseline = PRV's 8 faults, all caught [M]: plan +1 frame, one box
  dropped, metadata left in, `Lavf` tag, extra subtitle stream, missing frame, pts +10 ms, rotation tag re-added, content delayed.
  New: margin below 8 px, style swapped, wrong rotation direction, HDR colour tags lost, x264 SEI left in, audio packets copied,
  mute range shifted 200 ms, audio stream present when decision = drop, preview PNG ≠ final frame, draft render exported,
  `m_motion` disabled on a shaky clip (caught by V-A chain leaks), track linked across a shot cut, P3 bulk-off without sheet.
  Target: 100% caught, clean baselines 100% PASS.
- Preview equivalence: `GET /api/frame/n.png?mode=final` array equals the renderer's pre-encode filled frame (bit-exact).
- Pixelate check (decision 7): for every materialised box, every cell of `common.paint.cell_grid` is flat (std ≤ codec
  tolerance) and equals the source block mean over the cell within ±3 levels (8-bit); fault cases: wrong block size,
  cells from the painted instead of the source frame, grid offset by 1 px, chroma not pixelated.
- Manual-only jobs (decision 11): the manual-only fixture and an SV clip with detect + motion off render, verify PASS
  and export; motion-only / detect-only combinations likewise.

## V-D Container and metadata hygiene

Inputs: PRV metadata kitchen sink (d) [M clean], synthetic cover art as real `attached_pic`/`covr` (missing in PRV §5), owner's real iPhone/Android/GoPro/dashcam files with GPS (SV gap). Tools on every output and on the optional report:
`ffprobe -show_format -show_streams -show_chapters -show_programs -show_frames(side data) -of json`; `exiftool -a -G1 -s -ee -u`; MP4 atom dump (PyAV-independent parser) against an atom allow-list; raw byte scan for every source tag value (≥4 chars),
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
| Interlaced tff/bff frame pictures (H.264 MBAFF, MPEG-2) / field-coded (H.264 PAFF) | synthetic | PASS with deinterlace, frame count kept [A] / refuse (R-19) |
| Multiple video streams, MV-HEVC spatial | synthetic + owner iPhone 15 Pro+ | refuse unless base view proven sole output |
| Multi audio, subtitles, tmcd, data, chapters, cover art | synthetic (PRV d) | PASS, all dropped |
| AV1, VP8/9, Theora; MKV/WebM/Ogg/MOV/AVI | SV | PASS |
| Corrupt/truncated frames, decoder-dropped frames | synthetic | refuse on index mismatch (exit 5), never shifted plan |
| 60 min 1080p, 10 min 4K60 | synthetic | PASS within memory (< 4 GB RSS) and R-20 budget |
| Audio longer than video, no audio, mono, 5.1 | synthetic | PASS, layout kept |
Target: every case PASS or explicit refusal; **0 silent mis-handling**. Each stage resumable after `kill -9` (R-17).

## V-F UI correctness

- Frame accuracy: `?selftest=1` (barcode proxy) in **Chrome and Safari** on the target Mac: 100 random seeks, 200 steps, 1x and
  0.25x playback, on GOP-12 and all-intra, landscape, portrait, 4K→1080p60, VFR source. Target 0 mismatches (PUI [M]: 0 in all cells). Re-run after every browser/OS update and proxy-encoder change.
- Materialisation: golden vectors produce identical boxes in Python and `materialize.js` (tolerance 1e-6 px).
- Edit round trip: scripted op sequences via API (drag at display scale 0.197 and 1.0, Shift-drag, span trim/extend, merge/split,
  manual region with 3 keyframes, follow scene / object) → `plan.json` + `plan.ops.jsonl` → reload → same plan hash; undo all →
  initial hash; overlay boxes (JS materialise) vs server PNG of the same frame.
- Security: requests without token, wrong Host, foreign Origin → 403; page loads with CSP violations = 0.

## V-G Offline / air-gap proof

1. Install from stick (tar.gz on exFAT) as a second macOS user, Wi-Fi off, no Ethernet: `redact selftest --full` PASS (P10).
2. Full run from the web app (batch → overnight stages → review session → final render → verify → export → purge) on 3 clips under the deny-network
   `sandbox-exec` profile **and** with monitoring: `lsof -i -n -P` sampled every second + `nettop -L 0` for all tool processes,
   pytest socket guard in tests. Pass = only 127.0.0.1 listeners/connections, 0 DNS lookups.
3. Integrity: SHA-256 of every stick file before/after; new files on stick ⊆ expected outputs; no `._*` files written by us.
4. Residue: marker file before run; after `purge`, `find ~ /private/tmp /private/var/folders -newer marker` lists nothing of ours
   beyond `~/RedactWork` (empty) and the install dir; browser cache dirs (Chrome, Safari/WebKit) hold no proxy/PNG/thumb bytes
   (grep for job-unique byte strings); `mdfind` and `tmutil isexcluded` confirm Spotlight/Time Machine exclusion.

## V-H Operator-time measurement

Protocol: 4 strata (talking head, street crowd, dashcam/plates, bodycam night), 2 clips each, 1-3 min; operator briefed once (15 min) on the keys; the UI logs active time (gaps > 60 s idle excluded), keys, clicks, queue items, scan tiles; stopwatch as cross-check. Result counts only if V-B (and V-A GT, where labelled) finds 0 leaks in that output (else time + leaks are both
reported). The crowd stratum must include a clip with ≥ 100 tracks/min; report P1 and P3-sheet sizes per video min.
Metrics: operator min per video min (overall and per stratum), actions per video min, % time in P0/P1/P2/P3/scan.
Targets: ≤ 1 min/min sparse scenes, ≤ 3 min/min crowds [A]; baseline = same clips with queue/scan disabled (linear watch).

## V-I Residual-risk register

Unredacted faces in an output are expected: the operator chooses which faces to redact. The risks below are about
the tool failing to *help* the operator find a face they would want redacted.

Honest statement: **automatic detection cannot find every identifying pixel.** On WIDER the best ensemble misses ~5% of faces ≥10 px and 22% under 10 px per frame (PRC [M]);
misses are blur ~25%, dark ~15%, partial coverage ~20%, occlusion ~15%, posters/screens ~10%, turned away ~10% (PRC, by eye). Default-on, head boxes, tracking, miss-hunting and the output re-scan reduce this; operator review is required, and crowds of < 10 px faces need a region brush policy, not detection.

| # | Residual risk | Why automation cannot close it | Operator must cover | Mitigation |
|---|---|---|---|---|
| RR1 | Faces < 10 px (22% missed), 10-16 px (14%) | Below detector resolution; pose models do not see small people (PRC) | Crowd tile review; brush crowds | Region brush; `sensitive` preset |
| RR1b | Motion blur, dark/night faces | Largest miss classes (PRC); worse in video than WIDER | Scan night/fast segments | Head boxes, tracking, person-level head toggle |
| RR2 | Faces in reflections, screens, posters, photos (~10% of misses) | Not modelled (MF F4, PRC) | Scan view | Brush; text/screen candidates (R-23) |
| RR3 | Backs of heads, hair, tattoos, clothing, gait | Not "faces"; faces-only scope (decision 5) | Per policy | RTMO head boxes (cover many backs of heads, PRC by eye) |
| RR4 | Plates: recall unmeasured; OSD text false positives | No footage (PDT Q2) | All plate segments until V-A done | V-A plate set, owner dashcam |
| RR5 | Names, badges, documents, house numbers, burned-in OSD/location | Text class experimental, off by default (O3) | Visual check | R-22/R-23 |
| RR6 | Speech, voices, background audio | Speech content not analysed in v1 | Audio decision per video (kept by default) | P1 audio review item; drop / mute ranges (decision 9) |
| RR7 | Single-frame events between scan samples | Scan is sampled | — | Tracking, re-detection on every frame |
| RR8 | Shared blind spot of planning and validator detectors | Same failure classes | Scan view | Different-family validator (V-B) |
| RR9 | Auditor decoder shows frames ours does not | Decoder differences | — | Frame-count equality, second decoder (V-B4) |
| RR10 | HDR10 static metadata lost; quality loss from VT | PRV §9.1/§9.4 | — | Selective SEI strip; `--archival` |
| RR11 | Contextual identification (vehicle, location, companion) | Outside scope | Per policy | Owner policy |
| RR12 | Host residue: Safari/WebKit cache, unerased SSD blocks, operator's own copies | Outside our process | Use Chrome per-job profile | FileVault, decision 10, V-G4 |

## V-J What the owner should supply

1. 5-10 representative clips of real input types (phone/bodycam/dashcam/CCTV; day + night; 4K/HDR if used), 30-60 s, plus one
   real GPS-tagged phone/GoPro/dashcam file for V-D.
2. Permission to label 3-5 of them (or labels: face/head/plate boxes every 10th frame, ~2-4 h, PDT).
3. Whatever is known of the downstream audit: tools, checks, pass criteria, preferred format/codec/fill style.
4. Remaining open items O1-O4 (ARCHITECTURE §20), especially overlays/OSD (O3).
5. Access to the actual air-gapped target Mac (or its exact model/macOS/browser versions) for V-F and V-G.

## V-K Batch operation, ETA and resilience (decisions 1, 2, 11)

| Test | Pass criterion |
|---|---|
| Web-only run: stick with 3 SV clips → setup → batch → overnight stages → review → render → verify → export | No CLI used; outputs on the stick; queue/progress/logs visible throughout |
| ETA accuracy | Predicted vs actual per stage and total: ±25 % after `bench`, ±15 % after 5 history runs (R-34); finish clock time shown before start |
| Crash resilience | `kill -9` worker during detect, render and verify, and a reboot mid-batch: stages resume/re-run, outputs valid, no duplicate or lost work |
| Cancel / retry | Cancel takes effect < 2 s; retry re-runs the stage and its downstream; job status follows CONTRACTS §3 |
| Switches | detect off, motion off, both off: stages `skipped`, ETA ≈ ingest only, review/render/verify/export work (R-35) |
| CLI parity | `redact run` on the same files produces identical plans/hashes as the web batch (same library) |
