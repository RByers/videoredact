# 19. Batch deletion with cleanup

*Started 2026-11-27 09:00 · session `4a008b95-9bc8-455a-88cf-c8bcee91a0f2`*

---

## 🧑 Prompt

Add an option to the UI to delete a batch including cleaning up all of its working files (since this is destructive, make sure to get user confirmation).

---

### 🤖 Claude

Purge-per-job already exists server-side; I'm adding a batch-level delete endpoint that reuses it, then a confirmed button on the Queue screen.

---

### 🤖 Claude

Writing the backend: a `DELETE /api/batches/{bid}?confirm=<bid>` endpoint that shares the job-purge code and refuses (409) if any job is queued or running.

---

### 🤖 Claude

I'll also emit a `batch_deleted` SSE event so other open tabs drop the card immediately.

---

### 🤖 Claude

Now the frontend: API call, a reusable confirm dialog, and the button on the batch card.

---

### 🤖 Claude

Now the tests and contract docs.

---

### 🤖 Claude

Tests running; checking the summary line.

---

### 🤖 Claude

Only `test_serve_end_to_end` fails; checking whether it fails on `main` too (it feeds a dummy `a.mp4`, unrelated to my change).

---

### 🤖 Claude

Passes on main when run alone — let me run it alone with my change.

---

### 🤖 Claude

It passes 3/3 alone; rerunning the full suite once to check whether it's a flake.

---

### 🤖 Claude

All 164 pass (the earlier `test_serve_end_to_end` failure didn't reproduce). Now checking the UI in the browser.

---

### 🤖 Claude

Button shows. Testing the dialog: Cancel first, then confirm on the manual batch.

---

### 🤖 Claude

Escape cancelled with nothing deleted. Now confirming the delete (this is a scratch fixture work root, not real data).

---

### 🤖 Claude

Works end-to-end. Stopping the server and committing to `main`.

---

### 🤖 Claude

That exit is just the dev server I stopped. Main checkout is clean on `main`, so fast-forwarding it.

---

### 🤖 Claude

Every batch card on the Queue screen now has a **Delete batch** button. It removes the batch and all of its working files, but only after you confirm. It's on `main`.

**How it works**
- **Button:** it's greyed out while any of the batch's videos is queued or still processing. The tooltip says to cancel the batch first.
- **Confirmation:** clicking it opens a pop-up that lists what will be deleted: the working copies of the sources, proxies, detections, review edits, renders, verify reports and logs. If any video hasn't been exported, it warns in red that the review work will be lost. It also says the original files and anything already exported to the stick are kept. Escape or Cancel closes it without deleting anything.
- **Server side:** I added a delete endpoint for batches (`DELETE /api/batches/{bid}?confirm=<bid>`) in [routes_jobs.py](../videoredact/server/routes_jobs.py). It deletes everything or nothing: if any video in the batch is queued or processing, it refuses and deletes nothing. It reuses the existing per-video delete code, which I moved into a shared helper.
- **Other open tabs:** when a batch is deleted, the server now sends a `batch_deleted` event over the live updates, so any other open tab drops the card straight away.
- I added the endpoint and the event to [CONTRACTS.md](../docs/CONTRACTS.md).

**Testing**
- I added two tests in [test_server_api_basic.py](../tests/server/test_server_api_basic.py). They cover the confirm check, refusal while busy, removal of every file, other batches and the original videos being left alone, and the new event.
- The server, web and unit suites pass: 164 tests.
- One full run had a single failure in `test_serve_end_to_end` (a status mismatch). It passed in all later runs, including three on its own, and the full suite has passed since, so I treated it as an intermittent failure.
- I also tried it in the real app on a scratch copy of the test data. Escape left everything in place, and confirming deleted that batch's file and video folder while the other batch and the original video stayed.
