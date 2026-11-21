#!/usr/bin/env python
"""Speed / size / quality table: implementation x encoder x resolution (run sequentially, nothing else running)."""
import subprocess, sys, json, os
from common import FFMPEG
W = "/Users/rbagent/code/videoredact/work/proto-render"
PY = "/Users/rbagent/code/videoredact/.venv/bin/python"
here = os.path.dirname(os.path.abspath(__file__))
# 2 s 4K slice so the matrix stays quick
k4 = f"{W}/in/e_4k60_2s.mp4"
if not os.path.exists(k4):
    subprocess.run([FFMPEG, "-v", "error", "-y", "-t", "2", "-i", f"{W}/in/e_4k60.mp4", "-c", "copy", k4], check=True)
    subprocess.run([PY, f"{here}/gen_plan.py", k4, f"{W}/plans/e_4k60_2s.json"], check=True)
runs = [  # (label, input, plan, impl, codec, extra)
    ("1080p", "f_bframe_off", "pyav", "libx264", []),
    ("1080p", "f_bframe_off", "pyav", "h264_videotoolbox", []),
    ("1080p", "f_bframe_off", "pyav", "hevc_videotoolbox", []),
    ("1080p", "f_bframe_off", "pyav", "libx265", ["--preset", "fast"]),
    ("1080p", "f_bframe_off", "pipe", "libx264", []),
    ("1080p", "f_bframe_off", "pipe", "hevc_videotoolbox", []),
    ("1080p", "f_bframe_off", "drawbox", "libx264", []),
    ("4K60", "e_4k60_2s", "pyav", "libx264", []),
    ("4K60", "e_4k60_2s", "pyav", "libx264", ["--preset", "veryfast"]),
    ("4K60", "e_4k60_2s", "pyav", "h264_videotoolbox", ["--bitrate", "40000000"]),
    ("4K60", "e_4k60_2s", "pyav", "hevc_videotoolbox", ["--bitrate", "30000000"]),
    ("4K60", "e_4k60_2s", "pipe", "hevc_videotoolbox", ["--bitrate", "30000000"]),
]
print("res   impl     codec               fps    sec   MB   outsidePSNRmin  verify")
for res, b, impl, codec, extra in runs:
    src = f"{W}/in/{b}.mp4"; plan = f"{W}/plans/{b}.json"
    out = f"{W}/out/bench_{res}_{impl}_{codec}{''.join(extra).replace('-', '')}.mp4"
    r = subprocess.run([PY, f"{here}/render.py", src, plan, out, "--impl", impl, "--codec", codec, *extra], capture_output=True, text=True)
    if r.returncode:
        print(res, impl, codec, "RENDER FAIL", r.stderr.strip()[-200:]); continue
    j = json.loads(r.stdout.strip().splitlines()[-1])
    vr = subprocess.run([PY, f"{here}/verify.py", src, plan, out, "--json", out + ".json"], capture_output=True, text=True)
    vj = json.load(open(out + ".json"))
    nfr = vj["frames_out"]
    sec = j["seconds"]
    print(f"{res:5s} {impl:8s} {codec:19s} {nfr / sec:5.1f} {sec:5.1f} {os.path.getsize(out) / 1e6:5.1f} {vj['psnr_outside_min']:>8} "
          f"  {'PASS' if vj['pass'] else 'FAIL: ' + '; '.join(vj['fails'])[:160]}")
    os.remove(out); os.remove(out + ".json")
    if os.path.exists(out + ".filters"): os.remove(out + ".filters")
