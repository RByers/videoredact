# 29. Object deselection UX

*Started 2026-11-27 10:01 · session `7fbe2d1e-cbaf-4b9c-ba59-a0cb359eac2e`*

---

## 🧑 Prompt

When a single object is selected, it's hard to tell how to deselect it. Perhaps clicking it again should deselect it?

---

### 🤖 Claude

Found the selection code: there's a shared `select()` in edits.js, Escape already deselects, but no click does. Adding a "click the sole selected object again → deselect" path now.

---

### 🤖 Claude

Now the edits. A `clickSelect` helper in edits.js, used by the plain-click selection points (objects-list row, timeline name, video label, and the box itself when nothing is dragged).

---

### 🤖 Claude

The helper edit failed (ambiguous match) but the call-site edits applied; adding the helper now.

---

### 🤖 Claude

Dragging empty video pans, so I'll leave that alone. Adding a unit test for `clickSelect`.

---

### 🤖 Claude

Tests pass. Committing and fast-forwarding into `main` per AGENTS.md.

---

### 🤖 Claude

Yes: clicking an object again now deselects it, when it's the only object selected. This is committed and fast-forwarded into `main` as `cad583e`. The unit and web tests pass, but I haven't clicked through it in the running app.

- **Where it works:** in the objects list, on the object's name in the timeline, and on the object's label on the video.
- **Clicking the box itself on the video:** this still turns redaction on or off, as before. Making it deselect too would have taken away that one-click toggle.
- **With several objects selected:** a plain click narrows the selection to the one you clicked, and clicking it again then deselects it. Shift/Ctrl/⌘ clicks work as before, and Esc still clears the selection.
- **Hints:** the Edit tab's "nothing selected" text now mentions "click it again or press Esc to deselect", and the timeline name's tooltip says the same. Esc was already the only way to deselect, but nothing pointed to it, which is probably why it felt hard to find.
- **Double-click on a timeline name:** this still turns redaction on or off. I made the second click of a double-click not count, so it doesn't select and then immediately deselect.

The shared logic is a small `clickSelect` helper in [edits.js](../videoredact/web/static/edits.js), with a unit test in [edits.test.mjs](../tests/web/edits.test.mjs).

I didn't make a click on empty video deselect, because dragging empty video already pans the view.
