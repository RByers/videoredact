# 31. Region overlays filtering with objects

*Started 2026-11-27 10:06 · session `5747016c-d989-4f55-8d11-340afb9addab`*

---

## 🧑 Prompt

when objects are filtered, also don't show the region overlays on the video for the objects which are not being disabled in the object view

---

### 🤖 Claude

Found it: the video overlay draws every object regardless of the filter. Adding a shared filter predicate and applying it in `renderOverlay`.

---

### 🤖 Claude

Good — "view" and "sel" both re-render the overlay. Now a test, then run the suites.

---

### 🤖 Claude

Code change done and unit tests pass; trying to spin up the mock server to check it in the browser (needs ffmpeg from the main checkout's vendor dir).

---

### 🤖 Claude

Mock server is up with a fixture job; now checking in the browser that filtered-out boxes disappear from the video.

---

### 🤖 Claude

Works in the real app. Cleaning up and landing on main.

---

### 🤖 Claude

That exit is just the mock server I stopped. Merging into main now.

---

### 🤖 Claude

I read "not being disabled" as "not being displayed": objects the filter hides from the objects list and the timeline no longer draw a box on the video. This is on `main` as 184c3a7.

- **Where:** the box-drawing code in [review.js](../videoredact/web/static/review.js) now skips objects that don't match the current filter. It uses the same matching rule as the objects list and the timeline, which I moved into its own function, `passesFilter` in [state.js](../videoredact/web/static/state.js), so all three always agree.
- **Exception:** selected objects, and the box you're dragging, still show even when the filter hides them. Without this, a region you just drew that doesn't match the filter would vanish while you're editing it. If you'd rather they hide too, it's a one-line change.
- **Redaction preview:** the preview still blurs every redacted object, since the export redacts them whether or not they're filtered. Only the outline boxes follow the filter.
- **Speed:** when no filter is set, nothing extra runs while the video plays.

**Testing:** I added a unit test for the filter rule, and all 22 JS tests pass. There's no browser test of the overlay itself. I checked it by hand on the mock server: 5 boxes on frame 10, then only the head box with the class filter set to "head". Selecting `t1` brought its box back, and clearing the filter restored all 5.
