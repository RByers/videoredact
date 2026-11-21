# Design review: REQUIREMENTS / ARCHITECTURE / VALIDATION_PLAN vs prototype evidence

Reviewer stance: independent redaction auditor + approving senior engineer. Scope: the three design docs as of commit `af81457`,
checked against PDT, PRC, PRV, PUI, MF, TO. Severity: **BLOCKER** (design fails the brief as written), **MAJOR** (likely audit
finding, wasted operator time or unbuildable plan), **MINOR**. Status: **Fixed** = applied in this commit; **Open** = debatable,
left for the design owner (no silent change).

## Number checks (all re-derived from the research docs)
- P every frame 376 + ~10 + 1,170 ≈ 1.56 s/frame → 47 min/min (+ plates 106 ms → ~50): **correct**. Staggered P ≈ 20 + 132
  + 195 + 8 + 35 (plates) ≈ 390 ms → ~11.5 min/min: **correct, but [A]** and from a 5-frame, single-clip bench.
- N "~1,670 ms" and "≈450 ms staggered" count SCRFD full + 640 tiles only, while N's quoted recall (95.6%) is SCRFD **multi**
  (incl. 2x tiles, never timed; YuNet's 2x pass costs 4x its tiles). N's cost was understated and D1's "throughput similar" was
  unsupported. **Fixed** (ARCH §6, D1).
- Recall 94.6 / 95.6% uses PRC's lenient rule (≥ 70% of face area covered); at 90% coverage R is 93.2%; V-A's acceptance uses
  95% area. Docs presented the lenient figure as the redaction recall. **Fixed** (R-04, ARCH §6 note).
- Totals 20-25 machine-min/min and "8 h ≈ 20-25 min of 1080p" are arithmetic-consistent with §17's rows. Missing: the
  post-review final verify (re-detection again, ~6.5-9 min/min) sat in the operator's attended path. **Fixed** (incremental, §15).
- PDT's "~45% of tracks are ≤2 dets, max < 0.6" was measured with every-frame detection; under staggered cadence small faces get
  ~3x fewer detections, so the same filter catches far more real faces. **Fixed** (P3 note + sheet).

## Findings

| # | Sev | Location | Issue | Proposed fix | Status |
|---|---|---|---|---|---|
| 1 | BLOCKER | ARCH §11 P1 | "Head boxes with no face track" was a must-visit P1 item. Every back of head / person facing away in a crowd (76-700 tracks per clip, PDT Q3) becomes a blocking visit, though these boxes are already redacted (no leak risk). Makes the ≤ 3 min/min crowd target unreachable | Move to P3 (FP cleanup); P1 items in volume reviewed as one sheet | Fixed |
| 2 | MAJOR | ARCH §6/§5.3 | Staggered cadence (tiles every 3rd, RTMO every 6th) relies on linear interpolation; with bodycam shake / pans a small face moves 10-50 px between keys while its margin is 25% of ~16 px + 8 px. Leak path between detection frames. TO §2.3 proposed a motion margin; ARCH dropped it | `m_motion` = 0.5×key-to-key displacement + global motion on interp/pad frames (normative, golden-tested); full detector set on cut frames and on frames with global motion > 8 px | Fixed ([A], needs V-A) |
| 3 | MAJOR | ARCH §7 | No shot-cut handling. Fragment linking / gap fill (≤ 1.5 s) and CV association can join two different people across a cut; "off" on that object then un-redacts the second person | Ingest writes `cuts`; tracks never link/interpolate across cuts (pads may cross); fault case added | Fixed |
| 4 | MAJOR | ARCH §11 P3, bulk "all P3" | One-click bulk-off of short low-score tracks. PDT Q1: real small faces score 0.3-0.6, so this filter selects real faces; it is the easiest operator-induced leak in the design | Bulk-off only through a thumbnail sheet; off-switched objects re-checked by the validator | Fixed |
| 5 | MAJOR | ARCH §6, V-B1, R-15 | "Different detector" validator is not independent in the default build: without D1 consent it is YuNet multi at 0.2, i.e. the planner's own model at a lower threshold. Shares every blind spot (blur, dark, posters); V-B then over-predicts audit pass | Say so in the report; new decision D13 (NC SCRFD as QA-only validator); acceptance runs add an eval-only reference + lean on blind human audit | Fixed (text) / Open (D13) |
| 6 | MAJOR | ARCH §15 | Final-render verify re-ran full re-detection (~6.5-9 machine-min per video min) after review, in the attended path. 10 min of video = ~1.5 h of waiting before export | Re-detection on the final render is incremental: only frames whose coverage shrank vs the verified draft + P0 frames; (i)-(iv) in full | Fixed |
| 7 | MAJOR | T-04, ARCH §16 | Process leak: the browser caches `/proxy.mp4` ranges, `/thumb/*.jpg`, `/api/frame/*.png` (unredacted faces) in its profile outside the job dir; survives `purge`. Also Spotlight indexing of `~/RedactWork` (source GPS/tags), Time Machine copies, `TMPDIR`, SSD blocks after `rm` | `Cache-Control: no-store`; Chrome with per-job `--user-data-dir`; `.metadata_never_index` + `tmutil addexclusion`; TMPDIR in job; sandbox denies writes outside job/install/DEST; FileVault precondition; V-G4 extended; RR12 | Fixed / Open (D14: Safari) |
| 8 | MAJOR | R-06 AC vs V-A targets | R-06 demanded "leaked frames per GT track = 0" for the unattended chain, contradicting V-A's own ~93-99% `auto` targets (detector recall ~95% is the ceiling) | AC changed to 0 **chain leaks** (frames within ±1.5 s, same shot, of a frame where that face was detected); new V-A metric | Fixed |
| 9 | MAJOR | ARCH §19 | Parallel plan file overlap / late contracts: `cli.py` owned by M0 and M2 but every M1 worker needs a subcommand; review preview needs the renderer's fill function (owned by W4); `detect/*.jsonl`, `frames.json`, verify report, queue items, HTTP API not frozen in M0; no fixture job for the UI worker | M0 freezes all of them, puts `fill_frame()` in `redact/plan/`, per-package `<pkg>/cli.py` dispatch, ships a synthetic fixture job; grouping moved to M4 (SHOULD) | Fixed |
| 10 | MAJOR | ARCH §17, R-20, D9 | Throughput is all [A] from 5 frames of one clip; 20-25 machine-min/min = ~20 min of 1080p per night. Likely too slow for real volume, and no speed-up was planned for test | New P13 experiments in M1-W2, judged by a no-GT "thorough-as-reference" metric: CPU/CoreML concurrency, RTMO full-frame every 2nd frame, batched tiles / YuNet on CoreML, static-camera tile skip, SCRFD-full-only | Fixed (plan) / Open (results, D9) |
| 11 | MAJOR | ARCH §11, V-H | Scan-completion gate (grid every 0.5 s = 120 frames per video min) is unbudgeted; in crowds it alone may exceed 3 min/min. Fast scan "2-4x draft playback" vs per-tile inspection is ambiguous | Define scan as draft playback at 2x with pause-to-click, tiles only on flagged segments; V-H must report scan share | Open |
| 12 | MAJOR | ARCH §11 P0 | Validator residual hits on the draft are blocking P0 items each needing an operator decision. With YuNet 0.2 as validator (23.6% out-area on WIDER) crowds produce many FP hits | Auto-add draft residual hits as default-on objects (fail closed), queue as P2; keep P0 only for final-render residuals. Cost: the validator joins the planner, weakening its independence (#5) | Open |
| 13 | MINOR | R-19 vs ARCH §14 vs V-E | Interlace contradiction: R-19 refuses field-coded interlace, §14 deinterlaces everything, V-E expected H.264 PAFF (field-coded) to PASS | Frame pictures (MBAFF, MPEG-2 frame) → bwdif; field-coded (PAFF) → exit 4 | Fixed |
| 14 | MINOR | V-B2 | "Catch 100% of seeded leaks" is impossible for plan-side seeds (object off, frames deleted): only re-detection sees them, so catch rate ≈ validator recall | Render-side seeds 100%; plan-side ≥ 95% at ≥ 32 px, measured below | Fixed |
| 15 | MINOR | V-A GT | Labelling crowd video every 5th frame is days per clip; targets unmeasurable on crowds | Crowd clips: 1 frame/s + windows around cuts and pans | Fixed |
| 16 | MINOR | V-A cadence target | "No loss > 0.5 pt per bucket" on a few labelled clips is statistically underpowered | Add thorough-as-reference (every frame, no GT) | Fixed |
| 17 | MINOR | ARCH §11 scan | Scan / crowd tiles from the ≤1080p proxy halve 4K face sizes | Server-render scan and tiles from source resolution | Fixed |
| 18 | MINOR | D12 | "Refuse below 3x source" too small for 4K: source + 1080p crf18 proxy (≈0.85x) + draft + final ≈ 3.5x | 4x, and delete draft once final verifies | Fixed |
| 19 | MINOR | D4 | Brief asks for "black/blur"; docs silently replace blur by pixelate | D4 states it: "blur look" = irreversible pixelate over solid; true blur not offered | Fixed |
| 20 | MINOR | §15 vs V-A | Verify flags a hit when < 90% inside a fill; V-A counts a leak below 95% coverage. Two thresholds for the same notion | Align to 95% of the validator box after shrinking it to face size, or document why | Open |
| 21 | MINOR | ARCH §6/§11, RR2 | Reflections / screens / posters (~10% of misses, MF F4) only covered by operator brush + R-23 text (SHOULD). MF R-24 reflection heuristics are absent | Keep v1 as is; add "screen/mirror region" P2 hint once R-23 exists | Open |
| 22 | MINOR | over-engineering | v1 carries a `--draft` vs final render distinction (both VideoToolbox, 0.2 min/min), a hash-chained log as MUST from an untrusted tool, separate crowd-tile and scan views, `deploy --folder`, B2 cross-check renderer | Make any render whose input hashes match "final"; make R-16 a SHOULD; fold crowd tiles into scan zoom; drop `--folder` until an APFS stick is confirmed | Open |
| 23 | MINOR | ARCH §8 | "16% over-redaction" is an upper bound that counts unannotated crowd faces / backs of heads (PRC); docs use it as the FP cost. Real FP share unknown | Measure on V-A video GT (burden metric already exists) | Open |

## Assessment by question
1. **Claims vs data.** Mostly faithful; errors were N's timing, the lenient recall rule and the P3 statistic (all fixed). Every
   video-level claim (cadence, tracking beating static recall, propagation, operator minutes) is still [A].
2. **Leak paths.** Container hygiene is strong (PRV measured, V-D thorough). Gaps were temporal (cuts, motion between staggered
   keys), operator-induced (bulk P3, group off already safe) and process residue (browser, Spotlight, TM). Track start/end is
   covered by bidirectional pads; occlusion by gap fill + `long_gap` flag.
3. **Operator time.** Default-on + risk-ranked review is coherent only if must-visit items are actual leak risks; after #1 they
   are. Crowds remain the risk (#11, #12): V-H must include a ≥ 100 tracks/min clip (added).
4. **Throughput.** 11-25 machine-min/min is plausible but unmeasured; the cheapest wins are concurrency and static-camera
   skipping (P13). The 4K figures (~75 min/min) make 4K an overnight-only path.
5. **Validation.** Seeds and fault injection test the tool well; predicting the external audit depends on D10 (their checklist)
   and on D13. V-B3 (blind human audit) now also samples every shot cut ±3 frames.
6. **Simplicity.** See #22; grouping moved to M4.
7. **Parallel build.** Feasible after #9; the materialisation rule (incl. `m_motion`) is the one contract all of track, plan,
   render, verify and UI depend on, so M0 must land first and be golden-tested in both languages.
8. **Consistency.** Decision count now D1-D14 across all three docs; interlace, R-06, validator wording reconciled.
