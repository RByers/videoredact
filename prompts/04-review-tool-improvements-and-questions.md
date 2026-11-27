# 04. Review tool improvements and questions

*Started 2026-11-21 16:34 · session `d7298127-59bc-4be0-be05-1261b5930c83`*

---

## 🧑 Prompt

Make the following improvements to the review tool:

* It's unclear how to remove an object once created - give each object a clear way to delete it (but ensure user intent such as by a second click). Eg. include both a delete and edit button at the right of each region card 
* "Region brush" is unclear, call it "New region"
* Clicking on the timeline in the object tracks seems to cause the timeline to jump to the end. I'd expect it to jump to that position, same as when clicking on the top part of the timeline. 
* Remove the explicit "licenses" tab next to "queue", just rely on the "non-commercial demo" to open it
* Make it easy to remove a keyframe after it's added. 
* Scrubbing on the timeline selects text


Then answer the following questions (and optionally make improvements if obvious how):

* Where is review data (eg. manual tracks) stored? How can I be sure it won't get lost? Can I copy/save the files for later?
* What is the larger rectangle surrounding a region for?
* The "tracker" seems not very useful it creates a ton of keyframes, often incorrectly. What is it supposed to do?

---

### 🤖 Claude

Reading the review UI code (panels/timeline/review.js) — found the cause of the timeline jump-to-end; now looking at the inspector before editing.

---

## 🧑 Prompt

Add a context menu, eg. right click on a keyframe icon should have 'delete'.

*(sent while Claude was working)*

---

### 🤖 Claude

Will do — I'll add a right-click context menu on keyframe markers (timeline) with Delete.

---

### 🤖 Claude

Edits are in (Edit/Delete on cards, context menus, rename, timeline fix); now checking nothing else referenced the removed Licences tab, then testing in the browser.

---

### 🤖 Claude

Checking how review edits are persisted (to answer your storage question), then I'll test the UI in a separate sandboxed server so your running one isn't touched.

---

### 🤖 Claude

Code changes done; now spinning up a separate test server on a copy of one job to verify in the browser.

---

### 🤖 Claude

Licences tab is gone. Pane is small; let me enlarge and check the review page loaded.

---

### 🤖 Claude

Track click lands at the right frame (6864, not the end) and scrubbing selects no text. Now the keyframe context menu:

---

### 🤖 Claude

Keyframe delete via right-click works. Testing the two-click Delete on the card, then undo:

---

### 🤖 Claude

Layout shifted (selection added a bulk row), so my clicks missed. Retrying at the new position:

---

### 🤖 Claude

Two-click delete + undo works. Checking the box right-click menu and the Edit tab:

---

### 🤖 Claude

The selection bulk-bar appearing/disappearing shifts the cards under the cursor (my click just armed Delete by accident — the confirm step caught it). I'll make that bar stable:

---

### 🤖 Claude

All verified. Running the test suite for anything touching the static UI, then cleaning up the test server.

---

### 🤖 Claude

I've made all six changes and added the right-click menu you asked for. I tested them in the browser on a copy of your bodycam job, using a separate server, so your real job and running server weren't touched. The web and unit tests pass. Nothing is committed.

## Changes

- **Deleting and editing objects:** each card in the Objects list now has **Edit** and **Delete** buttons on the right. The first click on Delete changes it to **Confirm?**, and a second click within 4 seconds deletes. Z undoes it. Objects the detector found can't be deleted, to keep the audit trail; their Delete button is greyed out with a tooltip telling you to untick "redact" instead.
  - I also stopped the Objects list from shifting up and down when you select or deselect something. While testing, that shift made a click land on Delete by accident, and the confirm step caught it.
- **"Region brush" is now "New region"**, including the B key's entry in the shortcuts help and the setup screen hint.
- **Clicking a track jumped to the end:** fixed. Clicking selected the object, which redrew the timeline rows before the click position was read. The row had zero width at that moment, so every click mapped to the last frame. It now jumps to the clicked frame ([timeline.js](../videoredact/web/static/timeline.js)).
- **Licences tab** is removed. The NON-COMMERCIAL DEMO badge still opens that page.
- **Removing keyframes:**
  - Right-click a keyframe diamond on the timeline for **Delete keyframe** or **Go to keyframe**.
  - Right-click a box on the video for **Add keyframe here** or **Delete keyframe here**, plus Edit, Redact / Don't redact and Delete object.
  - Right-click a timeline bar for Add keyframe at that frame, Edit, toggle redaction and Delete object.
  - In the Edit tab, "Add key here" becomes **Remove key here** when you're on a keyframe, and each row in the keyframe list has a Delete button.
- **Scrubbing selected text:** fixed. The timeline no longer selects text while you drag.

## Your questions

**Where is review data stored?** In `~/RedactWork/jobs/<job id>/`. The current state of your regions, keyframes and toggles is `plan.json`. `plan.ops.jsonl` records every edit along with how to reverse it, which is what undo and redo use. Each edit is saved to disk as soon as you make it, and a file is never left half-written.

**How could it get lost?**
- **Deleting ("purging") the job** removes the whole folder, including your edits.
- **Re-running the plan stage** won't overwrite your edits unless you force it. If you do, the old plan is kept as `plan.rev<N>.json` and the edit history is renamed with a timestamp.
- **Time Machine:** your work folder is currently included in backups. The app's own safety check actually recommends excluding it, because it holds unredacted video. So don't count on Time Machine for this.

**Can I save a copy?** Yes. The Output tab now has **Download plan.json**, which saves a small file with only boxes and settings, no video. Copying `plan.json` out of the job folder works too. There's no button to load one back in yet; you'd have to copy the file back into the job folder with the server stopped.

**The larger rectangle around a region** is the area that actually gets pixelated. Your box is enlarged by a margin for its class plus the overall "Buffer" setting (Edit tab → "All objects: style and buffer"). The margin guards against a box that's slightly off and against blur bleeding past the edge. Untick **areas** in the transport bar to hide it.

**The tracker** ("Track (T)" / follow object) starts from your box on the current frame. It follows the image texture inside the box for up to 10 seconds in each direction, stops at shot cuts or when it loses the target, and pulls the box onto nearby face or plate detections. The result is meant to be ordinary keyframes you then correct.
- **Why so many keyframes:** it keeps a keyframe wherever straight-line movement between neighbours would be off by more than 1 pixel. Tracking always jitters a little, so you get a keyframe every few frames.
- **Why it's often wrong:** it works best on a well-lit, textured object that moves smoothly. Dark, low-detail bodycam footage at night is about its worst case.
- **What to use instead:** for something mostly still on screen, "follow scene" or a few hand-placed keyframes is usually better. Loosening that 1-pixel limit would give far fewer keyframes; that's a one-line setting in `videoredact/track/follow.py` if you want to try it.

Should I add an "Import plan" button to load a downloaded plan.json back in? Yes or not now.

---

## 🧑 Prompt

Yes, add import

---

### 🤖 Claude

Import restores the plan exactly, refuses a file from a different video, and Z undoes it in one step. Cleaning up and re-running tests:

---

### 🤖 Claude

The Output tab now has an **Import plan.json...** button next to **Download plan.json**. I tested it on a copy of your bodycam job: I deleted the region, then imported a plan downloaded earlier, and the result matched the original exactly.

How it behaves:
- **What it replaces:** all objects, plus the style, buffer and audio settings, with what's in the file. If the job already has objects, it asks you to confirm first.
- **Undo:** the import is a single edit, so one press of Z puts back everything that was there before. It's also recorded in the edit history like any other edit.
- **Wrong video:** it refuses a plan made for a different video (different size, frame count or frame rate) and says why. It also rejects files that aren't videoredact plans.
- **No server changes:** it uses the same edit mechanism as everything else in the review screen ([edits.js](../videoredact/web/static/edits.js), [panels.js](../videoredact/web/static/panels.js)).

I didn't click through the file-picker itself in the browser; the restore it feeds into is what I tested. The web and unit tests pass.

Nothing is committed yet, including the earlier review-UI changes. Your own uncommitted server changes are untouched. Should I commit the review-UI changes now, or not yet?

---

## 🧑 Prompt

Commit the working tree changes with a sensible message.

---

### 🤖 Claude

Three unrelated changes are in the tree (your shutdown fix, my review-UI work, the time log), so I'll make three commits on `main`, following the repo's existing history (no remote is configured).

---

### 🤖 Claude

I committed everything on `main` as three separate commits, because the changes covered three unrelated things. The working tree is now clean.

- `eb0fbe5` **Shut down promptly on ^C / SIGTERM**: your server changes. The server now closes live-update connections and starts stopping the background worker as soon as you press ^C. A second ^C kills the worker.
- `0dd9583` **Review UI: delete/edit on object cards, context menus, plan import/export**: all of this session's review-screen work.
- `3e214ea` **Time log: 50 min operator time at first manual test**: your `docs/TIME_LOG.md` update.

I committed straight to `main` because that's how the earlier commits in this repo were made. The repo has no remote configured, so nothing was pushed.
