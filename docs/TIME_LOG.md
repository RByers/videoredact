# Time log

Human time = time the operator spent writing prompts / reviewing. Only row 1 was stated by the operator; other human times are estimates by the agent from prompt length. Claude time = wall-clock agent working time (orchestrator + sub-agents, which ran partly in parallel).

| # | Date | Human time | Claude wall time | Notes |
|---|------|-----------|------------------|-------|
| 1 | 2026-11-21 | 25 min (stated) | 10:18 - 11:48 | Initial brief; research (market, tech, samples), toolchain install, 4 prototypes, design docs, independent design review |
| 2 | 2026-11-21 | ~1 min (est.) | (within row 1) | "Is something hung?" status check |
| 3 | 2026-11-21 | ~10 min (est.) | ~12:15 - 14:59 | Design decisions + "start the build": contracts/skeleton, 4 parallel workstreams, integration, independent audit, fixes, acceptance run |
| 4 | 2026-11-21 | ~2 min (est.) | (within row 3) | Added: skip-detection / skip-motion switches, manual motion paths |
| 5 | 2026-11-21 | ~1 min (est.) | (within row 3) | "Is something stalled? aim for 4pm" |
| 6 | 2026-11-21 | 50 min cumulative (stated) | n/a | Checkpoint at first manual test: operator states 50 min total reviewing and prompting so far. This supersedes the per-row estimates above (which sum to ~39 min) |

Totals: human 50 min (stated, as of first manual test); Claude wall time ~4 h 10 min of active phases (row 3 start time is approximate).
Sub-agent compute (sum of individual agent durations, not wall time): ~8.5 h across 20 agent runs.
