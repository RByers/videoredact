# 08. Duplicate libavdevice classes error

*Started 2026-11-21 16:58 · session `a2d7ba7d-3758-4ec9-abbe-eea60489df8b`*

---

## 🧑 Prompt

I'm seeing this error on the console, fix it: 

<pasted_content id="8d7e">
objc[27947]: Class AVFFrameReceiver is implemented in both /Users/rbagent/code/videoredact/.venv/lib/python3.12/site-packages/cv2/.dylibs/libavdevice.63.1.102.dylib (0x1062b4328) and /Users/rbagent/code/videoredact/.venv/lib/python3.12/site-packages/av/.dylibs/libavdevice.63.1.102.dylib (0x10c1083a8). This may cause spurious casting failures and mysterious crashes. One of the duplicates must be removed or renamed.
objc[27947]: Class AVFAudioReceiver is implemented in both /Users/rbagent/code/videoredact/.venv/lib/python3.12/site-packages/cv2/.dylibs/libavdevice.63.1.102.dylib (0x1062b4378) and /Users/rbagent/code/videoredact/.venv/lib/python3.12/site-packages/av/.dylibs/libavdevice.63.1.102.dylib (0x10c1083f8). This may cause spurious casting failures and mysterious crashes. One of the duplicates must be removed or renamed.
</pasted_content id="8d7e">

---

### 🤖 Claude

Writing a small post-install patch that renames OpenCV's copy of the clashing classes; now testing it on the real venv.

---

### 🤖 Claude

Warning gone. Now wiring it into both installers and running tests.

---

### 🤖 Claude

Bundle includes `scripts/` via git archive, so `$R/scripts/patch_cv2_objc.py` exists at install time.

---

### 🤖 Claude

Smoke test passes with no ObjC warnings. Waiting on the full test suite (with media/models enabled).

---

### 🤖 Claude

The full test suite with media and models enabled is still running in the background. I'll pick up when it finishes.

---

### 🤖 Claude

The warning is gone. Importing both `cv2` and `av` no longer prints any `objc[…]` lines. The test suite passed with media and models enabled (268 passed, 28 skipped), and so did the smoke test.

**Cause:** OpenCV and PyAV each ship their own copy of FFmpeg's `libavdevice`. Both copies define the same two Objective-C classes, `AVFFrameReceiver` and `AVFAudioReceiver`, which are used for camera and microphone capture. We need both libraries, so dropping one wasn't an option.

**Fix:** I renamed the two classes in OpenCV's copy only, which is what the error message itself suggests. The new names are the same length (`CV2FrameReceiver`, `CV2AudioReceiver`), and the library is re-signed the same way the wheel originally was. Nothing in the app records from a camera or microphone, so nothing depended on those names. A quick sanity check is that `codesign` still reports the same identifier.

- [scripts/patch_cv2_objc.py](../scripts/patch_cv2_objc.py) does the rename and is safe to run more than once. It writes a new file and swaps it in, so uv's package cache isn't modified.
- [scripts/install_deps.sh](../scripts/install_deps.sh) and [scripts/install_bundle.sh](../scripts/install_bundle.sh), the offline USB installer, both run it after `pip install`. A fresh install or reinstall of OpenCV gets patched automatically.
- I also removed the outdated "harmless ObjC warnings" comment in [redetect.py:27](../videoredact/verify/redetect.py:27).

I already patched your main `.venv` directly, so the warning is gone there now. If you ever upgrade OpenCV by hand outside the installers, rerun:
```bash
.venv/bin/python -I scripts/patch_cv2_objc.py
```

Nothing is committed yet. Should I commit this on the branch?

---

## 🧑 Prompt

Commit and rebase on main

---

### 🤖 Claude

I committed the fix and rebased it onto main with no conflicts.

- The commit is `dea8629` ("Rename OpenCV's duplicate libavdevice ObjC classes at install time"). It now sits on top of main's latest commit, `0194551`.
- I re-ran the fast tests after the rebase and they pass (155 passed, 143 skipped). I didn't re-run the full media/models suite.
- The repo has no remote, so nothing was pushed.

AGENTS.md says finished work should be merged straight into `main` with a fast-forward, but you only asked for a rebase, so `main` doesn't have the commit yet. Should I fast-forward `main` to it now, or leave it for later?

---

## 🧑 Prompt

Fast-forward main

---

### 🤖 Claude

`main` is fast-forwarded and now ends at `dea8629`, the libavdevice class-rename fix. The main checkout had no uncommitted changes, so the merge went through cleanly. Nothing was pushed because the repo has no remote.
