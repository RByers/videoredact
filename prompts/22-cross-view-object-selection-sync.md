# 22. Cross-view object selection sync

*Started 2026-11-27 09:29 · session `e1718278-3491-47c5-af29-a2961c8b1e17`*

---

## 🧑 Prompt

When an object is selected in either the timeline or objects view, make sure to select and scroll to highlight the matching object in the other view.

---

### 🤖 Claude

Found both views (timeline rows in `timeline.js`, object list in `panels.js`); now checking how `E.select` and `S.revealObject` connect them.

---

### 🤖 Claude

Also stop `reveal` from expanding a collapsed group for an object that's filtered out of the list:

---

### 🤖 Claude

No DOM test harness here, so I'll check it in the real UI. Looking at how to get a review screen up:

---

### 🤖 Claude

Only 8 objects in the fixture — not enough to need scrolling — so I'll pad the scratch copy of the plan to ~120 objects.

---

### 🤖 Claude

Review screen is up with 120 objects. Test 1: click an object far down the Objects list and check the timeline scrolls to it.

---

### 🤖 Claude

Test 2: the reverse — scroll the timeline back to the top, click an object there, and check the Objects list scrolls to it (and the timeline row stays put).

---

### 🤖 Claude

Both directions work. Cleaning up and running the web tests, then committing and merging to main.

---

### 🤖 Claude

Main has moved on; rebasing onto it and fast-forwarding.

---

### 🤖 Claude

Selecting an object in the timeline or the Objects list now also scrolls the other view to that object. The highlight was already shared between the two views; the scrolling was what was missing. The change is merged into `main` as `d786ea3`.

- **Timeline** ([timeline.js](../videoredact/web/static/timeline.js)): when the selected object changes, its row scrolls into view.
- **Objects list** ([panels.js](../videoredact/web/static/panels.js)): when the selected object changes, the list scrolls to it. If the object's group is collapsed, the group opens, but only if the current filter shows that object.
- **The view you clicked in stays put.** Rows that are already on screen don't move.
- The Objects list only scrolls while its tab is open. Selecting something while you're on the Review, Edit or Output tab won't switch tabs.
- Selections made outside these two views also scroll both: clicking a box on the video, Tab to the next object, or a group's "select" button.

I tested it in the review screen against the mock server, with the test clip padded to 120 objects. Clicking the last object in the list scrolled the timeline down to its highlighted row. Clicking a row near the top of the timeline scrolled the list back up to that object, and the timeline itself didn't move. The web tests pass. There's no automated browser test for the scrolling itself, because this project has no setup for testing the page in a browser.
