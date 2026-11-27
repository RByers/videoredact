# 23. Overlapping object detection deduplication

*Started 2026-11-27 09:32 · session `8a122209-6044-483f-913f-6af09796e8a0`*

---

## 🧑 Prompt

Multiple overlapping objects are often detected when there is only one. For example in the batch I just ran now, t6, t7 and t22 are all the same face and the detected objects overlap in time and space. Find a way to fix this to keep only the most reliable one (if necessary make the sensitivity adjustable but default to a good balance)

---

### 🤖 Claude

The job is j_4db3d07fcc. Let me look at the tracker and tracks.json.

---

### 🤖 Claude

Now let's look at t6, t7, t22 in the user's job.

---

### 🤖 Claude

On your batch the new pass cuts 50 objects to 25. I'm now checking frame crops to make sure it isn't merging different people.

---

### 🤖 Claude

Adding a `merge_overlap` setting (default 0.6, 0 = off): it goes in the model, the track stage, the setup UI, the CLI and the docs.

---

### 🤖 Claude

The new tests pass. The full suite is running in the background. Meanwhile I'm re-running the full track stage on a scratch copy of your batch, so your real job isn't touched.

---

### 🤖 Claude

Waiting for the full test suite to finish.

---

### 🤖 Claude

Full suite still running; I'll wait for its notification.

---

### 🤖 Claude

The web tests pass (0 failures). The Python suite is still running in the background, and I'll merge into `main` once it finishes clean.

---

### 🤖 Claude

I fixed this: when several face/head objects sit on the same person, the weaker ones are now merged into the most reliable one. It's merged into `main`.

**Why t6, t7 and t22 stayed separate:**
- **t7** was a second, weaker face track on the same man (scores 0.55–0.69).
- **t6** was another face track (frames 191–604) that had taken in his high-scoring head track and so ran the whole clip. Because t6 and t7 overlapped in time, the existing step that joins track pieces couldn't connect them. The existing duplicate check runs too early to see either combined track.
- **t22** was a 3-detection head fragment with a poorly sized box, so it never joined the face either.

**What changed:** tracking now ends with one more step ([tracker.py](../videoredact/track/tracker.py)):
- An object is merged into a more reliable one when, for at least 60 % of its lifetime, their boxes overlap. "Overlap" means at least half of the smaller box falls inside the other, and neither box is more than 3× the other's size.
- Reliability is the number of detections times their average score, so t6 wins.
- The merge takes the union of both boxes, so nothing either object covered loses its redaction. If a face and a head merge, the result stays a face, which gets the larger margin.

**On your batch's video:** 50 objects become 28 (22 merges), and t7 and t22 both go into t6. I looked at frame crops for most merges and each pair was the same person. The 3× size limit came from that check: without it, a seated woman's head was merged into an oversized box belonging to the woman standing next to her.

**Sensitivity:** there's a new **Merge duplicates** slider in the batch settings, also available as `--merge-overlap` on the command line. The default is 60 %; lower merges more and 0 turns it off. Since a merge never removes coverage, the trade-off is fewer objects to review versus slightly bigger boxes and objects that switch on and off together.

**Tests:** I added `tests/detect/test_overlap_dedup.py`. The suite passes except `test_serve_end_to_end`, which failed because port 8713 was already taken by another running process; it isn't related to this change.

**Separate problem I spotted:** a few face objects have very large boxes over long stretches. t5 grows to about 260 px wide between frames 140 and 300, and t6 reaches about 600×1190 px near frame 620. Those boxes block a couple of merges that should happen, such as t20 into t5. It's a different issue, so I didn't change it here.

Your existing job (j_4db3d07fcc) hasn't been re-tracked. Its plan has your review edits, and re-running track and plan would replace them. Should I re-run it now, or leave it as it is?

---

## 🧑 Prompt

Yes, re-run it. But in the case I gave you, one of the detections, t49, jumped to being well off the face. Would that result in a large merged box? How should we best handle bugs like that?

---

### 🤖 Claude

Fixed for t6. t5 still has oversized boxes (frames 140–300), so I'm checking where those come from.

---

### 🤖 Claude

No oversized boxes are left. I'm checking the new output visually at the two problem spots (frames 200 and 612).

---

### 🤖 Claude

The tests pass. Updating the architecture note, then running the full suite.

---

### 🤖 Claude

Waiting on the full suite. Other sessions are running tests in parallel, which explains the earlier port clash.

---

### 🤖 Claude

I'll wait for the suite's completion notice before committing.

---

### 🤖 Claude

`main` moved on (two pixelation commits from another session), so I'm rebasing onto it.

---

### 🤖 Claude

That chain merged even though one test failed, because the tail command's exit status masked the failure. I'm checking whether my change caused it or it was already on `main`.

---

### 🤖 Claude

I re-ran track and plan on your batch, and it now has 28 objects (was 50), none with oversized boxes. Your edited plan (rev 6) is saved as `plan.rev6.json` in the job folder; the new plan starts at rev 0, so your earlier edits will need redoing.

**What jumped off the face.** t49 was right: frames 600–620 are a fast camera pan, and t49 is the real face moving up out of the frame. The bad box was t6's, and it came from head absorption, a step that already existed and merges a head object into the face of the same person. The new duplicate merge made it worse, because it also merges boxes as a union.
- t6's face track ended at frame 604. After that it only had padding: a held, slowly growing guess at where the face might be.
- That guess was merged with the head detections racing off-screen, giving a box about 600×1200 px.
- So yes: merging the two boxes as a union turned one wrong input into a huge box.

**A second bug of the same kind (t5).** A head track sat on the standing woman for about its first 140 frames, then the tracker switched it onto someone else, 150+ px away. Head absorption only requires overlap on 60 % of frames, so it still merged them, and the box stretched across both people.

**How merges now guard against this** (both head absorption and the new duplicate merge, in [tracker.py](../videoredact/track/tracker.py)):
1. **Detections beat guesses.** A padding guess is used only where neither object has a detection, so it can't be merged with the other object's real boxes.
2. **No merge when they're clearly apart.** Two objects that are clearly apart (barely touching) for more than 0.5 s while both are detected are never merged, because that pattern means the tracker switched people.
3. **Size gate.** From the first change: boxes more than 3× different in size don't count as overlapping.

Every detection is still covered. When a merge is refused, the objects simply stay separate.

I checked crops at frames 200 and 608–616: t6 stays on the man through the pan, and t5 stays on the standing woman. Two tests cover these cases, and everything is on `main`.

**Limits:**
- The seated woman still has two head objects around frame 200, because the switched track now sits on her too. A full fix would split a track at the point where it switches people.
- `test_fixture_render_is_painted` fails on `main`. It came from another session's pixelation-size commit and fails without my changes too.
- The `test_serve_end_to_end` failure was another session's server holding the same port.
