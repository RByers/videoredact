# 25. test_serve_end_to_end flakiness

*Started 2026-11-27 09:43 · session `adb30e98-e9c3-4d20-9e9f-7ce61bf08d6a`*

---

## 🧑 Prompt

Investigate and fix flakiness of the test_serve_end_to_end test

---

### 🤖 Claude

Let me run it in a loop to see how it fails.

---

### 🤖 Claude

Batches are already safe (the signature is taken before `batch_summary` re-reads the file); only jobs have the read-then-stat order. Fixing that:

---

### 🤖 Claude

Small refinement: a job that appears after the pre-stat should record `()` so it's re-sent next tick, rather than falling back to the racy stat.

---

### 🤖 Claude

With the delay now between the stat and the read, it passes 3/3 in ~1.5 s. Now the plain fix, many times, plus the rest of the server suite:

---

### 🤖 Claude

It still fails inside the full server suite — a different cause, apparently. Looking:

---

### 🤖 Claude

Port 8713 is already in use. Checking who holds it:

---

### 🤖 Claude

`serve` already supports port 0 (random) and prints the actual URL, so the test just needs to stop pinning a port and read it from that line.

---

### 🤖 Claude

Fix the comment alignment, then verify — including while another copy holds a port, and with two runs at once:

---

### 🤖 Claude

My parsing was wrong — the line has a prefix. Extract the URL with a regex instead:

---

### 🤖 Claude

Full suite: 293 passed, 28 skipped. Committing and fast-forwarding `main`:

---

### 🤖 Claude

Main has moved on; rebasing onto it first.

---

### 🤖 Claude

The main checkout is clean, so a fast-forward there is safe:

---

### 🤖 Claude

I fixed `test_serve_end_to_end`. It was flaky for two separate reasons, and one of them was a real bug in the app. The fix is on `main` as 506ed37.

**1. Race in the live event stream that could drop a job's last status change** ([routes_jobs.py](../videoredact/server/routes_jobs.py:298))
`collect_events` read each `job.json` first and then checked the file's modified time and size to see whether it had changed. If the worker rewrote the file between those two steps, the stream paired the new modified time and size with the old contents ("processing"). After that the file looked already sent, so the final "review" status never went out. The test then waited for its 60 s stream to end and failed with `'processing' == 'review'`. The real UI can miss a job finishing the same way.
- I confirmed it by adding a 0.2 s delay at that point: the test failed 3 out of 3 times, each after ~61 s.
- The fix checks each file before reading it. The worst case now is one duplicate event. With the same delay moved into the new gap, it passes 3 out of 3 in ~1.5 s.
- Batch updates already did the check first, so they needed no change.

**2. Fixed port 8713** ([test_server_serve.py](../tests/server/test_server_serve.py))
While I was working, a test run from another session (the `pixelation-size-scaling` worktree) was running this same test and holding port 8713. Our run got "Address already in use". The test now starts the server on port 0, which lets the OS pick a free port, and reads the address from the URL the server prints.

**Test results:**
- The test passed 40 times in a row on its own.
- It passed 30 out of 30 with two loops running at the same time, so the runs overlapped.
- The server tests passed (88), and the full suite passed (293 passed, 28 skipped).
- I rebased onto the latest `main` before fast-forwarding, and the server tests passed again after the rebase.
