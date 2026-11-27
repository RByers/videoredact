# 18. Review pane performance optimization

*Started 2026-11-21 20:46 · session `d9a95cca-76d2-4a77-9f93-abccdc7863f5`*

---

## 🧑 Prompt

The review pane with lots of objects can be very slow (looks like the thumbnails are coming into the object list slowly) - look for ways to optimize

---

### 🤖 Claude

Tracing the thumbnail path: each thumb request decodes a full video frame server-side. Checking the decoder cost next.

---

### 🤖 Claude

Found a real job with 534 objects on a 4K VP9 source (keyframe every ~100 frames). Benchmarking the thumb path on it now.

---

### 🤖 Claude

Each thumbnail costs ~1.5 s (seek to keyframe + decode up to ~100 4K frames), serialized per job — so 534 objects ≈ 13 minutes. Measuring what a single sequential pass would cost instead.

---

### 🤖 Claude

Sequential decode is ~33 ms/frame vs ~1.5 s per random-access thumbnail, so batching all thumbnails into one frame-ordered pass should take this job from ~13 min to ~25 s. Implementing that now.

---

### 🤖 Claude

Now wiring the route and purge to use it.

---

### 🤖 Claude

Updating the thumb test and adding one for the batched sweep.

---

### 🤖 Claude

Server-side batching passes its tests. Now measuring it on the real 534-object job.

---

### 🤖 Claude

~50× faster on the real job: all 534 thumbnails in 15.5 s (first one in 0.5 s) vs ~13 min before. Now checking the client side for re-render churn.

---

### 🤖 Claude

Now the client: reuse `<img>` elements across list re-renders.

---

### 🤖 Claude

Now verifying in the real app with the 534-object job.

---

### 🤖 Claude

App is up on the 534-object job in the browser pane; opening the Objects tab and timing thumbnail loads.

---

### 🤖 Claude

Visible thumbnails now land in ~11.5 s (was minutes), but that's still waiting for the sweep to reach their frames. Testing whether parallel decoders over keyframe-aligned segments speed the sweep.

---

### 🤖 Claude

Tests pass. Restarting the server and re-measuring in the browser: cold open, then reopen.

---

### 🤖 Claude

Reopen is served from disk now (~1.9 s to visible, mostly page startup), but individual thumb requests still take ~150 ms. Profiling the request path.

---

### 🤖 Claude

30 cached thumbnails in 62 ms. Quick visual check of the list:

---

### 🤖 Claude

Thumbnails render. Checking that selecting a row no longer re-requests thumbnails:

---

### 🤖 Claude

Selection changes now reuse the same `<img>` elements with zero new requests. Running the full test suite.

---

### 🤖 Claude

All 275 tests pass (slow-marked ones skipped as usual). Checking docs that list the API.

---

### 🤖 Claude

Committing and fast-forwarding `main`, per AGENTS.md.

---

### 🤖 Claude

`main` has moved on since this branch started, so I'm rebasing onto it before fast-forwarding.

---

### 🤖 Claude

Passes in isolation; it failed once in the full run. Getting the failure detail and checking whether it's related to my change.

---

### 🤖 Claude

The objects list loads its thumbnails about 50× faster now. On your 534-object 4K job, all thumbnails used to take about 13 minutes; they now take about 16 seconds, and reopening the job is near-instant. This is merged to `main` as 99bac3d.

**Why it was slow:** every thumbnail made the server jump to the nearest keyframe and decode forward to the frame it needed. Your source has a keyframe only every ~128 frames, so each thumbnail cost about 1.5 s. Requests also ran one at a time per job.

**What changed:**
- **One pass in frame order** ([thumbs.py](../videoredact/server/thumbs.py)): all thumbnail requests for a job go into one queue, and a single worker decodes the needed frames in increasing order. Each frame is decoded once and every thumbnail from it is cut out together. It uses its own decoder, so scrubbing the video doesn't interrupt it.
- **Starts early:** opening a job's review now kicks off the pass, so it's already running before you click the Objects tab.
- **Cached on disk:** thumbnails are kept in memory and in `<job>/thumbs/` (about 1.8 MB for this job). Purging a job deletes them. An edited box gets a new thumbnail, so you won't see an outdated one.
- **List re-renders** ([panels.js](../videoredact/web/static/panels.js)): the list was rebuilt on every selection change, which cancelled and restarted thumbnails still loading. It now reuses the same image elements, and I confirmed that selecting rows makes no new requests.
- **Server threads:** a waiting thumbnail request no longer ties up a server thread, so other requests stay responsive while the pass runs.

**Measured in the app on that job:**

| | Before | Now |
|---|---|---|
| All 534 thumbnails | ~13 min | ~16 s |
| First visible rows, first open | minutes | ~10 s |
| Reopen | same as first open | ~2 s, mostly page startup |

The full test suite passed 3 out of 3 times on the merged code, including new tests for the frame order and the disk cache. In one other run, `test_batch_lifecycle` failed once. It covers batch and job listing, which this change doesn't touch, and it passed in every rerun, so it looks like a flaky test that was already there.

**Not done:**
- **First open on long videos:** the first open of a long, high-resolution video still has to decode every frame that has an object. I tried running 4 decoders in parallel and it was only about 1.45× faster, so I left it out.
- **Bigger win, also not done:** making thumbnails at the end of the overnight pipeline would make even the first review instant.

---

## 🧑 Prompt

Compute thumbnails during batch time instead of at review time

---

### 🤖 Claude

Writing the shared module and the batch generator.

---

### 🤖 Claude

Now hooking it into the plan stage (best-effort: a thumbnail failure is logged, never fails the stage; cancel still works).

---

### 🤖 Claude

Tests pass. Checking real jobs to measure the stage on one (the 534-object job has since been deleted).

---

### 🤖 Claude

Running the real plan stage on a scratch copy of the 50-object 4K job (so your job isn't touched), then timing the review open with no decoding.

---

### 🤖 Claude

On the 50-object 4K job, the plan stage now spends ~10 s making thumbnails, and review then serves all 50 in 9 ms with zero decodes. Updating docs and running the full suite.

---

### 🤖 Claude

Three failures to fix: a repo layering rule (`common` mustn't import `render`), the ETA for detection-off jobs, and the end-to-end serve test. Looking at each.

---

### 🤖 Claude

Adding a test for the composed plan stage.

---

### 🤖 Claude

Unit and stage tests pass. Now the end-to-end serve test failure:

---

### 🤖 Claude

Passes now (the earlier version's plan stage was likely the cause). Running the full suite twice.

---

### 🤖 Claude

Both full runs green (289 passed). Re-checking the real 50-object 4K job through the registered stage:

---

### 🤖 Claude

Updating the contract docs for the new stage wiring, then committing.

---

### 🤖 Claude

Committing and fast-forwarding `main`.

---

### 🤖 Claude

`main` moved again; rebasing and re-testing before merging.

---

### 🤖 Claude

The end-to-end serve test failed again — it's intermittent but has now failed twice with my plan-stage changes, so I'm treating it as mine until shown otherwise.

---

### 🤖 Claude

It runs the whole pipeline with fake stages (my thumbnail code doesn't execute there), so comparing flake rates with and without my commit.

---

### 🤖 Claude

Base `main` without my commit fails the same test (1 in 6), so it's an existing flake, not this change. Cleaning up and merging.

---

### 🤖 Claude

`main` moved again while I was testing (a new Track commit), so the merge didn't land yet. That commit touches the stage my change wraps, so I'm rebasing and re-running the relevant tests.

---

### 🤖 Claude

Thumbnails are now made overnight during batch processing, so opening review no longer decodes video for them. This is merged to `main` as c8fef03 (the summary above says a2bb0c4; c8fef03 is the correct hash). All 293 tests pass on the merged code.

**How it works:** the plan stage now makes every object's thumbnail right after it writes the plan, with one pass through the video in frame order. That's the earliest point it can happen, because only the plan says which frame each object's thumbnail comes from. The thumbnails go into `<job>/thumbs/`, which the review server already reads. The server still makes thumbnails on the fly for objects you add or edit in review.

**Measured on a copy of your 50-object 4K job** (I didn't touch the original):
- The plan stage takes about 10 s longer.
- Review then serves all 50 thumbnails in 9 ms, with no video decoding.

**Details:**
- **Where the code lives:** the detection code isn't allowed to import the render code, so the plan stage is now a small pipeline wrapper, [stages.py](../videoredact/pipeline/stages.py). It runs the existing `draft_plan`, then `render.write_default_thumbs`. How thumbnails are named, cropped and stored moved to [common/thumbs.py](../videoredact/common/thumbs.py), so the plan stage and the server read and write the same files.
- **Failures:** thumbnails are only a cache. If making them fails, the error goes in the plan log and the stage still succeeds, and review makes them on demand. Cancelling a job still stops it partway.
- **Time estimate:** the plan stage's estimated cost goes up to cover the decoding (0.004 s per megapixel-frame, based on 4K VP9). Jobs with detection turned off, which have no objects, cost nothing extra.
- **Tests:** a new test checks that the plan stage writes a thumbnail for every object, clears out old ones, and produces exactly the same image the review screen would.

**Flaky test:** `test_serve_end_to_end` failed in 2 of my full-suite runs. It runs with fake stages, so the new thumbnail code never executes in it. I ran the server tests 6 times on `main` without this commit and it failed once there too, so the flakiness was already there.

**Existing jobs** keep working as before: their thumbnails get made in review the first time and cached. Only jobs that go through the plan stage from now on get them up front.
