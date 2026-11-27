# Prompts

Every Claude Code conversation that built this project, in the order they were started. Each file keeps only the prompts and Claude's replies; tool calls, tool output and thinking are omitted.

Regenerate with `python3 scripts/export_prompts.py` (see the script for details).

## Timeline

When each conversation was busy (Claude working, not waiting for a prompt). Stretches when no conversation was busy are cut out; dashed lines mark breaks of 10 minutes or more.

![Timeline of conversations, coloured by category](timeline.svg)

## Conversations

Tokens and cost include subagents. Cost is an estimate at Anthropic API list prices for the models used (cache reads and writes priced as such), not what a subscription actually charged.

| # | Conversation | What | Category | Started | Prompts | Tokens | Est. cost |
|---|---|---|---|---|---|---|---|
| 1 | [Video redaction tool](01-video-redaction-tool.md) | Research, design and build the whole app from one long brief, using subagents | set up | 2026-11-21 10:18 | 7 | 262.3M | $89.44 |
| 2 | [First manual test](02-first-manual-test.md) | Log human time spent so far in the time log | set up | 2026-11-21 15:28 | 1 | 0.3M | $0.41 |
| 3 | [Server shutdown graceful handling](03-server-shutdown-graceful-handling.md) | Make ^C stop the server quickly and cleanly | bug fix | 2026-11-21 15:29 | 2 | 1.8M | $1.01 |
| 4 | [Review tool improvements and questions](04-review-tool-improvements-and-questions.md) | Review-screen usability fixes: delete objects, clearer names, timeline clicks | enhancement | 2026-11-21 16:34 | 4 | 9.7M | $3.49 |
| 5 | [Region buffer growth/shrinkage bug](05-region-buffer-growth-shrinkage-bug.md) | Explain and fix the blur margin growing and shrinking between keyframes | bug fix | 2026-11-21 16:42 | 5 | 4.8M | $2.25 |
| 6 | [Video player for batch view](06-video-player-for-batch-view.md) | Video player for previewing source files when setting up a batch | enhancement | 2026-11-21 16:48 | 7 | 9.0M | $3.32 |
| 7 | [Verify fail error meaning](07-verify-fail-error-meaning.md) | Explain a "verify fail" and fix the over-strict check | bug fix | 2026-11-21 16:49 | 5 | 4.7M | $1.99 |
| 8 | [Duplicate libavdevice classes error](08-duplicate-libavdevice-classes-error.md) | Fix duplicate libavdevice classes warning from OpenCV and PyAV | bug fix | 2026-11-21 16:58 | 3 | 2.4M | $1.04 |
| 9 | [Unstaged changes on main](09-unstaged-changes-on-main.md) | Sort out uncommitted changes left on main | infrastructure | 2026-11-21 17:01 | 2 | 0.8M | $0.42 |
| 10 | [Test performance optimization](10-test-performance-optimization.md) | Test speed-up request, stopped before any reply and rerun as the next session | infrastructure | 2026-11-21 17:56 | 1 | 0.2M | $0.21 |
| 11 | [Test performance optimization](11-test-performance-optimization.md) | Profile and speed up the test suite, replacing sleeps and polling with events | infrastructure | 2026-11-21 17:57 | 4 | 13.6M | $5.17 |
| 12 | [Manual keyframe clears tracking keyframes](12-manual-keyframe-clears-tracking-keyframes.md) | A manual keyframe clears the tracker's keyframes after it | enhancement | 2026-11-21 18:12 | 1 | 1.4M | $0.72 |
| 13 | [Detect performance optimization for M1](13-detect-performance-optimization-for-m1.md) | Speed up detection on the M1 (GPU / Neural Engine use) | performance | 2026-11-21 18:15 | 4 | 98.6M | $41.79 |
| 14 | [Video zoom in queue review](14-video-zoom-in-queue-review.md) | Zoom and pan the video in the review screen | enhancement | 2026-11-21 20:39 | 1 | 5.0M | $2.04 |
| 15 | [Region label selection sync](15-region-label-selection-sync.md) | Clicking a region label on the video selects that object | enhancement | 2026-11-21 20:40 | 1 | 2.9M | $1.13 |
| 16 | [Review pane score filtering](16-review-pane-score-filtering.md) | Filter objects by detection score | enhancement | 2026-11-21 20:41 | 1 | 3.6M | $1.37 |
| 17 | [Detection sensitivity tuning](17-detection-sensitivity-tuning.md) | Tune default detection sensitivity to cut false positives | enhancement | 2026-11-21 20:42 | 1 | 4.2M | $1.82 |
| 18 | [Review pane performance optimization](18-review-pane-performance-optimization.md) | Make the review screen fast with hundreds of objects (thumbnails) | performance | 2026-11-21 20:46 | 2 | 18.8M | $7.35 |
| 19 | [Batch deletion with cleanup](19-batch-deletion-with-cleanup.md) | Delete a batch and its working files, with confirmation | enhancement | 2026-11-27 09:00 | 1 | 5.6M | $2.19 |
| 20 | [Region annotation flicker](20-region-annotation-flicker.md) | Stop region boxes flickering between styles during playback | bug fix | 2026-11-27 09:28 | 1 | 1.4M | $0.70 |
| 21 | [Cross-view object selection sync](21-cross-view-object-selection-sync.md) | Keep the selection in sync between the timeline and object list | enhancement | 2026-11-27 09:29 | 1 | 2.5M | $1.14 |
| 22 | [Overlapping object detection deduplication](22-overlapping-object-detection-deduplication.md) | Merge overlapping duplicate detections of the same face | enhancement | 2026-11-27 09:32 | 2 | 13.4M | $4.97 |
| 23 | [Unnecessary keyframes in detector](23-unnecessary-keyframes-in-detector.md) | Fewer, easier-to-edit keyframes from the tracker | enhancement | 2026-11-27 09:35 | 1 | 12.0M | $4.75 |
| 24 | [Pixelation noise in preview](24-pixelation-noise-in-preview.md) | Smooth out jumpy, noisy pixelation over time | bug fix | 2026-11-27 09:39 | 1 | 3.7M | $1.66 |
| 25 | [test_serve_end_to_end flakiness](25-test-serve-end-to-end-flakiness.md) | Fix a flaky end-to-end server test | infrastructure | 2026-11-27 09:43 | 1 | 3.3M | $1.26 |
| 26 | [Pixelation size scaling](26-pixelation-size-scaling.md) | Scale pixelation block size with video resolution | bug fix | 2026-11-27 09:48 | 1 | 2.3M | $1.07 |
| 27 | [Object/timeline panel sync with filtering](27-object-timeline-panel-sync-with-filtering.md) | Keep object list and timeline showing the same filtered objects | bug fix | 2026-11-27 09:51 | 1 | 3.0M | $1.16 |
| 28 | [Object deselection UX](28-object-deselection-ux.md) | Click a selected object again to deselect it | enhancement | 2026-11-27 10:01 | 1 | 1.3M | $0.70 |
| 29 | [Head detection default disabled](29-head-detection-default-disabled.md) | Turn head detection off by default | enhancement | 2026-11-27 10:02 | 1 | 2.2M | $0.98 |
| 30 | [Verification error and demo overrides](30-verification-error-and-demo-overrides.md) | Loosen verification for the demo and add "Export anyway" | bug fix | 2026-11-27 10:05 | 1 | 4.5M | $1.82 |
| 31 | [Region overlays filtering with objects](31-region-overlays-filtering-with-objects.md) | Hide video overlays for objects that are filtered out | bug fix | 2026-11-27 10:06 | 1 | 2.4M | $0.94 |
| 32 | [Serve command completion on Chrome exit](32-serve-command-completion-on-chrome-exit.md) | Exit the serve command when Chrome or the app tab closes | enhancement | 2026-11-27 10:11 | 1 | 2.4M | $1.26 |
| 33 | [README overview and documentation restructure](33-readme-overview-and-documentation-restructure.md) | Rewrite the README as a non-technical overview with screenshots | infrastructure | 2026-11-27 10:15 | 1 | 8.8M | $3.08 |
| 34 | [Timeline red line offset](34-timeline-red-line-offset.md) | Fix the timeline playhead being drawn ahead of the video | bug fix | 2026-11-27 10:33 | 1 | 2.0M | $0.86 |
| | **Total** | | | | | **515M** | **$193.52** |
