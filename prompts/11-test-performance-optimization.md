# 11. Test performance optimization

*Started 2026-11-21 17:57 · session `f711b390-07e8-4a48-990c-2e066d597220`*

---

## 🧑 Prompt

Profile the tests and find ways to speed them up without loosing any important test coverage. There should be no sleeps or polling in tests, modify the product as needed to enable this. Remember these rules in AGENTS.md

---

### 🤖 Claude

Setting up a baseline: running the full suite with per-test durations.

---

### 🤖 Claude

Baseline is 119s; detect integration tests (real ONNX models) dominate. Now reading the sleep/poll sites in server tests.

---

### 🤖 Claude

Writing the notifier module.

---

### 🤖 Claude

Product side: wiring the worker→server notify pipe and making SSE event-driven.

---

### 🤖 Claude

Now rewriting the server tests to wait on notifications instead of sleeping.

---

## 🧑 Prompt

Is this hung?

*(sent while Claude was working)*

---

### 🤖 Claude

Real race exposed by the faster wake-up: `claim_next` marks the stage running before the worker updates its heartbeat's `current`. The old 50 ms polling just hid it. Waiting for both conditions:

---

### 🤖 Claude

Same class of race in the kill‑9 test: "running" appears at claim time, before `run_stage` starts. Waiting until the fake stage itself has reported progress:

---

### 🤖 Claude

Pipeline tests pass reliably. Now the API/SSE tests.

---

### 🤖 Claude

SSE tests went from ~3.5s to near zero. Now the real `serve` end-to-end test.

---

### 🤖 Claude

All server tests pass (85). Note a user-launched `videoredact worker` is burning ~230% CPU in the background, so absolute timings are noisy. Checking where the remaining 1.2s of the serve test goes:

---

### 🤖 Claude

Process startup accounts for most of that; fine. Next: the detect integration tests (the biggest cost).

---

### 🤖 Claude

Still 21s for 30 frames — breaking down which step costs what:

---

### 🤖 Claude

Fixtures now built once per session instead of 4×. Scanning the remaining tests for any other timing-based waits:

---

### 🤖 Claude

Only completion joins and a latency assertion remain — no sleeps/polls. Running the full suite:

---

### 🤖 Claude

All 269 pass, but the user's background worker (~200% CPU) is slowing everything ~30–40% vs. the earlier baseline, so I'll re-run the original code under the same conditions for a fair comparison.

---

### 🤖 Claude

Same-conditions comparison: **155.9s → 113.2s (−27%)**, all 269 tests passing. Checking docs that describe the old polling behavior:

---

### 🤖 Claude

Recording the testing rules in AGENTS.md as asked, then a flakiness check on the event-driven tests.

---

### 🤖 Claude

Stable across 6 runs. Committing and fast-forwarding `main` per AGENTS.md.

---

### 🤖 Claude

`main` has moved since this branch started; rebasing onto it.

---

### 🤖 Claude

Clean rebase. Re-running the full suite on top of the new `main` before merging:

---

### 🤖 Claude

About your mid-run question: yes, it was hung, and I fixed the cause. A test failed while a worker thread was still running. Nothing told that thread to stop, so pytest couldn't exit. `run_worker` had also replaced pytest's SIGTERM handler, so `timeout` couldn't kill it either. Those tests now always stop their worker.

The suite now has no sleeps or polling, and on the same machine under the same load it went from **155.9s to 113.2s (27% faster)**. All 271 tests pass on top of the latest `main`, which is fast-forwarded to the commit (`7ac2945`). Nothing was pushed.

A `videoredact worker` you started at 6:03 PM was using about 200% CPU the whole time. That slowed both runs, so I re-ran the original code under the same conditions to compare. Unloaded times will be lower for both.

**Where the time went:** the detection tests that run real ONNX models took about 50s, at roughly 0.3–0.8s per frame. The ffmpeg render tests took most of the rest. The timing-based waits added a few seconds on top.

**Product changes:**
- **Change notifications:** I added `videoredact/common/notify.py`. Every state-file write, and every cancel, now signals a change. Anything waiting in the same process wakes immediately. Between the server and its worker it goes both ways over pipes, so:
  - the UI's live updates (SSE) react straight away instead of within a second;
  - a batch queued from the UI starts at once instead of up to 1s later.
- The SSE stream still re-checks once a second as a fallback, for example when a worker was started from the command line. `?for=0` now returns just the initial snapshot.
- **Faster cancel:** a cancel within the same process is seen immediately instead of up to 0.5s later.

**Test changes:**
- Tests now wait on events: `notify.wait_for(...)`, blocking reads of the SSE stream or the worker's notify pipe, and thread joins. The `serve` end-to-end test now follows the real SSE stream over HTTP instead of polling `/api/health`.
- The faster waits exposed two real races that the old 50ms polling had hidden: a stage is marked "running" when it is claimed, before the worker actually starts it. The tests now wait for the stage to really be running.
- The fixture jobs are built once per session instead of four times.
- The real-model tests use shorter clips: 1s instead of 2s for the pipeline test, 1.5s instead of 3s for the end-to-end detect test. The resume test uses 8-frame checkpoints (instead of 30), so a short clip still spans several. Every assertion is unchanged.
- The testing rules are now in `AGENTS.md`.

I left `tests/web/mock_server.py` alone. Its 0.4s loop drives the simulated progress in a dev-only mock server, not a test.

**Two further speedups I didn't make:**
- **Run tests in parallel with pytest-xdist.** This is the biggest remaining gain, but it adds a dependency to the offline bundle: a wheel, a lock entry and a licence row.
- **Keep detector model sessions loaded between runs in the worker.** This would save about 1–3s per detect run in tests and in production, at the cost of keeping the models in memory.

Should I add pytest-xdist to run the suite in parallel: yes, or not now?

---

## 🧑 Prompt

Not now

---

### 🤖 Claude

Okay, I'll leave pytest-xdist out. All the work is merged to `main` and nothing else is pending.

---

## 🧑 Prompt

How much would keeping the model sessions loaded save?

---

### 🤖 Claude

Not much: about 3–5 seconds off the ~113-second test suite, and almost nothing in production.

**What a reload costs.** These are from my timings earlier in this session, so they're estimates rather than a dedicated benchmark:

| Model | First load (CoreML not yet compiled) | Later loads (compiled copy cached on disk) |
|---|---|---|
| SCRFD (faces) | ~1.3 s | ~0.7 s |
| RTMO (heads) | ~1.7 s | ~1.2 s |

The "balanced" preset opens two SCRFD sessions plus RTMO. So each `detect()` run spends roughly 2.5 seconds loading models once the cache is warm, and around 4 seconds when it isn't. Under load it's worse: in the profiled test run the three loads took 9.7 seconds together, but that was cold and competing with your background worker.

**Tests.** A process-wide cache only saves the repeat loads, because the first load of each model in a session is still paid. The repeats are:
- the second `detect()` call in the cancel/resume test (~0.7–1.4 s);
- the end-to-end detect test reusing the same SCRFD setup (~0.7–1.4 s);
- the real-clip test reusing the RTMO loaded by `test_backends` (~1.2 s).

The 6-second RTMO cost in `test_backends` is mostly the first CoreML compile, so it wouldn't go away.

**Production.** Each detect job would save about 2.5–4 seconds. Next to the detection itself, that's nothing: at 0.3 s per frame, a 5-minute 30 fps clip takes about 45 minutes, so the saving is under 0.2%. It only matters for very short clips.

**Costs.**
- The worker would keep about 100–200 MB of model memory between jobs.
- Each model's thread pool would stay alive between runs.
- Two runs would need different cache entries when their thread counts differ.

I don't think it's worth doing for speed alone. If you want exact figures instead of estimates, I can measure the repeat loads directly when your background worker isn't running.
