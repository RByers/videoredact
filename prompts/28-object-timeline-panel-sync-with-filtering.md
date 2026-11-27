# 28. Object/timeline panel sync with filtering

*Started 2026-11-27 09:51 · session `2563a3ca-32ba-468d-8db0-dc468a8fe55b`*

---

## 🧑 Prompt

filtering seems to cause object panel and timeline panel to sometimes be out of sync - eg. when filtering is cleared, the object panel updates but the timeline panel still shows the filtered item only. Ensure the objects and timeline panel always show the same set of objects

---

### 🤖 Claude

Found it: the text, class and on/off filters only re-render the objects list, while the timeline only recomputes on "view"/"sel"/"plan" events. Fixing so every filter change emits one shared event.

---

### 🤖 Claude

Unit test passes. Now checking it in the real UI via the mock server.

---

### 🤖 Claude

Mock app is up; opening the fixture job's review screen to check the filter in the UI.

---

### 🤖 Claude

My edit broke a module's syntax — checking.

---

### 🤖 Claude

Filtering and clearing now update both panes. The timeline's 160px for 6 objects looks off, so I'm checking the row count directly.

---

### 🤖 Claude

Both panes match (the 2 extra timeline rows are in the list's collapsed "Low-risk" group). Running the web test suite, then committing.

---

### 🤖 Claude

Main has moved on, so I'm rebasing onto it before merging.

---

### 🤖 Claude

I fixed it: the objects panel and timeline now always show the same set of objects when you filter.

**The cause:** the search box, class dropdown and on/off dropdown redrew only the objects list. The timeline kept its old set until something else made it redraw, such as selecting an object. That's why clearing the filter left the timeline stuck on the filtered item. The score-range filter was the only one that already updated both panes.

**The fix:** every filter change now goes through one function in [state.js](../videoredact/web/static/state.js), `setFilter`. It updates the filter and tells both panes to redraw. All four filter controls in [panels.js](../videoredact/web/static/panels.js) use it.

**Checked:**
- In the mock server's demo video, searching for one object showed 1 object in both panes. Clearing the search brought both back to the full set, and the class filter matched both ways too.
- The timeline shows 2 more rows than the list's visible rows. Those 2 objects are in the list's collapsed "Low-Risk / Already Redacted" group, so it's still the same objects.
- I added a node test in [state.test.mjs](../tests/web/state.test.mjs) that changes the filter several ways and confirms both panes are told to redraw with the right objects each time. The web tests pass.

It's committed and fast-forwarded onto `main` as `c678fee`, after a rebase because `main` had moved on.

I also left an uncommitted `.claude/launch.json` in this worktree, which I used to start the mock server. It isn't part of the commit, so you can delete it.
