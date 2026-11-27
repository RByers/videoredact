# 05. Region buffer growth/shrinkage bug

*Started 2026-11-21 16:42 · session `85719920-0c16-4157-874c-27b3d437db22`*

---

## 🧑 Prompt

There seems to be a bug with the buffer around a region growing and shrinking unpredictably. What controls that? Either with manual keyframes or with 'track'.

---

### 🤖 Claude

Found it — the buffer logic is in `common/plan.py`. Checking what kind of keyframe 'track' writes, since that decides whether the extra motion margin kicks in.

---

### 🤖 Claude

The changing buffer comes from a **motion margin** that gets added on top of the normal buffer. It's not a size bug: it's computed separately for each stretch between two keyframes, which is why it jumps around. Nothing has been changed yet.

**How the buffer is built** ([plan.py:137](../videoredact/common/plan.py:137), mirrored in the browser by [materialize.js:109](../videoredact/web/static/materialize.js:109)):

- **Normal buffer, each side:** `max(min_margin_px, margin_scale × margin_pct × box size)`. This is the Buffer slider and the class table, and it only changes when the box itself changes size.
- **Plus the motion margin `mm`**, from `_mag_margin` ([plan.py:84](../videoredact/common/plan.py:84)): half of how far the box centre moves between the keyframe before and the keyframe after, plus the biggest camera-motion value in that stretch. It's capped at the box's larger side.

**When the motion margin applies:**

- **Zero** on "measured" keyframes (`det` or `manual`) and on held frames before the first or after the last keyframe.
- **Full size** on every frame between two keyframes, and on `pad`/`prop` keyframes. It's the same value for that whole stretch, set by how far the box moves across it.

**Why that looks unpredictable:**

- **Manual keyframes:** on a keyframe the buffer is just the normal one. On the very next frame it jumps up by half the distance the box travels before the next keyframe. Keyframes far apart on a moving subject give a big buffer in between that snaps tight on each keyframe. Each stretch gets a different size, so it steps up and down at every keyframe.
- **'Track':** [follow.py:217](../videoredact/track/follow.py:217) thins the tracked boxes down to keyframes wherever a straight line fits within 1 px, and stores them as `prop`, which isn't a measured kind. The spacing between keyframes ends up irregular, and the buffer for each stretch depends on how far the box moves across it. A long smooth pan gets a big buffer, and a short stretch right next to it gets a small one. The keyframe you placed is stored as `manual`, so the buffer drops to zero right at it.
- **While dragging:** [state.js:68](../videoredact/web/static/state.js:68) previews the box without the motion margin, so the outline changes size again when you let go.

The idea behind it is reasonable: a straight line between keyframes may not match how the subject really moves, so extra buffer covers the gap. The problem is that it depends on how far apart the keyframes are, not on how fast the subject is moving. A fix would base it on movement per frame and ramp it in and out around keyframes instead of switching it on and off, in both the Python and JS versions, with the self-test examples updated to match.

Should I change the motion margin so it stays smooth and predictable: fix it now, or leave it for later?

---

## 🧑 Prompt

Yes, fix it

---

### 🤖 Claude

Making the margin ramp up from zero at each keyframe instead of switching on and off, and treating 'track' keyframes as measured. Editing the Python implementation first.

---

### 🤖 Claude

JS and Python agree on the regenerated vectors. Now a quick check that the margin is actually smooth, plus the full test suite.

---

### 🤖 Claude

The buffer no longer jumps. It now ramps smoothly between keyframes, and 'track' regions keep a fixed buffer. The full test suite passes, but I haven't looked at it in the app yet.

**What changed** (in [plan.py](../videoredact/common/plan.py), mirrored in [materialize.js](../videoredact/web/static/materialize.js), with the rule written up in CONTRACTS.md §5.2):

- **No more jump at keyframes.** The extra motion margin used to switch fully on for every frame between two keyframes and drop to zero on the keyframe itself. Now it's weighted along a curve: zero at a measured keyframe, full size in the middle of the gap, with no jump in between. The size in the middle is the same as before, so the worst point mid-gap is covered exactly as before. For an end-of-track `pad` keyframe the margin rises steadily to full size at that keyframe, as before.
- **'Track' keyframes count as measured.** `prop` keyframes are now treated like `det` and `manual`. The tracker records a position on every frame and only drops ones where a straight line between keyframes is within 1 px, so the extra margin wasn't covering any real error. A tracked region now just gets the normal buffer.

Here is the extra margin in pixels for a manual region that moves 200 px over 10 frames, then 20 px over 4:

```
before: 0, 100,100,100,100,100,100,100,100,100, 0, 10,10,10, 0
after:  0,  36, 64, 84, 96,100, 96, 84, 64, 36, 0, 7.5,10,7.5, 0
```

**Tests:** I regenerated the shared test vectors in `tests/golden/` and the copy in `web/static/`. The JS mirror matches Python exactly, and the full pytest suite passes.

**Trade-off to check:** frames close to a keyframe, and tracked regions, now get less extra buffer than before. That's the point of the fix, but it's less cover against leaks. The requirement to have no leaks on the V-A video set (R-06) hasn't been re-checked, so it's worth running that benchmark or scrubbing a fast-moving clip with outlines on.

Your other uncommitted changes are untouched. Should I commit this fix, or leave it uncommitted?

---

## 🧑 Prompt

The buffer still often goes large during a small amount of motion. Maybe the default buffer should be 10% not 100%? Also check the algorithm for computing buffer during motion (such as when tracking a scene that is wiggling back and forth).

---

### 🤖 Claude

Found your job: a follow-scene region with keyframes at 120 and 233. Computing the actual margin per frame from its motion data.

---

### 🤖 Claude

Both JS test files pass; the earlier failure was just from passing node a directory instead of files. Re-checking your job and running the full suite:

---

### 🤖 Claude

The buffer no longer balloons during small movements. I checked against your two recent jobs, and the test suite passes, but I haven't looked at it in the app.

**Why the Buffer slider didn't help.** On your scene-follow region (job `j_516cb51d79`) you had already set Buffer to 10%. That slider only scales the class margins. Regions have a 0% class margin and an 8 px minimum, so it had no effect there. All of the growth came from the motion margin.

**The algorithm problem.** The motion margin was half of the total distance moved between two keyframes, whatever the gap length:
- Your region moves about 200 px over 113 frames, roughly 2 px per frame. That's slow, yet the margin reached 120 px mid-gap.
- For scene-follow regions the same rule used how far apart the two keyframes' scene-tracked positions are. In your clip they stay about 240 px apart for the whole gap. Your second keyframe corrects the box's position, and the blend between the keyframes already applies that correction, but the margin still assumed the worst case.

**What I changed** (in `plan.py`, `materialize.js` and CONTRACTS.md §5.2, with the test vectors regenerated):
1. **Capped by speed.** The margin is now at most 8 frames' worth of the region's average speed between keyframes. Fast movement across a short gap keeps half the distance, as before. Slow movement across a long gap gets a small margin. Your region now peaks at **17 px instead of 120**.
2. **No margin between 'track' keyframes.** Your tracked region (`j_47bb2387d9`) still reached 36 px. Most of that was the camera-motion term, which adds the single largest per-frame image movement in the gap. That number includes the tracked object's own movement and the camera wiggle. The tracker measured every frame and its keyframes are already within 1 px of a straight line, so gaps next to a 'track' keyframe now get **0**.
3. Plain keyframe gaps still add the camera-motion term. That's deliberate: if the camera wiggles back and forth between two keyframes you placed, a straight line between them does miss the wiggle.

**Default Buffer:** I'd keep it at 100%. It doesn't affect regions at all, and for faces 100% means 25% of the face box on each side plus 15% above. At 10% that drops to 2.5%, so hair, ears and chin would often show past the blur.

**Before you look in the app:** reload the page so the preview picks up the new JS. The server and worker have been running since 4:01 PM, so a render would still use the old margins until you restart them. Nothing is committed, and the leak benchmark hasn't been re-run with these smaller margins.

Should I keep the default Buffer at 100%, or change it to 10%?

---

## 🧑 Prompt

Keep 100%

---

### 🤖 Claude

Keeping 100% means no further code change: the default is already 1.0 in [models.py:66](../videoredact/contracts/models.py:66).

You'll still see the old margins until you reload the review page and restart the running server and worker. The motion-margin fix isn't committed yet, and the leak benchmark hasn't been re-run with the smaller margins.

---

## 🧑 Prompt

Is this committed on main?

---

### 🤖 Claude

Yes, the motion-margin fix is committed on `main` as `fc0f066`, "Motion margin: lag cap, ramp at keys, treat prop as measured". I didn't make that commit, so it came from you or another session. It has all six files from this fix and your working tree is clean.

The commit message leaves out one part of the change: it doesn't mention that gaps next to a 'track' keyframe get no motion margin, but that code is included.

Two newer commits sit on top of it: `452df34` (batch setup video preview) and `180f020` (an AGENTS.md change saying work goes straight to main with no PRs). Neither touches the margin code.
