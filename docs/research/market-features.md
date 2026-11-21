# Market feature survey: video redaction systems

Method: web search + fetch of vendor pages, press releases, SWGDE guidance (Nov 2026). Vendor claims are marketing and mostly unverified; "?" = not found in sources, NOT "absent". No vendor publishes independently verified detection accuracy.

Legend: Y = advertised, ~ = partial/indirect, N = not advertised/explicitly manual, ? = unknown.

## 1. Feature matrix

Columns: VER = Veritone Redact; AXN = Axon Redaction Assistant/Studio (Evidence.com); CG = CaseGuard Studio; SH = Sighthound Redactor; PIM = Pimloc Secure Redact; MOT = Motorola CommandCentral Evidence/DEMS (WatchGuard REDACTIVE legacy); GEN = Genetec Clearance; PRM = Adobe Premiere (manual NLE workflow); OSS = deface and similar scripts.

| Feature | VER | AXN | CG | SH | PIM | MOT | GEN | PRM | OSS |
|---|---|---|---|---|---|---|---|---|---|
| Faces | Y | Y | Y | Y | Y | Y | Y (detect, then manual fix) | ~ (AI object mask, new) | Y (deface: only class) |
| Heads (non-frontal) | Y (no visible face needed) | Y | ? | Y | ? | ~ | ? | ~ | N |
| Persons/bodies | ~ | ~ | ? | Y | ~ | Y | ? | ~ | N |
| License plates | Y | Y | Y | Y | Y | Y | ? (no auto-plate found) | N | N |
| Screens | ? | Y | Y | Y | Y (dedicated) | Y | ? | N | N |
| Documents / on-screen text / PII (OCR) | ? | ? | Y | Y (IDs, documents) | Y (scene-text, documents) | Y (e.g. driver licences) | N | N | N |
| Tattoos | N | ? | ~ (detect as enhancement tool only) | ? | ? | ? | N | N | N |
| Vehicles | Y | ? | ? | Y | ? | Y | ? | ~ | N |
| Custom/user-drawn objects | Y | Y | Y | Y | Y (tracked) | Y | Y (manual masks) | Y (manual) | ~ |
| Auto-follow of manual regions | Y (define at one timestamp) | Y | Y | Y | Y | Y | ~ | ~ (loses subject on fast motion/occlusion; restart by hand) | N |
| Audio: mute / tone / bleep | Y | Y | Y | Y (mute/scramble/beep) | Y | Y | Y | Y (manual) | ~ (deface drops audio by default; `--keep-audio` passes it through UNREDACTED) |
| Audio: transcript/keyword driven | Y (keyword search, 64 languages) | ? | Y (auto-transcribe, speakers, names/emails/card nos.) | Y (transcription) | Y (NER on audio) | Y (AI transcription) | ? | N | N |
| Audio: voice masking/scramble | Y (Oct 2025) | ? | ? | Y | ? | Y | ? | ~ | N |
| Style: blur | Y | Y | Y | Y | Y | Y | Y | Y | Y |
| Style: pixelate/mosaic | ? | ? | Y | Y | ? | ? | ? | Y | Y |
| Style: solid/blackfill | Y | Y | Y | Y | Y | Y | Y | Y | Y |
| Style: outline/other | ? | ? | ? | ? | ? | ? | ? | ? | Y (image replace) |
| Inverse redaction (keep only X visible) | Y (inverse blur, Oct 2025) | ? | ? | ? | ~ (unredact selected people, rest stay redacted) | ? | Y ("scene redaction") | ~ | N |
| Bulk / batch | Y | ~ | Y | Y (server tiers) | Y (SaaS/API) | ~ | ~ | N | Y (scripting) |
| Review: per-object toggle | Y | Y (confirm each auto-box) | Y | Y | Y | Y | Y | N | N |
| Review: confidence thresholds | ? | ? | ? | ? | ? | ? | ? | N | Y (`--thresh`) |
| Review: timeline UI | Y | Y | Y | Y | Y | Y | Y | Y | N |
| Approval/status workflow | Y (status tags) | ~ | ? | ? | ~ | Y | ~ | N | N |
| Redaction reasons / exemption log | ? | Y (agency-configured, exported) | ? | ? | ? | Y (reason per mask) | ? | N | N |
| Audit log / chain of custody | Y | Y (every action logged) | ? | ? | Y (Sept 2025 chain-of-custody) | Y (uneditable per-redaction log) | ~ | N | N |
| Export formats | ? | via Evidence.com | multi | multi | ? | ? | ? | any | ffmpeg-supported |
| Metadata handling documented | ? | ? | ? | ? | ? | ? | ? | N (operator's job) | ? |
| On-prem / offline | N/? (cloud-native, AWS) | N (cloud platform) | Y ("all work performed locally") | Y (desktop, on-prem, air-gapped) | ~ (SaaS/API; on-prem unverified) | ~ (cloud DEMS; on-prem VideoManager) | ~ (Security Center) | Y | Y |
| Claimed time savings | ? | up to 70% (81% in one pilot) | ? | ? | ? | ? | ? | n/a | n/a |

Takeaways:
- Table stakes: faces, plates, screens, auto-tracking, per-object toggle, timeline, blur/black, mute/tone, audit log.
- Differentiators: head detection, transcript-driven audio redaction with NER, voice scrambling, inverse/scene redaction, scene-text OCR, exemption logs.
- Nobody publishes confidence-threshold UX, metadata-scrubbing guarantees, or an automated post-export verification pass. These gaps fit our "audited by an independent pipeline" setting.
- Only CaseGuard and Sighthound clearly advertise offline/air-gapped use among commercial tools.

## 2. Operator complaints / sources of toil

Evidence is mostly vendor marketing about competitors' pain, plus SWGDE; treat as directional.
1. Manual NLE workflow (Premiere etc.): per-subject keyframing; tracker loses subject on fast motion/occlusion, requiring manual reposition and restart "often multiple times per video"; infeasible for hundreds of hours (Adobe community thread; blur.me comparison).
2. Review burden persists after AI: vendors say to manually verify every frame for legal use (blur.me); Axon's design is "confirm each box", so review stays linear in footage length despite claimed 70% savings.
3. Reviewer fatigue: a single missed frame can expose a name or plate (Facit failure-consequence article).
4. Over-redaction: false positives and redacting people who should be visible (e.g. officers) waste time and draw FOIA complaints (RI state complaint, ri.gov press 40670).
5. Tracking drift: poorly placed or non-following masks leave partial faces (vendor blogs, SWGDE).
6. Identity bookkeeping: same person after occlusion gets a new ID so decisions repeat (inferred; inverse/scene redaction exists to cut this).
7. Audio is a separate slow path: transcript prep, name spotting, ensuring the mute covers the whole identifying word (SWGDE recommends requestor-supplied transcript).
8. Documentation: SWGDE wants a redaction worksheet (date, filename, in/out timecodes, filter, exempt info, output name); exemption logs exist because agencies otherwise write them by hand.
9. Metadata: "no single tool reports all metadata" (SWGDE), so multiple tools needed.
10. Cloud upload friction/CJIS pushes agencies to local tools (CaseGuard, Sighthound marketing).
11. Licensing: Axon Redaction Assistant is a paid add-on; Sighthound pricing not public.
12. Compute time of deep detectors on modest hardware (inferred).

## 3. Known failure modes that QA/audit catches

Sources: SWGDE 18-M-001 v2.2 (2024-08); Facit failure article; VIDIZMO legal/ethical blog (vendor anecdotes, unverified); Mixpeek PII guide; blur.me; SPIE J. Electronic Imaging 26(5) 051406 survey. "(inf.)" = our engineering inference, no source found.

| # | Failure | Mechanism / what audit finds | Mitigation implied |
|---|---|---|---|
| F1 | Missed frames at track start/end | Detector needs evidence; object enters/leaves partially visible; track confirmed late, dropped early (inf.; SWGDE: adjust mask whenever subject becomes visible) | Backward/forward track extension, N-frame padding both ends, gap merging |
| F2 | Detector flicker | Confidence oscillates near threshold; 1-frame gaps expose identity (inf.; Facit: single frame suffices) | Hysteresis (low to continue, high to start), gap fill up to K frames, interpolation |
| F3 | Occlusion re-entry | Subject hidden then reappears; tracker lost (SWGDE/Adobe: tracking fails on occlusion) | Long-gap association/re-ID; conservatively redact occlusion interval; flag long gaps |
| F4 | Reflections | Face in mirror for 3+ s (VIDIZMO anecdote); phone screens in background (Facit) | Whole-frame detection incl. reflections; region rules; review checklist |
| F5 | Small/far/profile/masked faces | Detectors weak at small sizes and angles; "partially covered, fast motion" (vendors); head detection exists for this | Head+person detectors; tiled/hi-res inference; lower thresholds for small objects |
| F6 | Fast motion / blur | Detector fails, tracker drifts (Adobe, blur.me) | Dense sampling, flow-bridged tracks |
| F7 | Reversible/weak obscuring | Light blur, small mosaic cells, pitch-shifted audio may be reversible; heavy Gaussian blur may still leak identity to ML; closer subjects need stronger filtering (SWGDE) | Strong scale-relative default, solid fill for faces/plates, no pitch-only audio, reversal test |
| F8 | Mask too tight / misplaced | Hair, ears, plate edges leak (vendor blogs) | Box margin, min size, smoothed motion |
| F9 | Leftover metadata | GPS, device serials, creator, dates survive re-encode unless stripped (Mixpeek; SWGDE) | Re-encode from decoded frames, `-map_metadata -1`, allow-list, post-export scan with 2+ readers |
| F10 | Thumbnails / cover art | Embedded poster frame/attached pic holds unredacted frame (inf.) | Strip attachments; map only wanted streams |
| F11 | Unredacted audio | Names spoken while video redacted (VIDIZMO anecdote); mute shorter than identifying word (Mixpeek) | Mandatory audio decision; word timestamps; padded windows |
| F12 | Weak audio redaction method | Silence mistaken for original; pitch shift reversible (SWGDE) | Tone/bleep over silence; reject pitch-only |
| F13 | Extra streams | Extra audio tracks, subtitles, data/timecode tracks, chapters carry source content (inf.; SWGDE on rewrapping) | Explicit stream whitelist |
| F14 | Residual container data | Stream-copied output ("byte-identical = copied, not re-encoded", Mixpeek), sidecars, free atoms, trailing data (inf.) | Never `-c copy` video; re-parse output; compare with source |
| F15 | Misaligned overlay | Mask on proxy not full-res; fps/timestamp mismatch, VFR (SWGDE: match resolution/fps/sample rate) | Render from same decoded frames; frame-accurate index |
| F16 | Reviewer fatigue | Tracks approved unwatched (Facit) | Risk-focused review, export gating |
| F17 | Over-redaction | Legal challenges, rework (RI complaints) | Per-class policy; secondary to leaks |
| F18 | Provenance gaps | SWGDE: hash source, working copy, output; keep worksheet | Hash chain + JSON manifest |
| F19 | Silent model/version drift | Updated detector changes output (inf.) | Pin model hashes in manifest |

## 4. Requirements for OUR tool

Context: offline macOS; CLI pipeline + localhost web UI; independent audit of output; operator time scarce; zero leaks > over-redaction.

### MUST
- R-01 Fully offline: no network at runtime, models bundled and hash-pinned; test that fails on any socket use. Rationale: air-gap; few competitors do this.
- R-02 Detect faces, heads, persons (person fallback for small/profile), plates, screens in one run. Rationale: F5.
- R-03 Temporal track model with IDs, gap bridging, hysteresis, N-frame pad at both ends, interpolation. Rationale: F1-F3 are the likeliest audit findings.
- R-04 Safety-first defaults: low thresholds, box margin, strong fixed obscuring (solid or scale-relative strong blur/pixelate); no reversible filters. Rationale: F7, F8.
- R-05 Always re-encode from decoded frames; never stream-copy video. Rationale: F14.
- R-06 Output stream whitelist; strip all metadata, thumbnails, attachments, extra audio/subtitle/data/chapter streams unless explicitly allowed. Rationale: F9, F10, F13.
- R-07 Audio is a mandatory per-file decision: keep (explicit flag) / mute / tone / transcript-driven; refuse silent pass-through for files with speech unless flagged. Rationale: F11; deface-style pass-through is a leak vector.
- R-08 Review UI: timeline, per-track redact/keep toggle, add/resize/remove regions, frame step, jump to next uncertain event. Rationale: table stakes.
- R-09 Export gated: every track resolved (accepted, rejected, or policy auto-accepted) and risky segments visited; state persisted. Rationale: F16.
- R-10 Manual region with auto-follow forward and backward, visible track-lost marker. Rationale: all vendors; F3.
- R-11 Per-job manifest: SHA-256 of source/working/output, tool and model versions, parameters, every track and operator action with timestamps, output stream list; append-only hash-chained audit log. Rationale: F18, SWGDE, chain of custody.
- R-12 Post-export self-audit: re-run detectors on OUTPUT at a more sensitive threshold and fail on residual hits; re-parse container and list streams/metadata with 2+ readers; pass/fail report. Rationale: no vendor documents this; independent auditor will do the same.
- R-13 Simple idempotent, resumable CLI steps: `ingest`, `detect`, `review`, `render`, `audit`, plus `run` for unattended draft. Rationale: simplicity.
- R-14 Frame-accurate handling of VFR, rotation tags, anamorphic, interlaced; test corpus. Rationale: F15.

### SHOULD
- R-15 Risk-ranked review queue: auto-accept long high-confidence tracks; surface short, low-confidence, gap-bridged, small, edge-of-frame tracks first; one-key accept/reject; "same person" merge. Rationale: toil 2, 6.
- R-16 Inverse redaction ("keep selected people/regions, redact everything else"), conservative for unclassified content. Rationale: Veritone/Genetec parity; cuts identity toil.
- R-17 Re-ID across occlusion/re-entry within a clip so one decision covers one identity. Rationale: F3, toil 6.
- R-18 Offline ASR with word timestamps; keyword/regex/NER suggestions; padded windows; transcript view in UI. Rationale: F11; parity with Veritone/CaseGuard/Pimloc.
- R-19 Versioned, hashed policy profile (classes, thresholds, style, margins, audio policy). Rationale: repeatability, audit.
- R-20 Redaction reason tag per track; CSV/JSON export in SWGDE-worksheet shape. Rationale: Axon/Motorola parity; documentation toil.
- R-21 Batch queue over directories, resumable; Apple Silicon acceleration (Core ML/Metal) with CPU fallback. Rationale: throughput.
- R-22 Reversibility check in `audit` (variance/entropy of redacted regions, naive deblur attempt). Rationale: F7.
- R-23 Screen/document detection plus OCR with redact-by-regex for visible text. Rationale: competitors ship it; screens are a common leak.

### COULD
- R-24 Reflection heuristics (flag detections in glass/mirror regions). Rationale: F4; no vendor automates it.
- R-25 Voice scrambling (not pitch-only) as audio style. Rationale: vendor parity; SWGDE caution.
- R-26 Outline/labeled-box style, image replacement. Rationale: cosmetic.
- R-27 Vehicle, tattoo, custom-object detector plug-ins (hash-pinned). Rationale: after core classes proven.
- R-28 Two-person review / sign-off states. Rationale: policy needs.
- R-29 Audit-report contact sheet: random frames plus lowest-confidence frames. Rationale: cheap second look.

### WON'T (for now)
- R-30 Cloud/SaaS processing, accounts, telemetry, auto-update. Rationale: air-gap.
- R-31 Live/real-time redaction; multi-user server with RBAC, case management, sharing. Rationale: single localhost operator.
- R-32 Facial recognition / identity matching to named persons. Rationale: privacy risk; in-clip appearance re-ID suffices.
- R-33 Still-image and PDF redaction. Rationale: video scope.
- R-34 Model training UI. Rationale: scope.

## 5. Biggest risks
1. Detector recall is the ceiling and no vendor publishes it: build our own labeled corpus and per-frame recall metrics (small, profile, occluded, reflection) before trusting defaults.
2. Temporal gaps (F1-F3) will dominate audit findings; invest in track logic and the output re-scan (R-12).
3. Container leaks (F9, F10, F13, F14) are cheap to prevent but commonly missed; whitelist-only by default.
4. Audio is the second leak channel; no silent pass-through default.
5. Operator fatigue turns "approve all" into the norm unless review is risk-focused and gated (R-09, R-15).
6. Mac compute: higher-recall settings (tiling, small-object) are slow; benchmark early.

## Sources
- Veritone: veritone.com/redact; Oct 2025 press release "Veritone Unveils New AI-Powered Features to its Redact Solution"; AWS Marketplace listing prodview-rffb7cy5czdhw.
- Axon: axon.com/products/axon-redaction; axon.com blog "faster-smarter-redaction-axon-launches-new-features" (Oct 2024); Police Magazine "Axon launches first advanced AI-powered redaction tool".
- CaseGuard: caseguard.com/faq, caseguard.com/evidenceguard; G2 CaseGuard Studio; caseguard.com/articles/caseguard-vs-premiere-pro.
- Sighthound: sighthound.com/products/redactor; sighthound.com/legal-foia-evidence-review; Redactor v7 release news.
- Pimloc Secure Redact: Milestone partner page; SDMmag chain-of-custody and scene-text articles; SecurityInfoWatch NER audio release.
- Motorola: motorolasolutions.com blog "ai-redaction-law-enforcement"; CommandCentral DEMS/Evidence brochures; officer.com REDACTIVE listing (older, status uncertain).
- Genetec: genetec.com/product-releases/genetec-clearance-scene-redaction; genetec.com blog "static vs dynamic privacy masking"; Genetec BWC redaction video.
- Adobe/NLE: helpx.adobe.com object-masking; Adobe community thread "obscure a face in 100s of hours of interview vids"; blur.me redaction comparison; PremiumBeat tutorial. No NICE-specific redaction material was found.
- Open source: github.com/ORB-HD/deface (and bnomis/deface), PyPI "deface"; OpenVINO Real Time Face Anonymizer; PeekingDuck privacy_protection_faces. brighter AI Redact: no open-source release found; brighter AI is commercial (e.g. Milestone XProtect Video Anonymization).
- Standards/research: SWGDE 18-M-001 Video and Audio Redaction Guidelines v2.2 (2024-08); SPIE J. Electronic Imaging 26(5) 051406.
- Failure/QA: facit.ai "legal and operational consequences of redaction failure"; vidizmo.ai "legal and ethical implications of redaction"; mixpeek.com PII redaction guide; ri.gov press 40670.
