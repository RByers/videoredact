# 24. Unnecessary keyframes in detector

*Started 2026-11-27 09:35 · session `1fac84a2-8b65-4064-95a1-222a99a9aa4e`*

---

## 🧑 Prompt

Sometimes the detector seems to add keyframes which aren't strictly needed - the interpolated position would be good enough (within the buffer margin). Try to avoid creating unnecessary keyframes in order to make the paths easier to edit. If necessary add a setting to control this but default to a balance which avoids objects leaving their region (including the buffer) and permits smooth tracking but which keeps the number of keyframes to a minimum.

---

### 🤖 Claude

Found the cause: compaction tolerance is only 2 % of box size and it never compacts across detector-cadence gaps > 3 frames. Designing a margin-aware replacement now.

---

### 🤖 Claude

Using the main checkout's venv. Applying the edit:

---

### 🤖 Claude

Wired in. Running the tracker/detect tests:

---

### 🤖 Claude

Tests pass so far. Now measuring the effect on a real sample job (before vs after) to tune the default and confirm coverage.

---

### 🤖 Claude

Running a before/after comparison on 4 real sample jobs (copies, not touching originals).

---

### 🤖 Claude

Only ~25–33 % fewer keys — less than expected for an interview clip. Diagnosing which constraint is binding:

---

### 🤖 Claude

Now making head absorption rebuild the union from the raw detections and re-compact it (so the coverage guarantee holds for the merged object too):

---

### 🤖 Claude

Optimising the union step (vectorised interpolation) so long tracks stay linear-time:

---

### 🤖 Claude

Greedy keeps real detections as keyframes, so pure gaussian jitter gives ~7 keys over 10 s (vs. one per frame or so before). That's reasonable; adjusting the assertion.

---

### 🤖 Claude

My test mistake (detections run to the clip end, so no end pad). Fixing:

---

### 🤖 Claude

Tracker tests pass. Updating docs, then running the full suite.

---

### 🤖 Claude

All pass. Checking what was skipped:

---

### 🤖 Claude

Full suite green (detect integration tests with real models ran; only the opt-in slow render tests skipped). Committing and merging into `main` per AGENTS.md.

---

### 🤖 Claude

Main has moved on since I branched; rebasing onto it first.

---

### 🤖 Claude

Conflicts with the new overlap-dedup commit on main (it factored the union into `_union_into`). Looking at that helper to move my raw-union + re-compaction into it:

---

### 🤖 Claude

That failure is environmental: port 8713 is already in use (probably your running server). Running the rest of the suite without it:

---

### 🤖 Claude

Against the latest `main`: 49–70 % fewer keys. One newly uncovered detection in the crowd clip; checking it's again a dropped flicker, and confirming the suite's exit status:

---

### 🤖 Claude

Same story (a single-frame weak flicker). 300 passed, 28 skipped (opt-in slow tests). Fast-forwarding `main`:

---

### 🤖 Claude

Main moved again (another tracker commit landed). Rebasing once more:

---

### 🤖 Claude

Main's new commit rewrote `_union_into` (pads never smear onto the other object's detections). Merging both: keep their source-selection rules, but run them over the uncompacted keys and re-compact.

---

### 🤖 Claude

Failures look render/pixelation-related (not tracking). Checking whether they fail on `main` without my change:

---

### 🤖 Claude

Those 3 fail identically on `main` (they arrived with the pixelation block-size commit), so they're not from this change. Re-running the sample comparison on the rebased code, then merging:

---

### 🤖 Claude

Main keeps moving (other sessions landing). Rebasing again; these new commits don't touch tracking:

---

### 🤖 Claude

Merged into `main` as `ed017f5`. Confirming the 2 failures are the same pre-existing pixelation ones:

---

### 🤖 Claude

The detector now creates far fewer keyframes: 43–67 % fewer on four sample clips, with no detection left outside its redaction box. It's merged into `main` as `ed017f5`. I didn't add a user-facing setting because the default lands where you asked. There's an internal knob (`key_buffer`, default 0.5) if it needs tuning.

**Why there were so many keyframes:** a detection was only dropped if the interpolated box matched it to within 2 % of the box size. Normal detector jitter is bigger than that, so most frames kept a key. Compaction also stopped at any gap of more than 3 frames, so slower detector passes (heads, plates, text) were barely compacted at all.

**What changed** (in [tracker.py](../videoredact/track/tracker.py)):
- **Coverage first:** a detection is dropped only if the interpolated box cuts into it by at most half the buffer around that box, so every detection still has at least half its buffer to spare.
- **Bigger is allowed:** the interpolated box may be up to a full buffer larger than the detection, since that only over-redacts. This matters for head boxes, which alternate between a tight and a loose size every frame and would otherwise need a key on every frame.
- **Smooth tracking:** for fast-moving objects, a stretch between two keys is capped so the extra motion margin added between keys stays within one buffer. Fast movers keep enough keys that their box doesn't swell between them; slow or still objects drop to a few keys.
- **Gaps:** keys can now be dropped across normal gaps between detector passes. Real tracking gaps (the ones flagged `long_gap`) still keep a key at each end.
- **Merged objects:** when a head is absorbed into a face, or two overlapping objects are merged, the combined path is rebuilt from every detection and compacted again. Before, merging put back all the keys of both objects.

**Results on four sample clips:**

| Clip | Keys before → after | Mean box area |
|---|---|---|
| crowd 4K | 5316 → 1746 | +21 % |
| mixkit_4437 | 2220 → 1269 | +11 % |
| crowd_tessa | 4352 → 2237 | +11 % |
| interview | 688 → 275 | +0.4 % |

The larger boxes come from the extra margin between keys. On the 4K crowd clip, +21 % in area is about +10 % per side. If that's more over-redaction than you want, lower `key_buffer`.

**Tests:** I added 6 tests in `test_tracker.py`, including one where 20,000 frames compact in about 0.1 s. The tracking and detection tests pass. Three render tests fail on `main` with or without this change; they arrived with the pixelation block-size commit (`1a6f59b`) and check pixelation, not tracking: `test_fixture_render_is_painted`, `test_manual_flow_end_to_end` and `test_clean_render_passes[vfr]`.
