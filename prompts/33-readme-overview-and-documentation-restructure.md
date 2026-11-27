# 33. README overview and documentation restructure

*Started 2026-11-27 10:15 · session `28dbc57a-e702-49b9-b1d3-215a59f47206`*

---

## 🧑 Prompt

Update the readme to be a high-level overview, describing this project as a demo of how specific complex problems (like video redaction) can be solved very quickly and cheaply using coding agents. I have no expertise in video redaction but spending just an hour setting it up I got Claude to build a workable app, then another 2 hours of experimentation and refinement got to a pretty usable yet sophisticated redaction app. Then give a summary of the app's features and include screenshots. Move technical information (eg. around building etc.) to one or more separate md files, keep the README.md non-technical.

---

### 🤖 Claude

Reviewing the app now; next I'll run a copy of it on your existing jobs to capture screenshots (without touching your live `~/RedactWork`).

---

### 🤖 Claude

Capturing screenshots of the app in a headless browser now.

---

### 🤖 Claude

Still capturing screenshots — finding the Review screen's route.

---

### 🤖 Claude

Video loaded; seeking to a mid-clip frame for the Review screenshot.

---

### 🤖 Claude

Got the Review and Preview shots; now the review queue and Output tabs.

---

### 🤖 Claude

Triage sheet captured; next the Output/verify tab on the job that has a finished render.

---

### 🤖 Claude

Screenshots done; shrinking them and stopping the temporary server, then writing the docs.

---

### 🤖 Claude

Moving the licence table means updating its generator and sync test too; doing that now.

---

### 🤖 Claude

Re-ran verify on the scratch copy with current code (now PASS); retaking the Output screenshot.

---

### 🤖 Claude

Writing the new README now.

---

### 🤖 Claude

Committed; merging into `main` per AGENTS.md.

---

### 🤖 Claude

I rewrote the README as a non-technical overview and moved the technical material into `docs/`. It's committed and fast-forwarded into `main` (13d734e) but not pushed.

**[README.md](../README.md)** now has:
- **A short non-commercial notice** at the top, linking to the licence list.
- **The experiment:** you had no background in video redaction. About an hour of your time got a working app, and about two more hours of trying it on real footage and asking for changes made it a capable tool. Claude did the research, design, code, tests and docs; you set direction and judged the results. I didn't include any cost figures, since none are recorded anywhere I could check.
- **What the app does,** as five steps with a screenshot each: pick videos and see the predicted time, the overnight queue, review and correct (plus a pixelated preview), the triage sheet for doubtful cases, and render, verify and export.
- **Learn more:** links to the technical docs, the design documents, the research and the time log, plus credit lines for the Wikimedia Commons sample clips shown in the screenshots.

**Moved out of the README:**
- [docs/USAGE.md](../docs/USAGE.md): the pipeline, quick start, overnight and manual workflows, command line, and deploying to the offline Mac. I also mentioned the new "Export anyway" option in the export rules.
- [docs/LIMITATIONS.md](../docs/LIMITATIONS.md): the known limitations, unchanged apart from fixed cross-links.
- [docs/LICENSES.md](../docs/LICENSES.md): the generated licence table. The script that writes it, `scripts/gen_license_table.py`, and its test now point at this file. The test still requires the README to show the non-commercial notice and link to the licences. Its two tests pass; I didn't run the rest of the test suite.

**Screenshots** are in `docs/screenshots/`, six JPEGs at 85–410 KB each. I took them from a temporary copy of your two existing jobs in my scratch folder, so `~/RedactWork` and the running workers weren't touched. The crowd clip's stored verify report was older than the latest tolerance change and showed a FAIL. I re-ran verify on the copy with the current code, and it passes, so the Output screenshot shows PASS.

The screenshots show real, unblurred faces from the Wikimedia Commons sample clips. One clip is public domain and the other requires attribution, which the README gives.
