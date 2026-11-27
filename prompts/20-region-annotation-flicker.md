# 20. Region annotation flicker

*Started 2026-11-27 09:28 · session `611dd8f4-68bf-4bb7-938c-23f472c8f65e`*

---

## 🧑 Prompt

What do ~ and diamonds mean on the region annotations on top of the video? When playing the video why does it flicker back and forth between them? Fix it somehow to have less flicker

---

### 🤖 Claude

Plan: keep showing the keyframe/interpolated styling while paused or scrubbing, where you need it for editing. During playback, draw every box the same way so nothing switches frame to frame.

---

### 🤖 Claude

Change is in. I'm also checking whether the inspector panel shows the same keyframe/interpolated switching during playback.

---

### 🤖 Claude

Leaving the inspector panel alone: it only shows when an object is selected, and it's an editing view. Now running the tests.

---

### 🤖 Claude

Tests pass. Committing, then merging to `main` as AGENTS.md says.

---

### 🤖 Claude

The main checkout is clean and `main` hasn't moved, so this will be a fast-forward.

---

### 🤖 Claude

**What the markers mean.** The label suffix and border style show where the box on the current frame came from:

- **◆ (solid, thicker border):** the object has a keyframe on this frame, so the box is a measured position. It came from the detector, from the tracker, or from you dragging the box.
- **~ (dashed border):** the box is interpolated, meaning computed in a straight line between the keyframes on either side.
- **Dashed with no suffix:** the box is held still before the first or after the last keyframe, or it is following camera motion ("follow scene").

**Why it flickered.** The detector adds a keyframe every few frames. During playback each box went ◆ → ~ → ~ → ◆ several times a second, and its border switched between solid and dashed at the same rate. Nothing was wrong with the boxes; only the labels and borders changed.

**The fix** ([review.js](../videoredact/web/static/review.js)):
- **While playing:** every box gets a plain border with no ◆ or ~.
- **When you pause or scrub:** the markers come back, so you can still see which frames have keyframes when editing.

The JS tests and the `tests/web` suite pass, and the commit is fast-forwarded onto `main`. I haven't watched it play in the app yet.

One thing this doesn't change: if the dilation layer is on, its outer box grows a little between keyframes and shrinks back at each one. That's the motion margin the real redaction uses, so it shows actual output and I left it as is.
