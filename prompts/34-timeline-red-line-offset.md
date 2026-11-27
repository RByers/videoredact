# 34. Timeline red line offset

*Started 2026-11-27 10:33 · session `0c7ca6f5-684f-48db-8df3-4ddbace7d7ab`*

---

## 🧑 Prompt

on the timeline view the red line seems to be offset - showing further ahead than the video actually is. Clicking the timeline should position the red line at the point of click.

---

### 🤖 Claude

Running the app against the mock server to check the fix in the browser.

---

### 🤖 Claude

Now I'll click near the right end of the ruler and compare the click x to the line's x.

---

### 🤖 Claude

Within ~2px everywhere, which is just rounding to the nearest frame on this short clip (the old formula would have been ~19px ahead at the right end). Quick visual check:

---

### 🤖 Claude

Line at frame 85 (2.83s) lines up with the ruler ticks. Running the web tests, then committing and merging to main.

---

### 🤖 Claude

I fixed the red line on the timeline. It now sits where you click and lines up with where the video actually is. The fix is on `main`.

**Cause:** the line's position ignored the 10px of padding on each side of the timeline. So it ran ahead of the true frame, and the gap grew toward the right end, reaching about 20px.

**Fix:** the line is now placed by measuring the timeline's time ruler, which is what clicks already use to pick a frame. Clicking and the red line now use the same measurement, so they can't disagree. The change is in [timeline.js](../videoredact/web/static/timeline.js) and [style.css](../videoredact/web/static/style.css).

**Checked:** I ran the app against the test server with the sample clip and clicked at 5%, 50% and 95% along the ruler. The line landed within about 2px of each click, which is just rounding to the nearest frame on a short clip. Before the fix it would have been about 19px ahead at the 95% point. The web tests pass.

(The background job "failed" notice is only the test server I shut down when I was done.)
