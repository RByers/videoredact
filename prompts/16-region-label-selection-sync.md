# 16. Region label selection sync

*Started 2026-11-21 20:40 · session `64b4ca2a-2e9c-4be2-8774-75caed2a7055`*

---

## 🧑 Prompt

Clicking on a region label in the review video pane should select that region in the objects panel

---

### 🤖 Claude

The label has `pointer-events: none`, so clicks fall through to the video. Checking what selection does in the objects panel next.

---

### 🤖 Claude

No DOM test harness here, so I'll implement and verify in the browser against the mock server.

---

### 🤖 Claude

Now verifying in the browser. Let me see how to run the mock server.

---

### 🤖 Claude

Redirected to setup; checking the review route format.

---

### 🤖 Claude

Seeking didn't apply; I'll click the timeline instead.

---

### 🤖 Claude

Now clicking the "motion path" label on the video.

---

### 🤖 Claude

Selected, and redaction wasn't toggled. Checking that it switches back from the Review tab and that a second click doesn't toggle redaction.

---

### 🤖 Claude

Works: switches back to Objects, row highlighted, redaction unchanged. Cleaning up, running the web tests, and committing.

---

### 🤖 Claude

Clicking a region's label on the review video now selects that region in the Objects panel. The change is committed and fast-forwarded onto `main` (cb5666e).

**What was wrong:** the label was set to ignore the mouse (`pointer-events: none` in the stylesheet), so clicks went through to the video underneath.

**What a label click does now** ([review.js](../videoredact/web/static/review.js), [panels.js](../videoredact/web/static/panels.js), [style.css](../videoredact/web/static/style.css)):
- It pauses the video and selects the region. Shift, Cmd or Ctrl adds it to or removes it from the current selection, the same as on the box.
- It switches the side panel to the Objects tab, unless you're on Edit, which already shows the selected region.
- It opens the region's group if it was collapsed and scrolls the region's row into view.
- Unlike clicking the box, it never starts a drag and never switches redaction on or off. Clicking a box that is already selected still toggles its redaction, as before.

I tried it in the in-app browser against the mock server. Clicking a label selected and highlighted the region's row without changing its redaction, and clicking it from the Review tab switched back to Objects. The web tests pass. There's no browser-level test for this, because the test suite doesn't drive the page.

One thing I noticed but didn't change: a region at the very top of the frame has its label drawn above the video, where it gets cut off, so its label is hard to click.
