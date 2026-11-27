# 08. Verify fail error meaning

*Started 2026-11-21 16:49 · session `53905983-d0ae-4558-a9ac-6f1fc882ee0a`*

---

## 🧑 Prompt

I got a "verify fail", what does that mean? 

<pasted_content id="b97f">
verify logClose

```
2026-11-21 16:40:13,633 INFO start stage=verify actor=worker args=[]
2026-11-21 16:40:26,052 INFO verify fail in 12.4s: {'bytescan': 'fail', 'redetect': 'warn'}
2026-11-21 16:40:26,062 INFO done in 12.4s outputs=['verify/report.json']
```
</pasted_content id="b97f">

---

### 🤖 Claude

Found the job's report; reading the failing check details now.

---

### 🤖 Claude

Running from the main checkout instead, since the worktree has no vendored ffprobe.

---

### 🤖 Claude

"Verify" is the last check before export. It re-reads the rendered `out.mp4` and runs 10 tests on it, and the whole result is "fail" if any one test fails. Your job (`j_cd5f783bd0`, `crowd_tessa_demo_720p.webm`) had one test fail and one give a warning.

## `bytescan: fail` is a false alarm (a bug in our code)

This test searches the output file's raw bytes for any text copied from the source, such as tag values or the file name, so that no identifying metadata gets through. It reported finding source string #7. I worked out what that string is: `isomiso2avc1mp41`.

- The source `.webm` was evidently converted from an MP4 at some point, and it kept a `COMPATIBLE_BRANDS = isomiso2avc1mp41` tag.
- Our output is an MP4, so its header contains that same string at byte 16. That's a standard file-type marker, not leaked data.
- `compatible_brands` is already meant to be skipped: it's in `IGNORED_SRC_TAG_KEYS` in [hygiene.py:28](../videoredact/verify/hygiene.py:28). But that list is lowercase, and WebM files store tag names in uppercase (`COMPATIBLE_BRANDS`, `ENCODER`, `HANDLER_NAME`…). The check at [hygiene.py:126](../videoredact/verify/hygiene.py:126) is case-sensitive, so the skip never matches.

The fix is one line: compare `k.lower()` against the list. Any WebM or MKV source with those tags will hit this until it's fixed.

## `redetect: warn` is real and needs your review

A second face detector, separate from the one that made the redaction plan, ran on the output. It found **3,025 detections that are confident and persist across frames, on all 250 frames**, that are less than 90% covered by redaction. Each of these blocks export until it's resolved in review.

It also found 701 low-confidence or brief clusters. Those are informational only and don't block export.

In a crowd clip, this usually means many faces were never put in the plan, though some could be false hits. Look at the residual items in the review UI to see which.

Should I fix the uppercase tag-name bug in `hygiene.py` now, or leave it for later?

---

## 🧑 Prompt

Yes, fix it

---

### 🤖 Claude

Most tests were skipped, and the run may have imported the main checkout's code instead of this worktree's. I'll rerun with the worktree on the path and the ffmpeg tools available.

---

### 🤖 Claude

In the meantime, I'll re-run verify's bytescan logic on your actual job using the fixed code.

---

### 🤖 Claude

Bytescan now passes on your real job. Waiting for the full verify/fault test suite to finish.

---

## 🧑 Prompt

For the purposes of this demo, the verify step can be less thorough. Only keep high-confidence tests.

---

### 🤖 Claude

The test run that just finished was for the case-insensitive tag fix. I'll check its result, then find the tests and code that depend on redetect, fidelity and bytescan blocking.

---

### 🤖 Claude

Now making the code change.

---

### 🤖 Claude

Code is done. Next, updating the tests that expected PSNR, face re-detection or source-string hits to block.

---

## 🧑 Prompt

Output videos will often have unredacted faces. Update any docs which suggested that it was an error to end a video with faces in it. It's up to the operator to choose which faces should be redacted.

*(sent while Claude was working)*

---

### 🤖 Claude

Fixing unused imports from the test edit, then I'll find docs that call faces left in the output an error.

---

### 🤖 Claude

Checking UI text and the export gate for wording that treats faces as errors, while the full test run goes in the background.

---

### 🤖 Claude

The UI and export-gate code that handles residuals is still there, but it never runs now because verify always reports zero residuals. These are code paths rather than docs, so I've left them alone. Waiting for the full render test suite.

---

### 🤖 Claude

All render tests passed, with one skipped. Next I'll re-run verify on your crowd job using the new code. This overwrites that job's `verify/report.json`, the same as re-running the stage from the UI.

---

### 🤖 Claude

That run imported the main checkout's unchanged code rather than this worktree's: running from the main checkout's folder put it first on the import path. Re-running from the worktree:

---

### 🤖 Claude

Verify now blocks only on the deterministic checks, the tag-name bug is fixed, and the docs now say faces left in the output are the operator's choice. All render tests pass, and your crowd job (`j_cd5f783bd0`) now passes verify. Nothing is committed yet.

**Bug fix:** in [hygiene.py:126](../videoredact/verify/hygiene.py:126), the list of source tags to ignore is now checked case-insensitively. That fixes the false positive on WebM sources, whose tag names are uppercase.

**Which verify checks still block** ([verify/\_\_init\_\_.py](../videoredact/verify/__init__.py)):
- **Still fail or warn:** frame count, timestamps, every planned box painted, pixelation, container, exiftool metadata, audio, and the byte-scan hits for encoder signatures and GPS strings.
- **Report only, never fail or warn:**
  - **Face re-detection:** it still runs. Faces not covered by a box go in the report's informational list (731 on your clip), with none blocking. Because the list of blocking faces is now always empty, the review UI shows no blocking face items and the export gate has none to wait for.
  - **Outside-box PSNR** (picture quality outside the boxes).
  - **Source-string hits in the byte scan.**

**Tests:**
- Added a test for the uppercase-tag case.
- Removed the "source string in the file bytes" case from the list of faults that must fail verify; a new test checks it's reported but doesn't fail.
- "Content delayed 1 frame" now only has to fail the coverage check.
- The real-sample test now expects the uncovered face to show up as informational rather than block export.

**Docs:** I updated the README known limitations, ARCHITECTURE (the P0 review-item row and the validator note), CONTRACTS §5.7 and §5.8, REQUIREMENTS R-15 and T-06, and VALIDATION_PLAN V-B and V-I. They now say faces left unredacted are expected and the operator decides which to redact.

**Watch for this:** your main checkout at `~/code/videoredact` has uncommitted changes to `common/plan.py` and `materialize.js`. When I accidentally ran verify against that code, the pixelation check failed on your job; with this branch's code it passes. My guess is that verify's reference painting comes from plan code that no longer matches what the renderer used. Expect real pixelate failures on existing renders once those changes land, until the videos are re-rendered.

The UI and export-gate code for blocking face items is still in place but never triggers now. Re-detection also still costs its share of the 12 s verify run. I can skip it entirely if you'd rather have speed than the informational list.

Should I commit these changes on this branch, or hold off for now?

---

## 🧑 Prompt

Commit to main

---

### 🤖 Claude

Main has moved since this branch was created, so I'll rebase onto it first.

---

### 🤖 Claude

Rebased cleanly. Running the fast verify tests on the rebased code, and checking the main checkout's state before fast-forwarding it.

---

### 🤖 Claude

The tests pass and the main checkout is now clean, on `main`. Fast-forwarding main:

---

### 🤖 Claude

The commit is on `main` as `0194551`. Main had moved ahead three commits since I branched, so I rebased onto it first. The rebase was clean and the fast verify and fault tests still pass. I then fast-forwarded `main` in `~/code/videoredact`, which had no uncommitted changes by then. Nothing was pushed.

The uncommitted changes to `plan.py` and `materialize.js` I flagged earlier seem to have landed as "Motion margin: lag cap, ramp at keys…". If so, renders made before that commit may now fail the pixelation check, and re-rendering them should clear it.
