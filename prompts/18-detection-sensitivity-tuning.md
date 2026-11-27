# 18. Detection sensitivity tuning

*Started 2026-11-21 20:42 · session `747da1dd-d110-41ee-ae3e-13652315be95`*

---

## 🧑 Prompt

The detection seems to err too far on the side of finding any possible match. This is a demo and doesn't need to be perfect, strike a more reasonable balance by default. Eg. the crowd_protest_aberfeldy_4k.webm video finds 534 objects when there are probably only a couple dozen in practice.

---

### 🤖 Claude

Found the clip; now looking for an existing job on it so I can tune tracking thresholds against real detections without rerunning detect.

---

### 🤖 Claude

Now I'll write a sweep script that copies the job's detect output and re-runs tracking with different thresholds.

---

### 🤖 Claude

Tuning results so far: raising face/head apply thresholds 0.3→0.5 cuts 534→128 objects, and most of the rest are 1–2-frame flickers. Implementing thresholds + a persistence filter now.

---

### 🤖 Claude

Now the persistence filter in `track()`:

---

### 🤖 Claude

534 → 75 objects (30 faces, 45 heads). Let me look at a frame to see whether the remaining heads are real people.

---

### 🤖 Claude

Good: real people are still covered and the floating blips are gone. Running the test suite.

---

### 🤖 Claude

All passing. Adding a small unit test for the new filter, then commit and merge.

---

### 🤖 Claude

The suite showed failures after the rebase and the merge to main had already gone through, so I'm checking what failed:

---

### 🤖 Claude

Detection is now much less trigger-happy by default. On `crowd_protest_aberfeldy_4k.webm` it finds **52 objects (30 faces, 22 heads) instead of 534**, and every visible person is still covered. The change is on `main`.

To get this I re-ran the tracking step over your existing job's saved detections and compared settings. Most of the 534 were blips seen in only 1–2 frames, like boxes floating in the air beside real people or bits of crowd clutter.

**What changed:**
- **Face threshold:** the default confidence needed to blur a face goes from 0.3 to 0.5 ([models.py](../videoredact/contracts/models.py)). The threshold slider in setup still lets you lower it.
- **Head threshold:** the head-fallback detector gets the same 0.5 cutoff ([presets.py](../videoredact/common/presets.py)). It still saves everything from 0.3, so nothing is lost.
- **Brief blips are dropped:** anything seen in fewer than 3 detections is removed, unless it's a face scoring 0.7 or higher ([tracker.py](../videoredact/track/tracker.py)). Heads get no exception, because the head detector gives high scores to these blips. This runs after broken-up tracks are joined, so a real face that flickers in and out stays.
- **Nothing silently disappears:** dropped faces now show up in the review queue as unblurred "possible faces", so you can switch one back on.

I checked three frames with the boxes drawn on them, and all real faces and heads are still covered.

I updated the docs and one test to use the new thresholds, and added a unit test for the blip filter. The full suite passed twice. One run straight after I rebased onto the latest `main` reported 3 error lines, and the merge to `main` went through before I spotted that. I couldn't reproduce it in two more full runs (both clean, exit 0), so it looks flaky, but I don't know the cause.

The old crowd job still shows 534 because its tracks were built with the old settings. A fresh run on that clip will give the new numbers.
