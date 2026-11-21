#!/usr/bin/env python3
"""Source video -> browser proxy (H.264 MP4, CFR, 1 proxy frame per source frame)
+ frames.json (index -> source pts) + meta.json + fake tracks.json.

Usage: make_proxy.py SRC OUTDIR [--max-seconds 20] [--gop 12|1] [--objects 6] [--no-stamp]
"""
import argparse, json, math, os, random, subprocess, sys
from fractions import Fraction
import numpy as np, cv2

ROOT = "/Users/rbagent/code/videoredact"
FFMPEG = os.environ.get("FFMPEG", f"{ROOT}/vendor/bin/ffmpeg")
FFPROBE = os.environ.get("FFPROBE", f"{ROOT}/vendor/bin/ffprobe")
NBITS = 24  # barcode bits (frame index, MSB first), preceded by black+white reference cells


def probe(src):
    out = subprocess.check_output([FFPROBE, "-v", "error", "-select_streams", "v:0", "-show_entries",
        "stream=width,height,avg_frame_rate,r_frame_rate:stream_tags=rotate:stream_side_data=rotation",
        "-of", "json", src])
    s = json.loads(out)["streams"][0]
    rot = 0
    for sd in s.get("side_data_list", []) or []:
        if "rotation" in sd: rot = int(sd["rotation"])
    if "rotate" in s.get("tags", {}): rot = -int(s["tags"]["rotate"])
    w, h = s["width"], s["height"]
    if rot % 180 != 0: w, h = h, w  # ffmpeg CLI autorotates, so output dims are swapped

    def fr(x):
        a, b = x.split("/")
        return Fraction(int(a), int(b)) if int(b) else Fraction(0)
    f = fr(s["avg_frame_rate"]) or fr(s["r_frame_rate"])
    return w, h, f.limit_denominator(1001), rot


def source_pts(src, max_s):
    cmd = [FFPROBE, "-v", "error", "-select_streams", "v:0", "-show_entries",
           "frame=best_effort_timestamp_time", "-of", "csv=p=0"]
    if max_s: cmd += ["-read_intervals", f"%+{max_s + 1}"]
    cmd.append(src)
    vals = [float(x) for x in subprocess.check_output(cmd, text=True).split() if x.strip() not in ("", "N/A")]
    return sorted(vals)


def stamp(img, n, cell):
    bits = [0, 1] + [(n >> (NBITS - 1 - i)) & 1 for i in range(NBITS)]
    for i, b in enumerate(bits):
        img[0:cell, i * cell:(i + 1) * cell] = 255 if b else 0
    cv2.putText(img, str(n), (4, cell * 2 + cell // 2), cv2.FONT_HERSHEY_SIMPLEX, cell / 22.0,
                (0, 255, 255), max(1, cell // 8), cv2.LINE_AA)


def make_tracks(w, h, nframes, nobj, seed=1):
    rnd = random.Random(seed)
    classes = ["face", "face", "plate", "person", "text"]
    objs = []
    for i in range(nobj):
        c = classes[i % len(classes)]
        bw = int(w * rnd.uniform(0.04, 0.09))
        bh = int(bw * (0.5 if c == "plate" else 1.2 if c == "person" else 1.0))
        if rnd.random() < 0.6: s, e = 0, nframes - 1
        else:
            s = rnd.randrange(0, nframes // 2); e = min(nframes - 1, s + rnd.randrange(nframes // 4, nframes))
        cx, cy = rnd.uniform(.15, .85) * w, rnd.uniform(.15, .85) * h
        ax, ay = rnd.uniform(.05, .2) * w, rnd.uniform(.03, .15) * h
        fx, fy, ph = rnd.uniform(.5, 2.5), rnd.uniform(.5, 2.5), rnd.uniform(0, 6.28)
        fr = {}
        for f in range(s, e + 1):
            t = f / max(1, nframes - 1) * 2 * math.pi
            x = cx + ax * math.sin(fx * t + ph) + rnd.gauss(0, 1.5) - bw / 2  # jitter like a real tracker
            y = cy + ay * math.cos(fy * t) + rnd.gauss(0, 1.5) - bh / 2
            fr[str(f)] = [int(max(0, min(w - bw, x))), int(max(0, min(h - bh, y))), bw, bh]
        objs.append({"id": f"o{i+1}", "class": c, "label": f"{c} {i+1}", "enabled": rnd.random() < .85,
                     "style": {"type": "solid", "color": "#000000"} if c != "face" else {"type": "blur"},
                     "span": [s, e], "frames": fr, "keys": {}, "manual": False})
    return objs


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("src"); ap.add_argument("out")
    ap.add_argument("--max-seconds", type=float, default=20)
    ap.add_argument("--gop", type=int, default=12, help="1 = all-intra")
    ap.add_argument("--objects", type=int, default=6)
    ap.add_argument("--no-stamp", action="store_true")
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    sw, sh, fps, rot = probe(a.src)
    sc = min(1.0, 1920 / max(sw, sh), 1080 / min(sw, sh))
    pw, ph = int(round(sw * sc / 2)) * 2, int(round(sh * sc / 2)) * 2
    cell = max(8, round(min(pw, ph) / 54))
    maxf = int(a.max_seconds * float(fps)) if a.max_seconds else 0
    pts = source_pts(a.src, a.max_seconds)
    print(f"source {sw}x{sh} rot={rot} fps={fps} -> proxy {pw}x{ph}, {len(pts)} frames probed", file=sys.stderr)
    dec_cmd = [FFMPEG, "-v", "error", "-i", a.src, "-an"] + (["-frames:v", str(maxf)] if maxf else []) + [
        "-vf", f"scale={pw}:{ph}:flags=bicubic", "-fps_mode", "passthrough", "-f", "rawvideo", "-pix_fmt", "bgr24", "-"]
    enc_cmd = [FFMPEG, "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{pw}x{ph}",
               "-framerate", str(fps), "-i", "-", "-vf", "scale=out_color_matrix=bt709:out_range=tv",
               "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p", "-g", str(a.gop),
               "-bf", "0", "-keyint_min", str(a.gop), "-sc_threshold", "0", "-colorspace", "bt709",
               "-color_primaries", "bt709", "-color_trc", "bt709", "-movflags", "+faststart", "-an",
               f"{a.out}/proxy.mp4"]
    dec = subprocess.Popen(dec_cmd, stdout=subprocess.PIPE)
    enc = subprocess.Popen(enc_cmd, stdin=subprocess.PIPE)
    fsz = pw * ph * 3
    n = 0
    while True:
        buf = dec.stdout.read(fsz)
        if len(buf) < fsz: break
        img = np.frombuffer(buf, np.uint8).reshape(ph, pw, 3).copy()
        if not a.no_stamp: stamp(img, n, cell)
        enc.stdin.write(img.tobytes()); n += 1
    enc.stdin.close(); enc.wait(); dec.wait()
    pts = pts[:n]
    if len(pts) < n: print(f"WARNING: only {len(pts)} source pts for {n} frames", file=sys.stderr)
    json.dump({"fps": [fps.numerator, fps.denominator], "n_frames": n, "src_pts": pts},
              open(f"{a.out}/frames.json", "w"))
    meta = {"src": os.path.basename(a.src), "src_w": sw, "src_h": sh, "proxy_w": pw, "proxy_h": ph,
            "rotation_baked": rot, "fps": float(fps), "fps_num": fps.numerator, "fps_den": fps.denominator,
            "n_frames": n, "gop": a.gop, "stamp": not a.no_stamp, "barcode_cell": cell, "barcode_bits": NBITS}
    json.dump(meta, open(f"{a.out}/meta.json", "w"), indent=1)
    json.dump({"version": 1, **{k: meta[k] for k in ("src_w", "src_h", "fps", "n_frames")},
               "objects": make_tracks(sw, sh, n, a.objects)}, open(f"{a.out}/tracks.json", "w"))
    print(json.dumps(meta))


if __name__ == "__main__":
    main()
