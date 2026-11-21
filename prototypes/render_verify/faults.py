#!/usr/bin/env python
"""Fault injection: show verify.py FAILS on each defect and PASSES on the clean render (baseline a_rot90)."""
import subprocess, json, os, sys, copy
from common import FFMPEG
W = "/Users/rbagent/code/videoredact/work/proto-render"
PY = "/Users/rbagent/code/videoredact/.venv/bin/python"
here = os.path.dirname(os.path.abspath(__file__))
SRC = f"{W}/in/a_rot90.mp4"; PLAN = f"{W}/plans/a_rot90.json"; META = f"{W}/in/d_meta.mp4"
os.makedirs(f"{W}/faults", exist_ok=True)
def run(*a):
    return subprocess.run(list(a), capture_output=True, text=True)
def render(plan, out):
    r = run(PY, f"{here}/render.py", SRC, plan, out, "--audio", "reencode"); assert r.returncode == 0, r.stderr
def verify(out):
    r = run(PY, f"{here}/verify.py", SRC, PLAN, out, "--allow-audio")
    lines = r.stdout.strip().splitlines()
    return r.returncode, lines[0][:4], [l.strip()[:110] for l in [l for l in lines[1:] if l.strip().startswith('-')][:12]]
good = f"{W}/faults/good.mp4"; render(PLAN, good)
plan = json.load(open(PLAN))
cases = {"clean (expect PASS)": good}
# 1 plan shifted by one frame
p1 = copy.deepcopy(plan)
for r in p1["regions"]: r["frames"] = {str(int(k) + 1): v for k, v in r["frames"].items()}
json.dump(p1, open(f"{W}/faults/p_shift.json", "w")); render(f"{W}/faults/p_shift.json", f"{W}/faults/shift.mp4"); cases["plan shifted +1 frame"] = f"{W}/faults/shift.mp4"
# 2 one box dropped on one frame
p2 = copy.deepcopy(plan); k = sorted(p2["regions"][1]["frames"], key=int)[100]; del p2["regions"][1]["frames"][k]
json.dump(p2, open(f"{W}/faults/p_drop.json", "w")); render(f"{W}/faults/p_drop.json", f"{W}/faults/drop.mp4"); cases[f"box dropped (region1, frame {k})"] = f"{W}/faults/drop.mp4"
# 3 metadata left in (location/title/chapters/creation_time copied from d_meta) + encoder tag (no bitexact)
run(FFMPEG, "-y", "-v", "error", "-i", good, "-i", META, "-map", "0", "-c", "copy", "-map_metadata", "1", "-map_chapters", "1", f"{W}/faults/meta.mp4")
cases["metadata left in (GPS/title/chapter)"] = f"{W}/faults/meta.mp4"
run(FFMPEG, "-y", "-v", "error", "-i", good, "-c", "copy", f"{W}/faults/enc.mp4")  # remux without bitexact => 'encoder' tag
cases["only ffmpeg encoder tag added"] = f"{W}/faults/enc.mp4"
# 4 extra stream kept (subtitle with PII text from d_meta)
run(FFMPEG, "-y", "-v", "error", "-i", good, "-i", META, "-map", "0", "-map", "1:s:0", "-c", "copy", f"{W}/faults/extra.mp4")
cases["extra subtitle stream kept"] = f"{W}/faults/extra.mp4"
# 5 one frame missing (pts kept)
run(FFMPEG, "-y", "-v", "error", "-i", good, "-vf", "select='not(eq(n,50))'", "-fps_mode", "passthrough", "-c:v", "libx264", "-crf", "16", "-an", "-fflags", "+bitexact", f"{W}/faults/dropf.mp4")
cases["one frame missing"] = f"{W}/faults/dropf.mp4"
# 6 all timestamps shifted 10 ms
run(FFMPEG, "-y", "-v", "error", "-i", good, "-vf", "setpts=PTS+if(gte(N\\,100)\\,0.01\\,0)/TB", "-fps_mode", "passthrough", "-enc_time_base", "1/90000", "-c:v", "libx264", "-crf", "16", "-an", "-fflags", "+bitexact", f"{W}/faults/ptsshift.mp4")
cases["timestamps +10 ms from frame 100"] = f"{W}/faults/ptsshift.mp4"
# 7 rotation tag instead of baked pixels (upright pixels kept sideways + display matrix)
run(FFMPEG, "-y", "-v", "error", "-display_rotation", "90", "-i", good, "-c", "copy", f"{W}/faults/rot.mp4")
cases["rotation tag re-added"] = f"{W}/faults/rot.mp4"
# 8 frame content offset by one frame but timestamps intact (renderer off-by-one decode)
run(FFMPEG, "-y", "-v", "error", "-i", good, "-vf", "tpad=start=1:start_mode=clone,trim=end_frame=240,setpts=N/(30000/1001)/TB", "-fps_mode", "passthrough", "-c:v", "libx264", "-crf", "12", "-an", "-fflags", "+bitexact", f"{W}/faults/content.mp4")
cases["content delayed 1 frame (same count)"] = f"{W}/faults/content.mp4"
for name, f in cases.items():
    rc, st, why = verify(f)
    print(f"{name:42s} rc={rc} {st}")
    for w in why: print("      ", w)
