# 16. Review pane score filtering

*Started 2026-11-21 20:41 · session `7778911b-7b7e-4b9b-895a-56e012a88a3b`*

---

## 🧑 Prompt

In the review pane, add a way to filter objects by score. Some videos have a huge number of false positives

---

### 🤖 Claude

Found the object list filters in `panels.js`/`state.js`; reading them now.

---

### 🤖 Claude

Score helpers added to `state.js`; now wiring the min/max score inputs into the objects pane.

---

### 🤖 Claude

Unit tests pass. Now checking it in the real UI via the web mock server.

---

### 🤖 Claude

Mock server is up; opening the fixture job's review screen to try the filter.

---

### 🤖 Claude

The control renders and rows show scores. Setting min score to 0.5 to check filtering.

---

### 🤖 Claude

List and timeline both filter (3 of 8 shown), and the collapsed low-risk group opens automatically. Running the web and repo-rule tests, then committing.

---

### 🤖 Claude

main moved on; rebasing onto it.

---

### 🤖 Claude

I added a score filter to the review pane, and it's merged into `main`.

**What you get**
- **Score range:** the Objects tab's filter row now has a min and a max score box, `score [0] – [1]`. The list and the timeline rows both show only objects whose best detection score is in that range.
- **Turning off false positives:** set the range to something like `0 – 0.4`, then click the existing **"All shown: don't redact"** button. That switches off every weak detection at once, and Z undoes it.
- **Scores shown:** each row now shows the object's score ("score 0.45"), and so does the hover text on a Sheet thumbnail.
- **Hidden groups open:** while the range is narrowed, the normally collapsed "Low-risk / already redacted" group opens, so matching objects in it aren't hidden.
- **Regions you drew are left out:** while the range is narrowed, they disappear from the list. They have no detector score, so the bulk switch-off can't reach them.

An object's score is the highest score across its own detections. The plan already stores these, so nothing changed on the server. The work is in `state.js` and `panels.js`.

**Tests:** I added `tests/web/state.test.mjs`, a unit test for the score and range logic, and the web tests pass. I tried it in the mock server: setting the minimum to 0.5 cut the list and timeline from 8 objects to 3. `main` had moved on with the zoom/pan work, so I rebased onto it and fixed one simple conflict in the test file. I re-ran the tests after the rebase but didn't try the UI again.
