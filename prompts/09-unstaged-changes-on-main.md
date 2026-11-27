# 09. Unstaged changes on main

*Started 2026-11-21 17:01 · session `cbec1e3c-4d67-41ef-a3a6-63de3304e4a7`*

---

## 🧑 Prompt

What unstaged changes exist on main? Clean them up

---

### 🤖 Claude

All the tests pass. The changes are one finished piece of work, so I need you to decide whether to commit them or throw them away.

---

### 🤖 Claude

The six modified files on `main` aren't scraps. They're one finished change to how the motion margin around blurred boxes is worked out, made the same way in the Python code, the JS code and the docs:

- **Propagated keys count as measured:** `MEASURED` now includes `prop` alongside `det` and `manual`. This is in [plan.py](../videoredact/common/plan.py), [models.py](../videoredact/contracts/models.py) and [materialize.js](../videoredact/web/static/materialize.js).
- **The margin is capped for long gaps:** a new `_lag()` uses at most 8 frames (`LAG_FRAMES`) of the average speed between keys. Slow movement across a long gap now gets a small margin instead of half the full distance.
- **No jump in the margin at keys:** a new `_ramp()` makes the margin 0 at a measured key and grows it smoothly between keys.
- **Spec:** [CONTRACTS.md](../docs/CONTRACTS.md) §5.2 is updated to match.
- **Test data:** both copies of `materialize_vectors.json` are regenerated and identical.

All Python and JS tests pass with the changes in place, so the work looks complete rather than half-done. Discarding it can't be undone, so I haven't touched anything.

Should I commit it as "Motion margin: lag cap, ramp at keys, treat prop as measured", or discard it?

---

## 🧑 Prompt

Commit them

---

### 🤖 Claude

I committed all six files to `main` as `fc0f066`, "Motion margin: lag cap, ramp at keys, treat prop as measured", and there are no uncommitted changes left. The commit is only on your machine; I haven't pushed it.
