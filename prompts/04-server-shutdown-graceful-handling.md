# 04. Server shutdown graceful handling

*Started 2026-11-21 15:29 · session `968132d3-78a1-4108-963c-f859b269ee7a`*

---

## 🧑 Prompt

Why is shutting down the server with ^C so slow / hung? Make it handle ^C gracefully but quickly.

---

### 🤖 Claude

Let me reproduce with an open SSE connection (what the browser holds).

---

### 🤖 Claude

That's your own running server, so I'll leave it alone. Retrying the repro with the token cookie:

---

### 🤖 Claude

One problem: uvicorn re-raises the caught signal after shutdown, which would hit `hurry` and kill the worker instead of letting it stop cleanly. I'll stop that re-raise and handle ^C during startup.

---

### 🤖 Claude

Exits in 0.2 s now, and the worker is stopped (the only one left is your server's). Now the existing tests, including the SIGTERM serve test:

---

## 🧑 Prompt

Stop the worker from my server too - I killed the python host

*(sent while Claude was working)*

---

### 🤖 Claude

The orphaned worker (25334) is stopped and no videoredact processes are left. The test summary got cut off, so I'm rerunning the tests:

---

### 🤖 Claude

^C now stops the server in about 0.2 seconds. Before the fix, the server never exited while a browser tab was open. Your orphaned worker (pid 25334) is also stopped, and no videoredact processes are left running.

**Why it hung:** on ^C, uvicorn waits with no time limit for every open connection to close. The browser keeps a live-update stream (`/api/events`) open permanently, so that wait never ended. The "Waiting for connections to close" message is only shown at a log level the server hides, so the terminal looked frozen. Only after that did the server stop the worker, and it would wait up to another 15 seconds for it. I reproduced the hang with one stream open: still running after 20 seconds.

**Why your worker was orphaned:** the worker runs in its own process group, so it never receives the terminal's ^C. Only the server's cleanup step stops it, and killing the server outright skips that step.

**Changes:**
- **[routes_jobs.py](../videoredact/server/routes_jobs.py):** a new shutdown flag in [core.py](../videoredact/server/core.py) gets set on the first ^C or SIGTERM. The live-update stream checks it every 0.1 s and closes.
- **[app.py](../videoredact/server/app.py):**
  - The same first signal tells the worker to stop right away, so it shuts down at the same time as the web server instead of afterwards.
  - Any connection still open after 2 seconds is cut off, which covers things like a long video request.
  - Pressing ^C again while the worker is still stopping kills it instead of leaving it behind.
  - The server no longer prints a KeyboardInterrupt traceback on exit.
  - It waits at most 10 seconds for the worker, then kills it. A running stage still goes back on the queue rather than being lost.

The server and end-to-end tests pass, including the SIGTERM shutdown test. I didn't test ^C while a worker stage is mid-run; that case relies on the stage noticing the stop request within about a second. Nothing is committed yet.
