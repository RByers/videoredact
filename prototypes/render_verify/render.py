#!/usr/bin/env python
"""Prototype renderer: video + redaction plan -> sanitized MP4.  Implementations:
  pyav     : PyAV decode -> numpy YUV draw -> PyAV encode, per-frame PTS preserved   (A)
  pipe     : PyAV decode/draw -> raw frames piped to ffmpeg subprocess               (B1)
  drawbox  : ffmpeg-only, generated filter script (solid only)                       (B2)
Plan JSON: {"regions":[{"id":"r1","style":"solid|pixelate|blur","frames":{"12":[x0,y0,x1,y1],...}}]}
Coordinates: display-oriented (rotation already applied) pixels, x1/y1 exclusive.
"""
import argparse, json, subprocess, sys, time, fractions
import numpy as np
import av
from common import *

SUPPORTED = ("yuv420p", "yuv420p10le")


def fill_values(fmt, full_range, color):
    sh = 2 if "10" in fmt else 0
    if full_range:
        y = {"black": 0, "grey": 128, "white": 255}[color] << sh
    else:
        y = {"black": 16, "grey": 126, "white": 235}[color] << sh
    c = 128 << sh
    return y, c, c


def apply_boxes(planes, boxes, fv, fmt):
    """In-place YUV draw. Boxes are widened OUTWARD to even coordinates so 4:2:0 chroma is fully covered."""
    H, W = planes[0].shape
    sh = 2 if "10" in fmt else 0
    for (x0, y0, x1, y1, style) in boxes:
        x0, y0 = max(0, x0 - (x0 & 1)), max(0, y0 - (y0 & 1))
        x1, y1 = min(W, x1 + (x1 & 1)), min(H, y1 + (y1 & 1))
        if x1 <= x0 or y1 <= y0:
            continue
        if style == "solid":
            planes[0][y0:y1, x0:x1] = fv[0]
        else:
            # Irreversible "soft" look: <=4x4 cells of block means, quantised to 8 levels, flat chroma.
            # At most 16 cells * 3 bits survive per box => no recoverable detail (unlike real blur/mosaic).
            reg = planes[0][y0:y1, x0:x1].astype(np.float32)
            gy, gx = min(4, y1 - y0), min(4, x1 - x0)
            ys = np.linspace(0, y1 - y0, gy + 1).astype(int); xs = np.linspace(0, x1 - x0, gx + 1).astype(int)
            cells = np.array([[reg[ys[i]:ys[i+1], xs[j]:xs[j+1]].mean() for j in range(gx)] for i in range(gy)], np.float32)
            step = (256 << sh) / 8
            cells = np.floor(cells / step) * step + step / 2
            if style == "pixelate":
                out = np.repeat(np.repeat(cells, np.diff(ys), 0), np.diff(xs), 1)
            else:  # blur look: smooth upsample of the same coarse grid
                # bilinear upsample in numpy (importing cv2 next to PyAV prints duplicate-libavdevice objc warnings)
                cy = (np.arange(y1 - y0) + 0.5) / (y1 - y0) * gy - 0.5; cx = (np.arange(x1 - x0) + 0.5) / (x1 - x0) * gx - 0.5
                tmp = np.stack([np.interp(cx, np.arange(gx), cells[i]) for i in range(gy)])
                out = np.stack([np.interp(cy, np.arange(gy), tmp[:, j]) for j in range(x1 - x0)], 1)
            planes[0][y0:y1, x0:x1] = np.clip(out, 0, (1 << (8 + sh)) - 1).astype(planes[0].dtype)
        cx0, cy0, cx1, cy1 = x0 // 2, y0 // 2, x1 // 2, y1 // 2
        planes[1][cy0:cy1, cx0:cx1] = fv[1]
        planes[2][cy0:cy1, cx0:cx1] = fv[2]


def normalize_frame(frame):
    name = frame.format.name
    if name in SUPPORTED:
        return frame, name
    bits = frame.format.components[0].bits
    tgt = "yuv420p10le" if bits > 8 else "yuv420p"
    return frame.reformat(format=tgt), tgt


def parse_ranges(s):
    return [tuple(float(x) for x in r.split("-")) for r in s.split(",")] if s else []


def make_video_encoder(out, codec, in_ctx, w, h, fmt, tb, rate, args):
    opts = {"flags": "+bitexact"}
    if codec == "libx264":
        # NB: option key has a HYPHEN; "x264_params" is silently ignored. no-info drops the x264 version/options SEI.
        opts.update({"crf": str(args.crf), "preset": args.preset, "x264-params": "no-info=1"})
    elif codec == "libx265":
        opts.update({"crf": str(args.crf), "preset": args.preset, "x265-params": "no-info=1:log-level=error"})
    elif codec == "hevc_videotoolbox":
        opts.update(profile="main10" if "10" in fmt else "main")
    st = out.add_stream(codec, rate=rate, options=opts)
    c = st.codec_context
    c.width, c.height = w, h
    # VideoToolbox HEVC Main10 only accepts p010le (not yuv420p10le)
    c.pix_fmt = "p010le" if ("videotoolbox" in codec and "10" in fmt) else fmt
    c.time_base = tb
    st.time_base = tb
    if "videotoolbox" in codec:
        c.bit_rate = args.bitrate
    if "265" in codec or "hevc" in codec:
        try: c.codec_tag = "hvc1"
        except Exception as e: print("warn: codec_tag", e, file=sys.stderr)
    for k in ("color_primaries", "color_trc", "colorspace", "color_range"):
        v = getattr(in_ctx, k, None)
        if v is not None:
            try: setattr(c, k, v)
            except Exception as e: print("warn: cannot set", k, e, file=sys.stderr)
    return st


def render_pyav(a):
    plan, _ = load_plan(a.plan)
    rot = probe_rotation(a.input)
    inp = av.open(a.input)
    vs = inp.streams.video[0]
    vs.thread_type = "AUTO"
    as_ = inp.streams.audio[0] if (a.audio != "drop" and inp.streams.audio) else None
    out = av.open(a.output, "w", format="mp4", options={"movflags": "+faststart", "fflags": "+bitexact"})
    resampler = None
    aenc = None
    if as_:  # streams must all be added BEFORE the first mux() (header is written then); adding later segfaults
        aenc = out.add_stream("aac", rate=48000, options={"flags": "+bitexact"})
        lay = as_.layout.name if as_.layout.name in ("mono", "stereo") else "stereo"  # forcing mono->stereo costs -3 dB
        aenc.layout = lay; aenc.bit_rate = 128000
        resampler = av.AudioResampler(format="fltp", layout=lay, rate=48000)
    first_audio = True
    # video stream created up front too (same reason); dims/pixfmt from the stream, rotation baked in
    cw, ch = vs.codec_context.width, vs.codec_context.height
    if rot in (90, 270): cw, ch = ch, cw
    pf = vs.codec_context.pix_fmt
    pf = pf if pf in SUPPORTED else ("yuv420p10le" if "10" in pf or "12" in pf else "yuv420p")
    venc = make_video_encoder(out, a.codec, vs.codec_context, cw, ch, pf, vs.time_base, vs.average_rate or fractions.Fraction(30), a)
    fv = None
    # x264 always writes a version/settings SEI (NAL type 6) that "no-info" does not remove in this build;
    # strip every SEI NAL from AVC/HEVC (types 6 | 39,40) with a bitstream filter before muxing.
    sei = {"libx264": "6", "h264_videotoolbox": "6", "libx265": "39|40", "hevc_videotoolbox": "39|40"}[a.codec]
    bsf = av.bitstream.BitStreamFilterContext(f"filter_units=remove_types={sei}", in_stream=venc)
    mute = parse_ranges(a.mute)
    n = 0; t0 = time.time(); apts = 0
    streams = [vs] + ([as_] if as_ else [])
    for pkt in inp.demux(*streams):
        for fr in pkt.decode():
            if pkt.stream.type == "video":
                fr, fmt = normalize_frame(fr)
                full = fr.color_range == 2 or fr.format.name.startswith("yuvj")
                planes = frame_planes(fr)
                if rot:
                    planes = rotate_planes(planes, rot)   # bake rotation into pixels, no tag in output
                H, W = planes[0].shape
                if fv is None:
                    fv = fill_values(fmt, full, a.color)
                    assert (W, H) == (venc.codec_context.width, venc.codec_context.height), "dims changed mid-stream"
                apply_boxes(planes, plan.get(n, []), fv, fmt)
                nf = planes_to_frame(planes, fmt)
                if venc.codec_context.pix_fmt != fmt: nf = nf.reformat(format=venc.codec_context.pix_fmt)
                nf.pts = fr.pts; nf.time_base = fr.time_base
                for p in venc.encode(nf):
                    for q in bsf.filter(p): out.mux(q)
                n += 1
            else:  # audio: decode -> mute ranges -> re-encode AAC (never packet copy)
                if first_audio:
                    first_audio = False
                    apts = int(round(float(fr.pts * fr.time_base) * 48000)) if fr.pts is not None else 0
                for rf in resampler.resample(fr):
                    arr = rf.to_ndarray().copy()
                    t = (apts + np.arange(arr.shape[1])) / 48000.0
                    for (s, e) in mute:
                        arr[:, (t >= s) & (t < e)] = 0
                    nf = av.AudioFrame.from_ndarray(np.ascontiguousarray(arr), format="fltp", layout=lay)
                    nf.sample_rate = 48000; nf.pts = apts; nf.time_base = fractions.Fraction(1, 48000)
                    apts += arr.shape[1]
                    for p in aenc.encode(nf): out.mux(p)
    if venc:
        for p in venc.encode(None):
            for q in bsf.filter(p): out.mux(q)
        for q in bsf.filter(None): out.mux(q)
    if aenc:
        for p in aenc.encode(None): out.mux(p)
    out.close(); inp.close()
    dt = time.time() - t0
    return dict(frames=n, seconds=round(dt, 2), fps=round(n / dt, 1))


def render_pipe(a):
    plan, _ = load_plan(a.plan)
    rot = probe_rotation(a.input)
    inp = av.open(a.input); vs = inp.streams.video[0]; vs.thread_type = "AUTO"
    fps = vs.average_rate
    proc = None; n = 0; t0 = time.time()
    for fr in inp.decode(vs):
        fr, fmt = normalize_frame(fr)
        full = fr.color_range == 2 or fr.format.name.startswith("yuvj")
        planes = frame_planes(fr)
        if rot: planes = rotate_planes(planes, rot)
        H, W = planes[0].shape
        if proc is None:
            fv = fill_values(fmt, full, a.color)
            enc = {"libx264": ["-c:v", "libx264", "-crf", str(a.crf), "-preset", a.preset, "-bsf:v", "filter_units=remove_types=6"],
                   "h264_videotoolbox": ["-c:v", "h264_videotoolbox", "-b:v", str(a.bitrate)],
                   "hevc_videotoolbox": ["-c:v", "hevc_videotoolbox", "-b:v", str(a.bitrate), "-tag:v", "hvc1"] + (["-profile:v", "main10"] if "10" in fmt else []),
                   "libx265": ["-c:v", "libx265", "-crf", str(a.crf), "-preset", a.preset, "-tag:v", "hvc1", "-x265-params", "info=0:log-level=error", "-bsf:v", "filter_units=remove_types=39|40"]}[a.codec]
            cmd = [FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-f", "rawvideo", "-pix_fmt", fmt, "-s", f"{W}x{H}",
                   "-framerate", str(fps), "-i", "-"]
            if a.audio != "drop":
                cmd += ["-i", a.input, "-map", "0:v", "-map", "1:a:0?", "-c:a", "aac", "-b:a", "128k"]
                if a.mute:
                    cmd += ["-af", ",".join(f"volume=enable='between(t,{s},{e})':volume=0" for s, e in parse_ranges(a.mute))]
            else:
                cmd += ["-map", "0:v"]
            cmd += enc + ["-map_metadata", "-1", "-map_chapters", "-1", "-fflags", "+bitexact", "-flags:v", "+bitexact",
                          "-flags:a", "+bitexact", "-metadata:s:v", "encoder=", "-metadata:s:a", "encoder=", "-movflags", "+faststart", a.output]
            proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
        apply_boxes(planes, plan.get(n, []), fv, fmt)
        for p in planes: proc.stdin.write(np.ascontiguousarray(p).tobytes())
        n += 1
    proc.stdin.close(); proc.wait()
    dt = time.time() - t0
    return dict(frames=n, seconds=round(dt, 2), fps=round(n / dt, 1))


def render_drawbox(a):
    """ffmpeg-only: one drawbox per run of identical boxes with enable=between(n,a,b). Solid only."""
    plan, _ = load_plan(a.plan)
    runs = {}
    for n in sorted(plan):
        for (x0, y0, x1, y1, st) in plan[n]:
            k = (x0 - (x0 & 1), y0 - (y0 & 1), x1 + (x1 & 1), y1 + (y1 & 1))
            r = runs.setdefault(k, [])
            if r and r[-1][1] == n - 1: r[-1][1] = n
            else: r.append([n, n])
    col = {"black": "black", "grey": "gray", "white": "white"}[a.color]
    parts = [f"drawbox=x={x0}:y={y0}:w={x1-x0}:h={y1-y0}:color={col}:t=fill:enable='between(n,{s},{e})'"
             for (x0, y0, x1, y1), rs in runs.items() for (s, e) in rs]
    open(a.output + ".filters", "w").write(",".join(parts) if parts else "null")
    cmd = [FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-i", a.input, "-/vf", a.output + ".filters",
           "-map", "0:v:0", "-fps_mode", "passthrough", "-enc_time_base", "demux", "-an", "-sn", "-dn", "-c:v", a.codec,
           "-crf", str(a.crf), "-preset", a.preset, "-map_metadata", "-1", "-map_chapters", "-1", "-fflags", "+bitexact",
           "-flags:v", "+bitexact", "-metadata:s:v", "encoder=", "-bsf:v", "filter_units=remove_types=6", "-movflags", "+faststart", a.output]
    t0 = time.time(); subprocess.check_call(cmd); dt = time.time() - t0
    return dict(seconds=round(dt, 2), n_drawbox=len(parts))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("input"); ap.add_argument("plan"); ap.add_argument("output")
    ap.add_argument("--impl", default="pyav", choices=["pyav", "pipe", "drawbox"])
    ap.add_argument("--codec", default="libx264", choices=["libx264", "libx265", "h264_videotoolbox", "hevc_videotoolbox"])
    ap.add_argument("--crf", type=int, default=18); ap.add_argument("--preset", default="medium")
    ap.add_argument("--bitrate", type=int, default=12_000_000)
    ap.add_argument("--audio", default="drop", choices=["drop", "reencode"])
    ap.add_argument("--mute", default="", help="seconds ranges, e.g. 1.0-2.5,4-5")
    ap.add_argument("--color", default="black", choices=["black", "grey", "white"])
    a = ap.parse_args()
    print(json.dumps({"pyav": render_pyav, "pipe": render_pipe, "drawbox": render_drawbox}[a.impl](a)))


if __name__ == "__main__":
    main()
