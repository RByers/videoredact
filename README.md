# videoredact

> **NON-COMMERCIAL DEMO.** This app bundles face-detection models that are licensed for non-commercial research use
> only. Don't use it, or anything it produces, for commercial purposes. See [docs/LICENSES.md](docs/LICENSES.md).

**videoredact blurs out faces in videos on a Mac, entirely offline.** It's also an experiment: how far can you get on
a specialised, hard problem, in a field you know nothing about, by handing it to a coding agent?

## The experiment

I have no background in video redaction, computer vision or video encoding. Commercial redaction tools are
specialised, expensive products. I wanted to see what a coding agent (Claude Code) could build from a plain-English
description of what I needed.

- **About an hour of my time** got a working app. I described the goal: copy videos off a USB stick, find and track
  faces overnight on an M1 Mac, let me review the result in the morning, and export blurred copies. Claude then
  researched existing products and techniques, collected sample videos, tried out several approaches, wrote a design,
  and built and tested the app. It worked mostly on its own and checked in with me only for a few decisions.
- **About two more hours** of trying it on real footage and asking for changes ("this face was missed", "this is too
  slow", "let me click a face to blur it") turned it into a capable, fairly polished redaction tool.

So about three hours of my time produced the app described below. Claude did nearly all of the work: the research,
design, code, tests and docs, including the files in [docs/](docs/). I set direction and judged the results.

Every prompt I gave, and Claude's replies, are in [prompts/](prompts/README.md): one file per conversation, numbered in
the order they were started (tool calls and Claude's internal reasoning are left out), with a timeline of how they
overlapped and an estimated API cost for each.

The point isn't that this replaces a commercial product. It shows that a narrow, demanding problem that used to need
specialist knowledge, a team and months of work can now be solved well enough to be useful, quickly and cheaply, by
someone who simply knows what they want.

## What the app does

You copy videos to the Mac, start a batch before bed, and the Mac finds and tracks the faces overnight. In the
morning you check its work, fix anything it got wrong, and export blurred copies. Nothing ever leaves the machine:
it needs no internet connection and is built to run on a Mac that is never connected to a network.

### 1. Pick videos and settings, and see how long it will take

![New batch screen: video list, settings, and predicted processing time](docs/screenshots/setup.jpg)

- Choose videos from a USB stick (or the bundled sample clips).
- Choose a speed/quality preset, what to redact (faces, plus experimental licence plates and text), and the style
  (pixelation or solid black).
- Before you start, the app predicts how long processing will take and when it will finish. It learns from this
  Mac's real speed.
- Turn off automatic detection entirely if you'd rather draw every region by hand.

### 2. Let it run overnight

![Queue screen showing each video's progress through the stages](docs/screenshots/queue.jpg)

- A background worker takes each video through its steps: copy, analyse camera motion, detect faces, follow each
  face from frame to frame, then draft a redaction plan.
- Progress updates live. If the Mac restarts or something crashes, the work resumes where it left off.

### 3. Review and correct in the morning

![Review screen: video with tracked face boxes, the object list, and the timeline](docs/screenshots/review.jpg)

- Every face the app found becomes an **object** that is followed through the video, with a thumbnail, a confidence
  score and a bar on the timeline.
- Choose which faces to redact. Select a face from the video, the list or the timeline, or switch whole groups on or
  off at once. Faces you
  leave visible are your decision.
- Drag boxes to fix them. Draw your own regions: fixed, moving along keyframes, following the camera, or following a
  person.
- Undo and redo everything. Your edits are saved as you go.
- Switch to **Preview** to see the blurred result before rendering anything:

![Preview mode showing the pixelated faces](docs/screenshots/review-preview.jpg)

### 4. Triage the doubtful cases quickly

![Triage sheet: a grid of uncertain detections to accept or reject](docs/screenshots/triage.jpg)

- The app flags places where it's unsure: a track that suddenly disappears, a gap in detection, a possible face it
  didn't cover. It ranks them by risk.
- The **triage sheet** shows them all as a grid of thumbnails, so you can mark each one "redact" or "not sensitive"
  with the keyboard in seconds.
- You must look at every high-priority item before you can export.

### 5. Render, verify and export

![Output tab: render progress and an independent verification report](docs/screenshots/output.jpg)

- Rendering uses the Mac's hardware video encoder, so it's fast.
- An independent **verify** step then checks the output: every frame is there, every planned box really is
  blurred, nothing outside the boxes changed, no hidden metadata (location, device, original filename) has leaked
  into the file, and a different face detector double-checks the result.
- Export writes only the clean, blurred `.mp4` back to the USB stick.
- Audio can be kept or dropped, and you can mute selected stretches.

## Learn more

- **[docs/USAGE.md](docs/USAGE.md)**: install, run and deploy the app, plus the workflow and command line in detail.
- **[docs/LIMITATIONS.md](docs/LIMITATIONS.md)**: known limitations of this build.
- **[docs/LICENSES.md](docs/LICENSES.md)**: every bundled model, library and tool, with its licence.
- **[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)**, [REQUIREMENTS.md](docs/REQUIREMENTS.md),
  [CONTRACTS.md](docs/CONTRACTS.md), [VALIDATION_PLAN.md](docs/VALIDATION_PLAN.md): the design documents Claude
  wrote and built from.
- **[docs/research/](docs/research/)**: Claude's initial research into commercial tools, techniques and sample footage.
- **[docs/TIME_LOG.md](docs/TIME_LOG.md)**: a log of human and agent time spent on the initial build.

*Screenshots use sample clips from Wikimedia Commons:
[Palestine protest in Aberfeldy](https://commons.wikimedia.org/wiki/File:Palestine_protest_in_Aberfeldy.webm) (CC0) and
[Tessa Store Bededag protest demonstration](https://commons.wikimedia.org/wiki/File:Tessa_Store_Bededag_protest_demonstration.webm)
(CC BY-SA 4.0).*
