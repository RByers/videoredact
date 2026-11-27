# 24. Pixelation noise in preview

*Started 2026-11-27 09:39 · session `9da1f384-1ffd-4e86-a249-bd177f7f32ca`*

---

## 🧑 Prompt

the pixelation looks jumpy/noisy when playing preview (and perhaps also on the export) - is there anything simple that can be done to smooth it over time? Perhaps there is a bug that is causing a bunch of per-frame noise or hysteresis?

---

### 🤖 Claude

Now the implementation.

---

### 🤖 Claude

Now the JS mirror (`cellGrid`) and the canvas preview.

---

### 🤖 Claude

Simplifying the frame-edge handling (a partial-pixel draw would leave a semi‑transparent edge cell):

---

### 🤖 Claude

JS mirror matches the regenerated golden vectors. Now updating the paint unit tests and adding a stability test.

---

### 🤖 Claude

Unit + golden tests pass. Running the full suite (render/verify/fixture jobs use this paint path).

---

### 🤖 Claude

Many tests were skipped, probably because the media fixtures live in the main checkout. Checking why:

---

### 🤖 Claude

While that runs, updating the contract doc and measuring the before/after shimmer.

---

### 🤖 Claude

On a still frame with ±4 px box jitter, the old grid changed 85% of the interior pixels on every frame (about 5 levels on average). The new grid changes none. Waiting for the full suite.

---

### 🤖 Claude

The suite is still running; I'll continue when it finishes.

---

### 🤖 Claude

Full test suite is running in the background; I'll report once it completes.

---

### 🤖 Claude

The full suite passes. The slow verify/fault tests check pixelation cells against the grid, so I'm running those too.

---

### 🤖 Claude

All passing, including the slow tests. AGENTS.md says finished work goes straight onto `main`, so I'm committing and fast-forwarding.

---

### 🤖 Claude

Rebased cleanly onto the two newer `main` commits and fast-forwarded. Quick re-run on the merged result:

---

### 🤖 Claude

Yes, it was a bug. The blocks were positioned relative to each box, so they redrew every frame even when the video under them barely changed. That affected both the preview and the export.

**Cause:** a box with width `w` was cut into `round(w/32)` cells, with cell edges placed relative to the box's own corner. Tracked boxes move by a pixel or two from frame to frame, so every cell edge shifted with them. Sometimes the number of cells changed too. Each frame then averaged a slightly different patch of pixels for every block. On a still 720p frame with ±4 px of box movement, 85% of the pixels inside the box changed every frame, by about 5 brightness levels on average.

**Fix:** the grid is now fixed to the frame, with lines every 32 px (the block size). Each pixel in a box gets the average of the whole 32×32 cell it sits in. When a box moves slightly, only the blocks at its edges come or go, and the inside stays put. In the same still-frame test, the change inside the box dropped to 0%. The blocks still show what's under them as people move; they just no longer flicker on their own. Two side effects:
- Overlapping boxes now show identical blocks where they overlap.
- Every block is always a full 32×32 average, so it's never finer than before.

The export, the exact preview and the export check all use [paint.py](../videoredact/common/paint.py), so they changed together. I also updated the browser preview in [review.js](../videoredact/web/static/review.js), its copy of the grid rules in [materialize.js](../videoredact/web/static/materialize.js), the reference test data, and section 5.3 of [CONTRACTS.md](../docs/CONTRACTS.md). Rendered output from now on will look different from earlier exports; nothing already exported was redone.

**Testing:** the full test suite passes, including the slow export-check tests and the browser tests. One test, `test_serve_end_to_end`, failed after I rebased onto the newer `main`: it needs port 8713, and something on this machine is already using it, probably your running app. It's unrelated to this change. I haven't watched the result in the app yet, so it's worth playing a tracked face to confirm.

The change is committed and merged onto `main` as AGENTS.md asks.

Box movement itself isn't smoothed: a box's edge can still gain or drop a row of blocks as it wobbles. If that's still noticeable, the next step would be smoothing the box positions over time.
