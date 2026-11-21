# Agent notes

## Workflow
- All work lands directly on `main`. No pull requests.
- If you work on a side branch or worktree, merge it into `main` (fast-forward when possible) when it's done. Don't open a PR.

## Tests
- No sleeps or polling in tests. Wait on an event instead: `common.notify.wait_for(pred, timeout)` (every atomic
  state write and `cancel_job` is a change notification), a blocking read of an SSE stream or a worker's notify pipe,
  or `join()` on the thread doing the work. If the product gives a test nothing to wait on, add a notification or
  hook to the product rather than a sleep.
- Keep the suite fast: profile with `pytest --durations=20` when adding slow tests; use the shortest clip / fewest
  frames that still exercises the behaviour, and reuse the session fixtures (`fixture_work`, `fixture_job`,
  `manual_job`, `clips`, `builder`) instead of building new media.
