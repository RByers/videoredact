# 13. Manual keyframe clears tracking keyframes

*Started 2026-11-21 18:12 · session `bf8cdca6-0830-4682-b0e4-1d1ddc271227`*

---

## 🧑 Prompt

When tracking keyframes are added and don't work well, adding a manual keyframe should clear the tracking keyframes after that point

---

### 🤖 Claude

I'm locating how manual keyframe edits are sent so I can clear tracker keys after them.

---

### 🤖 Claude

Implementing: when a manual key lands on a follow-object region, drop the tracker keys (`det`/`prop`) after it, up to the next manual key, in the same undoable request.

---

### 🤖 Claude

Triage imports edits.js under node already, so I can export the helper and test it directly.

---

### 🤖 Claude

Tests pass (skips are pre-existing). Committing and merging to main.

---

### 🤖 Claude

A manual keyframe on a tracked region now clears the tracking keyframes after that frame. The new unit tests pass, but I haven't tried it in the app on a real video.

**How it works** (in [edits.js](../videoredact/web/static/edits.js)):
- **When it applies:** only on regions set to "follow object". It runs when you drag or resize the box on a frame, or press I to add a keyframe there.
- **What gets removed:** the tracker's own keyframes after that frame. It stops at the next keyframe you placed by hand, so your other corrections further on are kept.
- **Undo:** adding the keyframe and clearing the tracking go in one request, so a single Z undoes both.
- **Afterwards:** the box stays where you put it for the rest of the region. A message says how many tracked keyframes were cleared and that pressing T re-tracks from that frame.

It only clears keyframes *after* the corrected frame. If the tracker went wrong while tracking backwards, the bad keyframes before the correction are left alone.

I added unit tests in [tests/web/edits.test.mjs](../tests/web/edits.test.mjs), wired into `tests/web/test_web.py`, and the existing web and unit tests still pass. The change is committed as `daa43cd` and fast-forwarded onto `main`.
