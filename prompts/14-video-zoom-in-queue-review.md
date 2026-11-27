# 14. Video zoom in queue review

*Started 2026-11-21 20:39 · session `ff604426-a248-4670-aee6-17b6706baac7`*

---

## 🧑 Prompt

Add a mechanism for for zooming the video in the queue review pane.

---

### 🤖 Claude

Looking at the Review screen (opened from the Queue) — `review.js` holds the video/overlay stack I'll add zoom to.

---

### 🤖 Claude

Found it — the Review screen's video stage. Now implementing zoom (Ctrl/⌘+wheel or pinch around the cursor, +/−/0 keys, toolbar buttons, drag-to-pan).

---

### 🤖 Claude

Now verifying in the browser against the mock server with a fixture job.

---

### 🤖 Claude

Anchoring holds (point stays under the cursor). Screenshot to check the preview canvas lines up with the zoomed video:

---

### 🤖 Claude

Box aligns with the face at 300%, and the preview pixelation covered the same spot. Now real pointer input: drag-to-pan and a box drag while zoomed.

---

### 🤖 Claude

Pan works (drag of 100×50 frame px → 128×64 CSS px at the pane's scale). Now dragging a box at zoom:

---

### 🤖 Claude

Checking that a box drag at zoom commits the right video-pixel delta (finding where the edited key lands).

---

### 🤖 Claude

The drag hit `t5` (the overlapping box on top). Checking its delta via undo:

---

### 🤖 Claude

Delta is 20.15 video px for a 57.6 CSS px drag at 2.88 px/px — correct. Last check: drawing a new region while zoomed.

---

### 🤖 Claude

New region lands exactly at the predicted video coordinates. Quick keyboard check, then the test suite:

---

### 🤖 Claude

Committed. Now merging into `main` per AGENTS.md:

---

### 🤖 Claude

Merged cleanly. One interaction to check with the commit I rebased over (clickable region labels): a label click shouldn't also start a pan.

---

### 🤖 Claude

I added zoom and pan to the video on the Review screen (the one you open from the Queue). It's merged into `main` as 4022220.

**How it works**
- **Zoom (1×–8×):** Ctrl/⌘+scroll or a trackpad pinch zooms around the pointer. There are also **− / 100% / +** buttons next to the speed menu (clicking the percentage resets to fit), and the keys **+**, **−** and **0**.
- **Pan:** when zoomed in, drag any empty part of the video, middle-drag anywhere, or just scroll.
- **Jumping to a box:** going to a review item, triage entry or verify frame, or pressing Tab to the next object, scrolls that box into view if it's off-screen.
- The keyboard help (**?**) lists the new keys.

**Accuracy while zoomed:** the video area is actually resized and scrolled rather than stretched, so box drags, resize handles, drawing a new region and the outlines all stay on exact video pixels. The Preview overlay is drawn at full sharpness for just the visible part.

**Testing:** I ran it in the in-app browser against the mock server with a test job:
- Zooming kept the point under the pointer in place.
- Outlines and the Preview overlay still lined up with the face at 300%.
- Dragging a box 57.6 screen px at 2.88× moved it 20.15 video px, which is what it should be.
- A new region drawn while zoomed landed on the predicted coordinates.

The `tests/web` suite passes, including new unit tests for the zoom maths in [zoom.test.mjs](../tests/web/zoom.test.mjs).

I couldn't try a real trackpad pinch. Chrome and Firefox send a pinch as Ctrl+scroll, which I tested; Safari's separate pinch handling hasn't been run.

While merging I rebased onto your newer "clicking a region label selects it" commit. Clicking a label still just selects it and doesn't start a pan.

The main code is in [review.js](../videoredact/web/static/review.js), with the zoom maths in [zoom.js](../videoredact/web/static/zoom.js).
