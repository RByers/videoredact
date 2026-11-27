# 31. Verification error and demo overrides

*Started 2026-11-27 10:05 · session `8c4173b4-1d9c-4760-a9aa-1f3835e87753`*

---

## 🧑 Prompt

in my last verify run i got an error: "cell mean off by -4.1 levels in box (658,442,696,492), first frame 89" - fix it and generally make verification less strict for the purpose of this demo. Provide a button to override failing verification and export anyway.

---

### 🤖 Claude

Found the pixelate check (`CELL_BIAS = 4` levels — the -4.1 just tripped it). Now looking at the export gate to add an override.

---

### 🤖 Claude

Now the client-side `gate()` function:

---

### 🤖 Claude

Now run the fault-injection tests (including slow ones) to make sure real defects are still caught.

---

### 🤖 Claude

All 23 fault-injection cases (incl. slow) are still caught with the looser thresholds. Now the override.

---

### 🤖 Claude

Now the UI.

---

### 🤖 Claude

The app has a styled `dialog.confirm`; let me use it instead of native `confirm()`.

---

### 🤖 Claude

Adding tests: server override accepted, and gate/export with override in the stage.

---

### 🤖 Claude

`test_fixture_render_is_painted` fails on the clean tree too (pre-existing, not mine). Running the full suite now, plus checking where `main` is.

---

### 🤖 Claude

Both failures look like pre-existing render/test issues; confirming the e2e one on the clean tree too.

---

### 🤖 Claude

Both failures reproduce without my changes. JS syntax check, then commit and merge.

---

### 🤖 Claude

Main moved again during the rebase; rebased cleanly. Re-running the touched tests on top of it, then fast-forwarding `main`.

---

### 🤖 Claude

Both changes are done and fast-forwarded onto `main` (bb58110). Your "cell mean off by -4.1 levels" error was one pixelation cell coming out just over the old 4-level limit.

**Less strict verification** ([verify/__init__.py](../videoredact/verify/__init__.py:42)):
- **Pixelation cells:** a cell's average can now be off by up to 10 levels (was 4), so your -4.1 now passes.
- **Pixels allowed to differ:** up to 2% of the pixels inside a box can differ from what's expected (was 0.5%).
- **Badly wrong pixels:** a few are now allowed (up to 0.2%). Before, a single one failed the check.
- **Colour:** the colour tolerance is a bit wider (4× instead of 3×).

Verification still catches real rendering mistakes. I re-ran the 23 tests that deliberately break a render (wrong block size, a box missing for a frame, timing shifted, metadata left in, and so on), and all 23 still fail verification as they should.

**Override button:**
- **Export panel:** when a failed verification is the *only* thing blocking export, a red **"Export anyway (override failed verify)"** button appears. It opens a confirmation dialog listing the failed checks and what went wrong.
- **What it skips:** only the failed verification. It still blocks if the verify report is out of date, if blocking or unvisited review items are open, or if the source file has changed.
- **Record:** an overridden export is marked `verify_overridden` in `export/manifest.json` and logged in the audit log.
- **Command line:** `redact export JOB DEST --override-verify` does the same.

**Tests:** the full suite has 2 failures, `test_fixture_render_is_painted` and `test_manual_flow_end_to_end`. Both are pixelation tests and fail the same way without my changes, so I left them alone. Everything else passes, including new tests for the override. I didn't click the new button in the running app.

To see the new limits on your clip, run render + verify again.
