# 13. Detect performance optimization for M1

*Started 2026-11-21 18:15 · session `8b815018-5d50-4893-8bff-c4c38ca19ba6`*

---

## 🧑 Prompt

Look for any opportunities to optimize the detect performance, especially for Apple M1 hardware. Is the GPU being used?

---

### 🤖 Claude

Reading the detect code done — it already targets the CoreML EP. Now checking what actually runs on GPU/ANE on this M1.

---

### 🤖 Claude

Writing a bench that compares the current setup against a static-shape SCRFD and a batch-pinned / NMS-cut RTMO.

---

### 🤖 Claude

Big win: making SCRFD's input shape static drops a 640 tile from **59 → 22 ms**, and the older NeuralNetwork CoreML format gets **9 ms** (vs 177 ms CPU). Checking accuracy of that and RTMO next.

---

### 🤖 Claude

RTMO split works: **one CoreML partition, 52 ms per pass**, matching CPU output (max diff 0.0002 px), and frames with no people no longer crash. Measuring today's RTMO path for comparison.

---

### 🤖 Claude

Partly. Detect does use the CoreML execution provider, so the GPU is involved. But the "CoreML" label in `detect/meta.json` hides how much of each model runs on the CPU, and that's where most of the time goes. I haven't changed any code yet; everything below comes from benchmarks on this M1.

## What's happening now

| Model | Nodes running on CoreML | Pieces the graph is split into | Measured now |
|---|---|---|---|
| SCRFD (faces) | 142 of 153 | 4, with hand-offs between CoreML and CPU | 76 ms per 640px tile; 526 ms for a 1080p tile pass |
| RTMO (heads) | **315 of 718** | **12** | 223 ms per pass; **708 ms on frames with no people** |

- **SCRFD:** the model's input height and width are dynamic, so CoreML refuses the upsampling and reshape steps. The graph gets split, and every frame pays for CPU↔GPU copies.
- **RTMO:** its built-in NMS and keypoint stages are dynamic, so most of the graph runs on the CPU. On frames with no people, CoreML errors out and the frame is run again on the CPU. That's the existing `CPU+CoreML` fallback in [rtmo.py](../videoredact/detect/rtmo.py).

These numbers match your past runs: balanced on 1080p shows about 690 ms/frame in SCRFD and 470 ms in RTMO.

## Fixes I tested

1. **Fix SCRFD's input to 1×3×640×640.** It's a small edit to the model file, done the same way as the existing [onnx_edit.py](../videoredact/detect/onnx_edit.py). The whole model then runs on CoreML in one piece: **59 → 22 ms per tile**, against 177 ms on the CPU alone. The output is identical to the CPU run (score difference 0).
2. **Optional: run SCRFD on the Neural Engine** using CoreML's older `NeuralNetwork` format: **about 10 ms per tile**. It computes in half precision, so scores move by up to about 0.003 and the same faces come out. I'd check recall on the WIDER subset before making it the default.
3. **Split RTMO into two models.** The convolution part, with a fixed batch size, runs on CoreML in one piece (46.8 ms). The dynamic tail runs on the CPU (about 6 ms). **That's about 52 ms total, versus 223 ms now**, with boxes matching within 0.0002 px. Frames with no people stop failing, so the CPU retry path goes away.
4. **After fix 1, the extra session "lanes" add nothing** (20 → 19 ms per tile), so `lanes: 2` can drop to 1.

## Rough end-to-end projection (not measured)

With fixes 1 and 3, balanced on 1080p goes from about 1.2 s/frame to roughly **0.3 s/frame (about 3.5–4x faster)**. Adding the Neural Engine option for SCRFD would be faster still. The time estimates in `presets.py` would need re-measuring afterwards.

## Smaller items for after that

- **Model compile cache:** the edited models load from memory, and CoreML's compile cache is skipped for those. Splitting RTMO took about 10 s to compile, so the edited models should be written into the cache folder instead.
- **Run SCRFD and RTMO side by side:** today they run one after the other each frame. SCRFD on the Neural Engine and RTMO on the GPU could run at the same time.
- **Faster image prep:** the per-tile numpy conversion in `to_blob` will become a noticeable share once a tile takes about 10–20 ms.
- **Hardware video decode:** decoding uses the CPU (PyAV). VideoToolbox decode would matter once inference is around 100 ms/frame.
- **Better provider reporting:** record how many nodes actually ran on CoreML in `meta.json`, so a partial fallback like this one shows up.

The benchmark scripts are in `/private/tmp/claude-502/-Users-rbagent-code-videoredact--claude-worktrees-duplicate-libavdevice-classes-d80ae6/8b815018-5d50-4893-8bff-c4c38ca19ba6/scratchpad/`.

Should I implement the static-shape SCRFD and the split RTMO in the detect code (yes, implement it / just SCRFD first)?

---

## 🧑 Prompt

Yes, implement it

---

### 🤖 Claude

Now SCRFD.

---

### 🤖 Claude

Now RTMO: replace the fallback logic with the backbone/tail split.

---

### 🤖 Claude

Tests pass (36). Now the end-to-end check: re-running detect on the same jobs that have earlier timings, and comparing both speed and detections.

---

### 🤖 Claude

While that runs (old code then new, two clips), I'll prepare a script to compare the detections between the two runs.

---

### 🤖 Claude

Benchmark is still running; I'll wait for it to finish.

---

### 🤖 Claude

ETA defaults in `common/eta.py` come from the mixkit_4437 runs (172 / 1174 / 2104 ms/frame), so once the comparison is in I'll re-measure all three presets on that clip and update them.

---

### 🤖 Claude

Still on the old-code run (about 7 minutes of detect at the old speed). Waiting for the notification.

---

### 🤖 Claude

The old-code run is still going, and the new-code run starts after it. Once both finish I'll compare speed and detections, then update the timings and docs.

---

### 🤖 Claude

SCRFD is 2.5x faster end to end (671 → 269 ms/frame, 392 → 160). But the RTMO split fell back to CPU with an error, so RTMO got slower. Debugging that.

---

### 🤖 Claude

Silly bug: `self._infer(x)` passes the feeds dict where it expects the array. Fixing that, then re-running the new-code benchmark.

---

### 🤖 Claude

Two lanes still help by about 15% (pre/post-processing overlaps with inference), so `lanes: 2` stays. While the thorough run finishes, I'll update the docs and timing constants.

---

### 🤖 Claude

Waiting on the thorough two-lane run for the last timing number.

---

### 🤖 Claude

The thorough two-lane run is the last piece; I'll pick up when it finishes.

---

### 🤖 Claude

Final numbers at 1080p with two lanes: fast 96, balanced 428, thorough 776 ms/frame, against 172 / 1174 / 2104 before (1.8x / 2.7x / 2.7x). Updating presets, ETA defaults, docs and tests.

---

### 🤖 Claude

A tiny-clip test assumed thorough costs ≥1.3x balanced in total. Per-file fixed costs now dominate there, so I'm making it check the detect stage, which is what it's testing.

---

### 🤖 Claude

Full suite passes (exit 0; the skips are environment-gated tests). Committing and merging to `main` per AGENTS.md.

---

### 🤖 Claude

`main` moved on (a test-speed commit landed), so I'm rebasing onto it and re-running the tests before fast-forwarding.

---

### 🤖 Claude

Detect is now about 2.7x faster on the M1, and the change is on `main` (fb11c09). The full test suite passes, including a new test that checks the edited models give the same output as the originals.

| Preset (1080p clip) | Before | After | Video per night (10 min of 1080p) |
|---|---|---|---|
| fast | 172 ms/frame | 96 ms/frame | ~0.6 h |
| balanced | 1174 ms/frame | 428 ms/frame | ~2.2 h (was ~6 h) |
| thorough | 2104 ms/frame | 776 ms/frame | ~4 h, so it now fits one night |

I also ran balanced on the 720p crowd clip: 843 → 272 ms/frame. On both clips every box from the old code was matched by the new code, with the same scores.

**What changed:**
- **SCRFD** ([scrfd.py](../videoredact/detect/scrfd.py)): the model's input is fixed to 1×3×640×640 when it loads, so the whole graph runs on CoreML in one piece.
- **RTMO** ([rtmo.py](../videoredact/detect/rtmo.py)): the model is split after its last convolution. The fixed-shape first part runs on CoreML and the variable-size NMS/keypoint tail runs on the CPU. Frames with no people no longer crash CoreML and get re-run on the CPU, so that fallback is gone. Its provider in `detect/meta.json` now reads `CoreML+CPU`.
- **Model edits** ([onnx_edit.py](../videoredact/detect/onnx_edit.py)): two new helpers, `fix_input_dims()` and `split()`, written without the `onnx` package like the existing ones.
- **Compile cache** ([backends.py](../videoredact/detect/backends.py)): edited models are written under the work folder's cache so CoreML's compile cache applies. Without it, the RTMO first part takes about 10 s to compile on every run.
- **Two SCRFD lanes stay:** they still give about 15% because tile preparation overlaps with inference.
- **Timings:** the ETA defaults in [eta.py](../videoredact/common/eta.py), the preset descriptions, the README and ARCHITECTURE §7/§15 now use the new numbers.
- **Tests:** two timing tests were loosened because their thresholds assumed the old speeds.

**Still worth doing later:**
- **Neural Engine for SCRFD:** about 10 ms per tile instead of about 21. It computes in half precision, so scores shift slightly, and it needs a recall check on the WIDER subset first. I left it out.
- **Verify's YuNet re-detection:** it runs on the CPU and is now a large part of the overnight-to-morning time. It may get the same kind of gain.
- **Running SCRFD and RTMO at the same time each frame, and hardware video decode:** these only start to matter at the new speeds.

---

## 🧑 Prompt

Spawn subagents to explore (and potentially land) each of these three options

---

### 🤖 Claude

Three background agents, one per option, each in its own git worktree. They commit to their own branch and I merge each into `main` after checking its result. Because timing numbers would be skewed if they benchmark the GPU at the same time, I'll first give them a shared lock that runs benchmarks one at a time.

---

### 🤖 Claude

I've started three background agents, each on its own branch:

1. **SCRFD on the Neural Engine**: measures speed against today's GPU path, checks recall on the WIDER subset if the dataset is on disk, and implements it only if there's no meaningful recall loss.
2. **Verify re-detection**: profiles where verify's time actually goes, then tries CoreML or other speedups for YuNet. Results must stay identical, the fault-injection suite must still catch every fault, and verify must stay independent of the detect code.
3. **Running SCRFD and RTMO at the same time + hardware decode**: profiles the per-frame loop, runs the detectors concurrently and tries VideoToolbox decode. The bar is detection output identical to today's.

They share one GPU, so every timing run goes through a shared lock and they measure one at a time. None of them merges or pushes. When each one reports, I'll check its diff, numbers and evidence, then land the accepted ones on `main` one by one, re-running the tests after each merge.

---

### 🤖 Claude

The Neural Engine agent hasn't reported yet: it's still waiting on its own background runs and will report when they finish. All three agents are still working.

---

### 🤖 Claude

The pipelining agent is also waiting on its own background runs, so none of the three has reported yet. I'll review each branch once its report arrives.

---

### 🤖 Claude

The verify agent reported: verify runs about 1.9x faster at 1080p, and results are unchanged on 7 renders, including the fault suite. Reviewing its branch before landing it.

---

### 🤖 Claude

The verify branch is being rebased onto `main` and tested, including the slow fault-injection tests. The other two agents are still running.

---

### 🤖 Claude

The rebase worked, but the test summary line didn't show up. Re-running the suite and capturing its exit status directly.

---

### 🤖 Claude

The verify test run is going again. The Neural Engine and pipelining agents are still working.

---

### 🤖 Claude

The slow suite passes (exit 0). Fast-forwarding `main`.

---

### 🤖 Claude

The verify speedup is on `main` (61fe525). It moved `onnx_edit.py` to `videoredact/common/`, so I'm telling the two remaining agents to rebase onto the new `main` before they report.

---

### 🤖 Claude

The verify speedup is now on `main` (61fe525): verify runs about 1.9x faster at 1080p (70 s → 37 s on the reference clip), with identical results on 7 renders. The rebased branch passes the full suite, including the slow fault-injection tests.

- **What it changed:** YuNet re-detection now runs on the GPU through CoreML instead of OpenCV on the CPU. It also runs alongside the pixel checks, and the timestamp read and file checks run in the background.
- **Safety:** the first time each CoreML model is used, its output is checked against a CPU run. If anything fails or doesn't match, verify falls back to the old OpenCV path. `VIDEOREDACT_FORCE_CPU=1` also forces that path.
- **ETA:** the verify default was an early guess (0.13 s per Mpx-frame); it's now the measured 0.02.

The Neural Engine and pipelining agents are still running. I've told both to rebase onto the new `main`, since `onnx_edit.py` moved to `videoredact/common/`, and to re-run their checks. I'll review and land each when it reports.

---

### 🤖 Claude

Still waiting on the Neural Engine and pipelining agents; neither has reported yet.

---

### 🤖 Claude

Both remaining agents (Neural Engine and pipelining) are still running and haven't reported yet.

---

### 🤖 Claude

The pipelining agent reported: running SCRFD and RTMO concurrently makes balanced about 12% faster with byte-identical output. Hardware decode was measured and not adopted, because detection never waits on decode. Reviewing the diff.

---

### 🤖 Claude

The full test suite is running on the pipelining branch, and I'll fast-forward `main` if it passes. The Neural Engine agent is still running.

---

### 🤖 Claude

Concurrent detectors are now on `main` (e444825). The Neural Engine agent will need to rebase over this too, so I'm letting it know.

---

### 🤖 Claude

Running SCRFD and RTMO at the same time is now on `main` (e444825). The full suite, including the slow tests, passes. The detection files are byte-identical to the previous code on every clip and preset the agent tested.

| 1080p detect, ms/frame | Before | After |
|---|---|---|
| fast | ~81 | ~81 (unchanged: it uses only one detector) |
| balanced | ~379 | ~332 (−12 %) |
| thorough | ~759 | ~700 (−7.5 %) |
| 720p balanced | ~233 | ~198 (−15 %) |

- **How it works:** each detector gets its own worker thread and can run up to 4 frames ahead. Results are still written and checkpointed in frame order, so resume works as before. A cancel can now take up to about 4 frames longer to land.
- **Timing figures:** the per-detector times in `detect/meta.json` now include the time the two slow each other down, so they look higher even though the total dropped.
- **Hardware decode: measured, not adopted.** VideoToolbox decode works and gives identical frames. But decode already runs on its own thread, and the detector loop waits under 1 ms per frame for it, so faster decode can't shorten the run. That holds even at 4K.
- **Not tested:** the agent didn't run a full 4K detect job. Its timings were also noisy while other agents ran tests outside the lock: single runs swung by up to 60%. The before/after ratios held across rounds.

So far, two of the three agents' work is on `main`: the verify speedup (61fe525) and this one. The Neural Engine agent is still working. I've asked it to rebase onto e444825 and re-measure against it, since the faster loop changes whether the Neural Engine is worth it.

---

### 🤖 Claude

The Neural Engine agent is still working and hasn't reported yet. The other two changes are on `main`.

---

### 🤖 Claude

That's a repeat of the pipelining agent's report: its work (e444825) is already reviewed and on `main`, so there's nothing new to do. Only the Neural Engine agent is still running.

---

### 🤖 Claude

The pipelining agent has finished, and its change is on `main` (e444825). Only the Neural Engine agent is still running.

---

### 🤖 Claude

The Neural Engine agent reports SCRFD on the ANE is 2.4–3.1x faster end to end, with no WIDER recall loss. The key was a `ceil_mode` fix that lets the whole model run on the ANE. Unlike the other two, this one does change detections slightly near the score threshold, so I'll review it more closely and reproduce the headline numbers myself before landing.

---

### 🤖 Claude

The independent check of the Neural Engine change is running: balanced 1080p on `main` vs the branch, under the lock, then the full slow suite. I'll land it if both hold up.

---

### 🤖 Claude

All three options are now on `main`. I reviewed each agent's diff, re-ran the full test suite including the slow tests on each, and re-measured the Neural Engine speedup myself before landing it.

**Detect at 1080p, ms/frame**

| Preset | Start of session | After CoreML fixes | + concurrent detectors | + SCRFD on Neural Engine |
|---|---|---|---|---|
| fast | 172 | ~81 | ~81 | **~26** |
| balanced | 1174 | ~379 | ~332 | **~135–153** |
| thorough | 2104 | ~759 | ~700 | **~220** |

The first column is from older runs and the other figures came from separate runs, so the steps are only roughly comparable. Balanced is now about 4 machine-minutes per video-minute; at the start of the session it was 35. Thorough on 4K should now fit in one night, though that's only estimated: no full 4K run was done.

1. **Verify (61fe525):** about 1.9x faster. YuNet re-detection runs on the GPU and overlaps the pixel checks. Results were identical on 7 renders, and the fault-injection suite still catches every fault. If CoreML fails or disagrees with the CPU, it falls back to the old OpenCV path.
2. **SCRFD and RTMO at the same time (e444825):** 7–15% faster, with byte-identical detection files. Hardware decode was measured and dropped: detection never waits on decode, so it can't help, even at 4K.
3. **SCRFD on the Neural Engine (8436bb8):** the biggest gain. Three pooling layers (ResNet-D shortcuts) were forcing parts of the model back onto the CPU. On the fixed 640 input a one-attribute change to those layers gives exactly the same output and lets the whole model run on the Neural Engine. The GPU is then free for RTMO.
   - **This one does change detections slightly.** In my run, 8 of 928 boxes at score ≥ 0.5 had no match on the other side, in each direction, with a median score change of 0.0004. These are mostly faces sitting right at a score threshold.
   - **Recall:** on a 500-image sample from the WIDER face dataset, recall is the same within noise (89.08% on both at score 0.3).
   - **Escape hatch:** `VIDEOREDACT_SCRFD_ACCEL=gpu` switches back to the GPU path.

The ETA defaults, preset descriptions, README and ARCHITECTURE have been updated after each change.

**Open items:**
- **RTMO is now the slowest part of each frame:** about 56 ms per pass on the GPU, while SCRFD waits. Moving it to the Neural Engine is the obvious next experiment.
- **Recall figure in the docs:** ARCHITECTURE quotes 95.0% WIDER recall, which came from the prototype. The product's SCRFD code measures about 91% at the same setting, on the old GPU path too, so the doc figure doesn't match the product. It's worth checking on its own.
- **Not measured:** downstream tracking and plan differences from the Neural Engine change, a full 4K detect run, and the fast preset with head detection forced on.
- **Leftovers:** the three agent worktrees under `.claude/worktrees/agent-*` are merged and can be cleaned up.

Should I try moving RTMO onto the Neural Engine next, or stop here?

---

## 🧑 Prompt

Yes, try RTMO

---

### 🤖 Claude

Worktree synced to `main`. Now benchmarking the RTMO backbone in NeuralNetwork format (the Neural Engine path), with partition counts and which ops CoreML rejects.

---

### 🤖 Claude

The scratchpad was cleared since last session, including the benchlock helper. Recreating it.

---

### 🤖 Claude

Moving RTMO onto the Neural Engine doesn't help, so I've left the code as it is: `main` stays at 8436bb8. All runs were on the 1080p clip, under the benchmark lock.

| RTMO setup | balanced ms/frame | thorough ms/frame | SCRFD per frame (balanced) |
|---|---|---|---|
| Current: RTMO backbone on GPU | 141–156 | 222–266 | ~71 ms |
| Whole backbone on Neural Engine | 146–178 | 259–273 | 83–92 ms |
| Full frames on GPU, tiles on Neural Engine in parallel | 146–158 | 235–264 | 86–88 ms |

**Why it doesn't help:** SCRFD now runs on the Neural Engine and keeps it busy. When RTMO joins it there, SCRFD slows down by about as much as RTMO speeds up. In isolation the Neural Engine is only a bit faster for RTMO anyway (39 ms per pass vs 46 on the GPU).

**What blocks a better version:** in the Neural Engine format, 4 nodes still fall back to the CPU. Those are the transformer layer's two attention matrix multiplies and a GELU `Erf`. Getting them onto the Neural Engine would mean approximating GELU and restructuring the attention, and the result would still compete with SCRFD. I don't think it's worth it.

I also tried CoreML's fp16 accumulation on the GPU for RTMO: no measurable change (44–46 ms either way).

The one real lever left for RTMO is running it less often, for example on fewer tiles per frame in balanced and thorough. That changes what gets detected (recall), so it's a product decision rather than an optimisation. Speeding up the hardware further isn't possible.
