#!/usr/bin/env python
"""Generate a synthetic plan: 3 moving boxes/frame (odd sizes/coords, some clipped at frame edges), some empty frames.
usage: gen_plan.py input out.json [style]   (frame count via packet demux; display dims via ffprobe+rotation)"""
import sys, json, math, random
import av
from common import *

inp, outp = sys.argv[1:3]
style = sys.argv[3] if len(sys.argv) > 3 else "solid"
rot = probe_rotation(inp)
c = av.open(inp); vs = c.streams.video[0]
nfr = sum(1 for p in c.demux(vs) if p.size)
W, H = vs.codec_context.width, vs.codec_context.height
if rot in (90, 270): W, H = H, W
rnd = random.Random(7)
regions = []
for r in range(3):
    fr = {}
    bw, bh = rnd.randint(W // 20, W // 6) | 1, rnd.randint(H // 12, H // 4) | 1
    for n in range(nfr):
        if n % 17 == 5 and r == 0: continue  # gaps: frame with no box for this region
        cx = int(W / 2 + (W / 2.1) * math.sin(n / 23 + r * 2)); cy = int(H / 2 + (H / 2.1) * math.cos(n / 31 + r))
        x0, y0 = cx - bw // 2, cy - bh // 2
        b = [max(0, x0), max(0, y0), min(W, x0 + bw), min(H, y0 + bh)]
        if b[2] - b[0] > 1 and b[3] - b[1] > 1: fr[str(n)] = b
    regions.append({"id": f"r{r}", "style": style, "frames": fr})
json.dump({"version": 1, "display_size": [W, H], "n_frames": nfr, "regions": regions}, open(outp, "w"))
print(outp, nfr, W, H)
