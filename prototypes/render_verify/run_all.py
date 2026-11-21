#!/usr/bin/env python
"""Render + verify every synthesized input with the chosen implementation; prints a results table."""
import subprocess, sys, json, os, glob
W = "/Users/rbagent/code/videoredact/work/proto-render"
PY = "/Users/rbagent/code/videoredact/.venv/bin/python"
impl = sys.argv[1] if len(sys.argv) > 1 else "pyav"
codec_over = sys.argv[2] if len(sys.argv) > 2 else None
here = os.path.dirname(os.path.abspath(__file__))
for f in sorted(glob.glob(W + "/in/*")):
    b = os.path.basename(f).rsplit(".", 1)[0]
    plan = f"{W}/plans/{b}.json"; out = f"{W}/out/{b}_{impl}.mp4"
    codec = codec_over or ("libx265" if b.startswith("c_") else "libx264")
    r = subprocess.run([PY, f"{here}/render.py", f, plan, out, "--impl", impl, "--codec", codec, "--audio", "reencode"], capture_output=True, text=True)
    print(f"== {b} [{impl}/{codec}] render:", (r.stdout.strip() or r.stderr.strip()[-300:]))
    if r.returncode: continue
    v = subprocess.run([PY, f"{here}/verify.py", f, plan, out, "--allow-audio"], capture_output=True, text=True)
    print(v.stdout.strip()[:1500], v.stderr.strip()[-300:])
    print("   size MB:", round(os.path.getsize(out) / 1e6, 1))
