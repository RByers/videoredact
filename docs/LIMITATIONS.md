# Known limitations

Back to the [README](../README.md) or the [usage guide](USAGE.md).

- **Unredacted faces in the output are normal.** The operator chooses which faces to redact; faces left visible
  are a deliberate choice, not an error. Verify therefore only gates on deterministic checks (frame count,
  timestamps, every planned box painted, pixelation cells, container/metadata whitelist, audio policy, encoder
  signatures and GPS strings in the bytes). The heuristic checks are advisory: they run and report, but never fail,
  warn or block export:
  - **redetect:** the independent YuNet validator (score 0.2) lists faces not covered by a redaction box in
    `verify/report.json` → `validator.informational`. Many are faces the operator chose to keep; at this threshold
    it also flags hands, bottles, jackets and test patterns.
  - **fidelity:** outside-box PSNR.
  - **bytescan source strings:** source tag values or file names found in the output bytes. These have false
    positives, e.g. a WebM remuxed from an MP4 whose `COMPATIBLE_BRANDS` matches our own MP4 header.
- **Fragmented head tracks.** The head fallback (off by default; turn it on under Faces in the settings) produces many short tracks: 24 objects on an 8 s single-person clip. Many review items are "track lost" for a face that a face track already covers.
- **Crowds over-redact.** Crowd clips over-redact and generate hundreds of review items, about 450 per 8 s on a dense crowd. On the 10 s stage interview (balanced) the plan has 57 objects (15 face tracks, 42 audience/speaker head tracks) and 102 review items, of which only 6 are P1 (must be visited) and the rest are P2/P3 hints. Detect took 154 s, against a predicted ~135 s.
- **Detection is the slow stage.** Measured on the M1 at 1080p, detect costs about 1 / 2 / 3 machine-minutes per video-minute for fast / balanced / thorough with faces only, and about 4 / 7 at balanced / thorough with the optional head fallback on (SCRFD faces on the Neural Engine and RTMO heads on the GPU run concurrently), so 10 minutes of 1080p takes about 20 minutes at balanced and about 35 at thorough by default (4K costs about 4x). Set `VIDEOREDACT_SCRFD_ACCEL=gpu` to run SCRFD on the GPU instead (about 2.5-3x slower; exact fp32 scores). The ETA model uses these numbers, and `bin/redact bench` re-measures them on the machine. Early in a detect stage the live queue ETA can be far too high until progress settles. Verify (with its YuNet re-detection on CoreML) costs about 1.2 machine-minutes per 1080p video-minute.
- `bin/redact bench` (or the setup screen) calibrates the ETA model on this machine in about 20 s. Estimates work before calibration (built-in defaults) and after it.
- **RTMO on CoreML** crashes on frames with no people. Those frames are re-run on CPU automatically, which is slower.
- **Not implemented:**
  - person grouping (SFace is bundled for later)
  - the `sandbox-exec` network-deny profile from [ARCHITECTURE.md](ARCHITECTURE.md) section 18
  - a `redact selftest` command (`install.sh` runs a smoke test instead)
- **Experimental classes:** licence plates and text are experimental. Screens/monitors can only be redacted with manual regions.
- **Fixed 32 px pixelation blocks.** Very large close-up faces (600+ px) keep about 18 cells across and may remain recognisable. Use the solid style or a larger block size for close-ups.
- **Purge is a plain delete.** It does not securely overwrite; it relies on FileVault full-disk encryption.
- **Review items are hints, not a guarantee.** They help the operator find faces they may want to redact; what is redacted is the operator's decision.
- **`fast` preset misses small/distant faces** in crowds (see the preset note in [USAGE.md](USAGE.md#overnight-workflow-web-app)).
- **Local server only:** one machine, one user. The web app is a local tool, not a hosted service.

