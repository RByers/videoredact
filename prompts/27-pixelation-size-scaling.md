# 27. Pixelation size scaling

*Started 2026-11-27 09:48 · session `7b1fcf1c-56e7-42a8-8aa1-1f8c354c8067`*

---

## 🧑 Prompt

It looks like pixelation size depends on video resolution - in a 4k video the boxes are small, but in a 1080p one they are large. Perhaps we should instead set the pixelation size based on a fraction of the video?

---

### 🤖 Claude

Backend and UI changes are in; now updating tests and running the suite.

---

### 🤖 Claude

That server test passes on its own, so it looks like a timing flake. Running the whole suite again to check.

---

### 🤖 Claude

Full suite passes. Quick syntax check on the edited JS, then commit and merge.

---

### 🤖 Claude

You were right, and that's now how it works. The block size was a fixed 32 pixels, so it looked fine in 4K and coarse in 1080p or lower. It's now set as a **percentage of the video's shorter side**, with a default of 3%.

| Video | Block size before | Block size now |
|---|---|---|
| 720p | 32 px | 22 px |
| 1080p | 32 px | 32 px |
| 4K | 32 px | 65 px |

Using the shorter side means portrait and landscape versions of a video get the same block size. The full test suite passes and the change is fast-forwarded onto `main`. I haven't rendered a real 4K video to look at the result.

**How it works**
- **Settings:** `block_px` is replaced by `block_pct` (allowed range 0.5–20%) in [models.py](../videoredact/contracts/models.py).
- **Plan:** when a plan is created, `presets.block_px_for` turns the percentage into pixels for that video (at least 4 px), and the plan still stores `render.block_px` in pixels. So rendering, verification and the preview didn't need to change.
- **Old settings still work:** an older `block_px` value saved in job.json, batches or the browser is read as pixels at 1080p and converted, so existing jobs still load. Plans that already exist keep their current block size.
- **UI:** the setup screen asks for "Block size … % of frame". The style panel in review also takes a percentage and shows the resulting pixel size next to it, for example "3 % of frame (65 px)".
- **Tests and docs:** I added a test for the scaling and the conversion of old values, and updated [CONTRACTS.md](../docs/CONTRACTS.md).

One side effect: the 640×360 test fixture now uses 11 px blocks instead of 32. The test for a wrong block size still catches the mismatch.
