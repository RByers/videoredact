# 29. Head detection default disabled

*Started 2026-11-27 10:02 · session `7780c60a-2950-429a-a6e4-ec32f64db144`*

---

## 🧑 Prompt

Disable head detection by default, leaving just face on by default (but still allow head to be selected)

---

### 🤖 Claude

Found it: head detection is the per-preset "head fallback" (`default_on` in [presets.py](../videoredact/common/presets.py)). Checking the UI and tests that depend on it before flipping it off.

---

### 🤖 Claude

UI already has a head checkbox that overrides the preset default, so flipping the preset defaults is enough. Making the change and checking tests that assume heads run by default.

---

### 🤖 Claude

This integration test wants to exercise the head path, so I'll opt it in explicitly rather than drop coverage.

---

### 🤖 Claude

The detect-loop tests need two detectors to test concurrency, so they'll opt into heads too; the defaults tests get updated to the new expectation.

---

### 🤖 Claude

Those three fail without my change too (pre-existing). Restoring my work and fixing the ETA test.

---

### 🤖 Claude

Without heads, balanced drops to ~2.2 machine-min per video-min. Updating the ETA bounds and the preset descriptions' timing claims to match.

---

### 🤖 Claude

Only the 3 pre-existing failures remain. Updating the README's timing/head notes, then committing.

---

### 🤖 Claude

Committed. Per AGENTS.md, merging into `main` now.

---

### 🤖 Claude

Head detection is now off by default in all three presets, so only faces are detected unless you turn heads on. The head checkbox under Faces in the settings screen still works, because that setting overrides the preset default. It's committed as `b5ed635` and fast-forwarded onto `main`, but not pushed.

**What changed**
- [presets.py](../videoredact/common/presets.py): the head default is now off for balanced and thorough (fast already had it off). I also updated the preset descriptions, because their speed figures included head detection.
- Without heads, detection takes about 2 machine-minutes per video-minute at balanced (was about 4) and about 3 at thorough (was about 7). Fast stays at about 1. I updated these numbers in [README.md](../README.md), and the head notes in [CONTRACTS.md](../docs/CONTRACTS.md) and [REQUIREMENTS.md](../docs/REQUIREMENTS.md).
- **Tests:**
  - The tests that check face and head detection running together now turn heads on explicitly, so they still cover that path.
  - The default-settings test now expects faces only in every preset.
  - The time-estimate test uses the faces-only figures, plus a separate check that turning heads on costs more.

**Test results:** 3 tests fail, and they fail the same way with my change removed:
- `test_manual_flow_end_to_end`
- `test_clean_render_passes[vfr]`
- `test_fixture_render_is_painted`

Everything else passes.
