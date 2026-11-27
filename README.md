# videoredact

> **NON-COMMERCIAL DEMO.** This build bundles face-detection weights (InsightFace SCRFD) licensed for
> non-commercial research use only, and models trained on datasets with non-commercial terms. Do not use this
> tool, its outputs pipeline or its bundle for any commercial purpose. Full licence list at the end.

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
- **export**: gated. It needs a current verify report that is not FAIL, every P0 item resolved and every P1 item visited. It writes only `<name>.mp4` to the stick.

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

## Known limitations (honest, as of this build)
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
  - the `sandbox-exec` network-deny profile from ARCHITECTURE section 18
  - a `redact selftest` command (`install.sh` runs a smoke test instead)
- **Experimental classes:** licence plates and text are experimental. Screens/monitors can only be redacted with manual regions.
- **Fixed 32 px pixelation blocks.** Very large close-up faces (600+ px) keep about 18 cells across and may remain recognisable. Use the solid style or a larger block size for close-ups.
- **Purge is a plain delete.** It does not securely overwrite; it relies on FileVault full-disk encryption.
- **Review items are hints, not a guarantee.** They help the operator find faces they may want to redact; what is redacted is the operator's decision.
- **`fast` preset misses small/distant faces** in crowds (see the preset note above).
- **Local server only:** one machine, one user. The web app is a local tool, not a hosted service.

## Licences
Generated from `licenses.json` by `scripts/gen_license_table.py`. A unit test keeps this table in sync. The web app's
**Licences** page serves the same list from `GET /api/licenses`.

<!-- licenses:begin (generated by scripts/gen_license_table.py) -->
**NON-COMMERCIAL DEMO. This build bundles InsightFace SCRFD weights that are licensed for non-commercial research use only, and models trained on datasets with non-commercial terms. Do not use this tool, its outputs pipeline or its bundle for any commercial purpose. ffmpeg is GPL-3.0, so the bundle as a whole is distributed under GPL-3.0 terms (source: this repository).**

| Component | Kind | Version | Licence | Non-commercial | Used for | Source |
|---|---|---|---|---|---|---|
| SCRFD-10G (det_10g.onnx, InsightFace buffalo_l) | model | buffalo_l | InsightFace pretrained models: non-commercial research use only (code MIT) | **yes** | default face detector (pipeline) | https://github.com/deepinsight/insightface/tree/master/model_zoo (file fetched from https://huggingface.co/public-data/insightface) |
| RTMO-m body7 640 (rtmo-m_16xb16-600e_body7-640x640-39e78cc4_20231211) | model | 20231211 | Apache-2.0 | **yes** | head-box recall fallback for faces | https://github.com/open-mmlab/mmpose/tree/main/projects/rtmo (ONNX from https://download.openmmlab.com) |
| YuNet 2023mar (face_detection_yunet_2023mar.onnx) | model | 2023mar | MIT | **yes** | independent post-render validator (verify) | https://github.com/opencv/opencv_zoo/tree/main/models/face_detection_yunet |
| YOLOv9-t licence plates (yolo-v9-t-640-license-plates-end2end.onnx) | model | assets release | MIT (repository); YOLOv9 lineage GPL-3.0 |  | experimental licence-plate class | https://github.com/ankandrew/open-image-models |
| SFace 2021dec (face_recognition_sface_2021dec.onnx) | model | 2021dec | Apache-2.0 |  | optional person grouping (later milestone) | https://github.com/opencv/opencv_zoo/tree/main/models/face_recognition_sface |
| Apple Vision framework | system | macOS | Apple macOS software licence (system component, not redistributed) |  | experimental text/document class | https://developer.apple.com/documentation/vision |
| ffmpeg / ffprobe 9.1 (Martin Riedl static arm64 build) | binary | 9.1 | GPL-3.0 (built with --enable-gpl --enable-version3, libx264, libx265) |  | probe, proxy, verify decoding | https://ffmpeg.martin-riedl.de (source: https://ffmpeg.org) |
| ExifTool (Image-ExifTool) | binary | 13.64 | Perl Artistic License / GPL-1.0-or-later (same terms as Perl) |  | metadata audit in verify | https://exiftool.org |
| uv | binary | 0.13.9 | Apache-2.0 OR MIT |  | installer only | https://github.com/astral-sh/uv |
| CPython 3.12 (python-build-standalone) | binary | 3.12 | PSF-2.0 (bundled libraries: OpenSSL Apache-2.0, others per distribution) |  | runtime | https://github.com/astral-sh/python-build-standalone |
| av (PyAV) | python | 19.0.2 | BSD-3-Clause (wheel bundles FFmpeg libraries, LGPL/GPL per build) |  | decode/encode | https://github.com/PyAV-Org/PyAV |
| opencv-contrib-python-headless | python | 5.1.0.95 | Apache-2.0 (wheel bundles FFmpeg LGPL and other third-party libraries) |  | YuNet, optical flow, CSRT tracker | https://github.com/opencv/opencv-python |
| onnxruntime | python | 1.32.0 | MIT |  | SCRFD/RTMO/plates on CoreML EP | https://github.com/microsoft/onnxruntime |
| numpy | python | 2.5.5 | BSD-3-Clause |  |  | https://numpy.org |
| scipy | python | 1.18.1 | BSD-3-Clause |  | tracking (Hungarian) | https://scipy.org |
| fastapi | python | 0.165.0 | MIT |  | web server | https://github.com/fastapi/fastapi |
| starlette | python | 1.10.0 | BSD-3-Clause |  |  | https://github.com/encode/starlette |
| uvicorn | python | 0.54.0 | BSD-3-Clause |  |  | https://github.com/encode/uvicorn |
| pydantic / pydantic-core | python | 2.14.4 / 2.50.5 | MIT |  | contracts | https://github.com/pydantic/pydantic |
| pyobjc-core, pyobjc-framework-{Cocoa,CoreML,Quartz,Vision} | python | 13.0 | MIT |  | Apple Vision text | https://github.com/ronaldoussoren/pyobjc |
| anyio | python | 4.16.0 | MIT |  |  | https://github.com/agronholm/anyio |
| h11 | python | 0.16.0 | MIT |  |  | https://github.com/python-hyper/h11 |
| click | python | 8.5.1 | BSD-3-Clause |  |  | https://github.com/pallets/click |
| idna | python | 3.20 | BSD-3-Clause |  |  | https://github.com/kjd/idna |
| flatbuffers | python | 25.12.19 | Apache-2.0 |  |  | https://github.com/google/flatbuffers |
| protobuf | python | 7.36.2 | BSD-3-Clause |  |  | https://github.com/protocolbuffers/protobuf |
| packaging | python | 26.3 | Apache-2.0 OR BSD-2-Clause |  |  | https://github.com/pypa/packaging |
| typing-extensions | python | 4.16.0 | PSF-2.0 |  |  | https://github.com/python/typing_extensions |
| typing-inspection, annotated-types, annotated-doc | python | 0.4.5 / 0.8.0 / 0.0.7 | MIT |  |  | https://github.com/pydantic |
| opentelemetry-api | python | 1.45.2 | Apache-2.0 |  | onnxruntime dependency (no telemetry is configured or sent) | https://github.com/open-telemetry/opentelemetry-python |
| pygments | python | 2.21.0 | BSD-2-Clause |  | pytest dependency | https://pygments.org |
| pytest, pluggy, iniconfig | python | 9.2.0 / 1.7.0 / 2.3.1 | MIT |  | tests | https://pytest.org |
| httpx, httpcore, certifi | python | 0.28.1 / 1.0.9 / 2026.11.20 | BSD-3-Clause / BSD-3-Clause / MPL-2.0 |  | tests (FastAPI TestClient) | https://github.com/encode/httpx |
| WIDER FACE (val subset) | data |  | CC BY-NC-ND 4.0 | **yes** | local recall evaluation only; never committed or distributed | http://shuoyang1213.me/WIDERFACE/ |
| Sample videos (Wikimedia Commons, Mixkit) | data |  | CC0 / public domain / CC BY-SA 3.0-4.0 / Mixkit Free License, per file |  | local testing only; never committed or distributed | docs/research/sample-videos.md |
| Synthetic test fixtures | data |  | same as project |  | tests; generated, never committed as video | tests/fixtures/make_fixture_job.py |
<!-- licenses:end -->
