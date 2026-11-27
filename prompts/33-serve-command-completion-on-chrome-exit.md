# 33. Serve command completion on Chrome exit

*Started 2026-11-27 10:11 · session `2085114a-c1e0-4031-9434-db2e70b088a3`*

---

## 🧑 Prompt

make the serve command complete when chrome is exited or the tab with the viewer is closed

---

### 🤖 Claude

Reading how the viewer's live event stream works so I can detect when it disconnects.

---

### 🤖 Claude

Now implementing. Ctx viewer tracking first:

---

### 🤖 Claude

Simpler to put the try/finally directly in one generator; let me restructure that.

---

### 🤖 Claude

Now `serve` itself:

---

### 🤖 Claude

Now a test with a fake browser (via `VIDEOREDACT_BROWSER`) covering both paths.

---

### 🤖 Claude

That's my own half-written helper; finishing it properly. I'll let `VIDEOREDACT_BROWSER` be a command line (shlex-split) so the test can run `python fake_browser.py`.

---

### 🤖 Claude

Passing. Now the full suite, and a real-Chrome check that launching the binary directly keeps a process to wait on.

---

### 🤖 Claude

Unit suite needs plain pytest (no xdist). Real Chrome launches as its own long-lived process. Keystrokes aren't allowed, so I'll test the quit path by terminating that Chrome process.

---

### 🤖 Claude

Real Chrome quit → serve exits, profile cleaned up, no leftover processes. Now the tab-close path with real Chrome, closing the tab via Chrome's debugging endpoint:

---

### 🤖 Claude

Full suite passes. Updating the README and contracts line, then committing and merging to main.

---

### 🤖 Claude

`serve` now shuts itself down when you quit the Chrome it opened, or when you close the last app tab. The change is merged to `main` (commit `9e2d5bc`).

**How it works**
- **Chrome quits:** `serve` now starts the Chrome program directly instead of through `open -na`. Chrome runs with its own per-session profile, so it's a separate process that `serve` can wait on. When that process exits, `serve` shuts down the same way it does on SIGTERM. The change is in [app.py](../videoredact/server/app.py).
- **Tab closed:** each open app tab keeps a live event stream to the server, so the server counts those streams ([routes_jobs.py](../videoredact/server/routes_jobs.py), [core.py](../videoredact/server/core.py)). Once a tab has connected, `serve` exits if no tab is left for 10 s. The 10 s covers a page reload. On macOS Chrome keeps running after its last window closes, so `serve` quits that Chrome instance on the way out.
- **Any other shutdown:** a ^C or SIGTERM also quits the launched Chrome before its profile folder is deleted. Before this change, Chrome kept running on a profile folder that had just been deleted.
- **`--no-browser`:** unchanged. It runs until ^C.

**Testing**
- Two new tests in [test_server_serve.py](../tests/server/test_server_serve.py) use a fake browser, [fake_browser.py](../tests/server/fake_browser.py), set through a new `VIDEOREDACT_BROWSER` variable: one quits the browser, the other closes the tab but keeps running. Each takes under a second, and the full suite passes.
- I also checked with real Chrome. Ending the Chrome process made `serve` exit at once. Closing the tab through Chrome's debugging port made it exit about 10 s later. Neither left a Chrome process or profile folder behind.

**Behaviour change:** closing the tab now stops processing. The worker stops too: a running stage is put back in the queue, and it resumes the next time you run `serve`. So for an overnight batch the tab has to stay open, and I added that to the README. If you'd rather `serve` keep running until the queue is empty when the tab closes, that's a small change.
