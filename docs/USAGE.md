# Using videoredact

Technical guide: how the pipeline works, how to install and run it, the CLI, and deploying to an air-gapped Mac.
For the overview see the [README](../README.md). See also [LIMITATIONS.md](LIMITATIONS.md), [LICENSES.md](LICENSES.md),
and the design docs ([ARCHITECTURE.md](ARCHITECTURE.md), [REQUIREMENTS.md](REQUIREMENTS.md), [CONTRACTS.md](CONTRACTS.md),
[VALIDATION_PLAN.md](VALIDATION_PLAN.md)).

> **NON-COMMERCIAL DEMO.** This build bundles face-detection weights (InsightFace SCRFD) licensed for
> non-commercial research use only, and models trained on datasets with non-commercial terms. See [LICENSES.md](LICENSES.md).

## Overview

Offline video redaction for an M1/M2 Mac. You copy videos off a USB stick, let the machine detect and track faces
overnight, review and correct the result in a local web app the next morning, and export pixelated copies back to
the stick. Nothing leaves the machine. The server binds to 127.0.0.1 only and needs no network.

Pipeline per video: `ingest → motion → detect → track → plan → (review) → render → verify → export`.
- **ingest**: a resumable, hashed copy of the source into the work folder, plus a frame index and a CFR preview proxy.
- **detect**: SCRFD-10G faces on full frames and tiles, with RTMO-m head boxes as a fallback. Licence plates and text are experimental.
- **track**: links detections into objects. It never links across a shot cut.
- **plan**: an editable `plan.json` with a keyframed box per object, plus a review queue.
- **render**: ffmpeg/VideoToolbox. The review preview shows exactly the frame that gets rendered.
- **verify**: an independent check of the output.
  - frame count and PTS
  - every planned box painted and pixelated
  - fidelity outside the boxes
  - container/metadata whitelist via exiftool
  - a byte scan for source strings
  - the audio policy
  - a re-detection with YuNet, a different detector family
- **export**: gated. It needs a current verify report that is not FAIL (or an explicit, audited "Export anyway" override), every P0 item resolved and every P1 item visited. It writes only `<name>.mp4` to the stick.

## Quick start (development Mac)

```sh
scripts/install_deps.sh            # once, online: uv, CPython 3.12, wheels, ffmpeg 9.1, exiftool, models (all SHA-pinned)
bin/redact serve                   # starts the web app + worker on 127.0.0.1 and opens Chrome with a session token
```

`serve` ends by itself (stopping the worker; a running stage is re-queued) when you quit the Chrome it opened, or about 10 s after the last app tab is closed. Keep the tab open while a batch runs overnight.

`bin/redact serve --port 8730 --no-browser` prints the tokenised URL instead of opening a browser, and then runs until ^C. Environment:
- `VIDEOREDACT_ROOT`: where `vendor/`, `models/` and `.venv/` live. Defaults to the checkout.
- `VIDEOREDACT_WORK`: the work folder. Defaults to `~/RedactWork`. It needs roughly 3x the source size free.
- `VIDEOREDACT_VOLUMES`: a folder whose subfolders stand in for mounted sticks, for demos and tests. Defaults to `/Volumes`.

For a quick try without a stick, the setup screen offers a read-only **Sample videos** source (the project's `samples/` folder, or `$VIDEOREDACT_SAMPLES`) and selects it by default until you pick another volume. It is never offered as an export destination. To try export without a stick, pick **Local exports (test)** as the destination: it writes to the project's `exports/` folder (or `$VIDEOREDACT_EXPORTS`), which is gitignored. On the air-gapped machine, export to the stick instead.

Path policy: the web API only reads sources under `/Volumes`, the `VIDEOREDACT_VOLUMES` folders and the work root (not `$HOME`), lists only video files and folders, and exports only to `/Volumes` or `VIDEOREDACT_VOLUMES` folders.

Session token: the token is printed once, in the single launch URL line, and is not logged elsewhere. The launch URL is also visible in the launched browser's command line, so run the tool, and the browser it launches, on an air-gapped single-user machine.

### Overnight workflow (web app)
1. **New batch**: pick the stick, then tick the videos. Settings:
   - preset: fast / balanced / thorough. **`balanced` is the default and is the right choice for anything with crowds.** `fast` is only for close-up or few-people footage: an audit found it leaves many small or distant faces (and occasionally a medium one at the edge) unredacted in crowd footage.
   - classes
   - threshold
   - merge duplicates: when one person gets several overlapping face/head objects, the weaker ones are merged into the most reliable one (default: 60 % overlap; lower merges more, 0 turns it off)
   - pixelate or solid
   - keep or drop audio

   The footer predicts the processing time and the finish clock time before you start.
2. **Start batch**. The **Queue** shows per-stage progress live. You can leave it running overnight.
3. Next morning, **Review**:
   - toggle objects on or off, and drag boxes or keyframes
   - draw regions: static / keyframed, *follow scene* (moves with the camera) or *follow object* (tracked)
   - work through the review queue (P0 blocks the export, P1 must be visited)
4. **Output** tab: **Render + verify**, read the verify report, then **Export to destination**.

### Manual-only flow
Tick *Skip object detection* and *Skip motion analysis* in the settings. Ingest and an empty plan take seconds. You then
draw every region yourself. Keyframes are linearly interpolated. A moving region gets a safety margin of up to its own
size between keyframes, so add keyframes for tight boxes.

### CLI
```sh
bin/redact estimate clip.mp4 [--preset fast]       # predicted processing time
bin/redact run clip.mp4 [--manual] [--preset ...]   # create a batch and run the overnight stages now
bin/redact new clip.mp4 ; bin/redact ingest|motion|detect|track|plan|render|verify <job>
bin/redact export <job> /Volumes/STICK [--name out] [--report]
bin/redact status | log <job> | purge <job> --yes | licenses | bench | worker [--drain]
```

## Deployment to an air-gapped Mac
On the online development Mac, after `scripts/install_deps.sh`:
```sh
scripts/deploy_to_usb.sh /Volumes/STICK/videoredact-deploy
```
This writes three files:
- `videoredact-bundle.tar`, about 500 MB. It holds the committed code (HEAD), the bundled CPython, the wheels, ffmpeg/ffprobe, exiftool, uv, the models and a SHA256SUMS file.
- its `.sha256`
- `install.sh`

It leaves out samples, work folders, prototypes and the dev venv. On the target Mac (arm64, macOS 14 or later):
```sh
/Volumes/STICK/videoredact-deploy/install.sh ~/Applications/videoredact
~/Applications/videoredact/videoredact/bin/redact serve
```
`install.sh` then does the following:
1. verifies the tarball and every file in it
2. unpacks it
3. removes the quarantine xattrs
4. checks the ffmpeg signature (a warning only)
5. builds `.venv` offline from the bundled wheels
6. runs a smoke test: version, licences, and a 2-second synthetic manual-flow job through ingest and plan

