#!/usr/bin/env python
"""Independent verification of a rendered redaction output (prototype).
Independence: source frames/timestamps come from the ffmpeg/ffprobe CLI (autorotate, passthrough), the output is
re-decoded with PyAV, and no code from render.py is used.
Checks: (i) frame count + timestamps, (ii) box coverage, (iii) outside-box PSNR vs source, (iv) metadata whitelist.
usage: verify.py SOURCE PLAN OUTPUT [--allow-audio] [--json out.json]   exit 0 = PASS, 1 = FAIL
"""
import argparse, json, re, subprocess, sys, fractions, math
import numpy as np
import av
from common import *

FR = fractions.Fraction
ALLOWED_FMT_TAGS = {"major_brand", "minor_version", "compatible_brands"}
ALLOWED_STREAM_TAGS = {"language": {"und"}, "handler_name": {"VideoHandler", "SoundHandler"}}
FORBIDDEN_EXIF = re.compile(r"GPS|Make|Model|Software|Author|Artist|Title|Comment|Location|Keys|Serial|Description|"
                            r"Encoder|Lens|UserData|Chapter|Thumbnail|Cover|Timecode|Rotation", re.I)


def src_timestamps(path):
    """presentation timestamps (as Fractions of seconds) of source video frames, via ffprobe."""
    j = ffprobe_json(path)
    vs = next(s for s in j["streams"] if s["codec_type"] == "video" and not s["disposition"].get("attached_pic"))
    out = subprocess.check_output([FFPROBE, "-v", "error", "-select_streams", f"{vs['index']}", "-show_entries",
                                   "frame=pts,pkt_pts,best_effort_timestamp", "-of", "json", path])
    tb = FR(vs["time_base"])
    ts = []
    for f in json.loads(out)["frames"]:
        p = f.get("pts", f.get("best_effort_timestamp"))
        ts.append(None if p in (None, "N/A") else int(p) * tb)
    return ts, vs


def src_raw_frames(path, pix_fmt, W, H):
    """Yield source frames as (Y,U,V) planes using the ffmpeg CLI (autorotate on, no frame dup/drop)."""
    bps = 2 if "10" in pix_fmt else 1
    dt = np.uint16 if bps == 2 else np.uint8
    cmd = [FFMPEG, "-v", "error", "-i", path, "-map", "0:v:0", "-fps_mode", "passthrough", "-pix_fmt", pix_fmt,
           "-f", "rawvideo", "-"]
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, bufsize=1 << 24)
    ysz, csz = W * H, (W // 2) * (H // 2)
    try:
        while True:
            buf = p.stdout.read((ysz + 2 * csz) * bps)
            if len(buf) < (ysz + 2 * csz) * bps:
                break
            a = np.frombuffer(buf, dtype=dt)
            yield (a[:ysz].reshape(H, W), a[ysz:ysz + csz].reshape(H // 2, W // 2),
                   a[ysz + csz:].reshape(H // 2, W // 2))
    finally:
        p.kill()


def laplace(a):
    a = a.astype(np.float32)
    return a[1:-1, 1:-1] * 4 - a[:-2, 1:-1] - a[2:, 1:-1] - a[1:-1, :-2] - a[1:-1, 2:]


def audit_metadata(src, out, allow_audio):
    fails, info = [], {}
    j = ffprobe_json(out)
    vids = [s for s in j["streams"] if s["codec_type"] == "video"]
    auds = [s for s in j["streams"] if s["codec_type"] == "audio"]
    others = [s for s in j["streams"] if s["codec_type"] not in ("video", "audio")]
    if len(vids) != 1: fails.append(f"expected exactly 1 video stream, found {len(vids)}")
    if len(auds) > (1 if allow_audio else 0): fails.append(f"unexpected audio streams: {len(auds)}")
    for s in others: fails.append(f"non-whitelisted stream #{s['index']} type={s['codec_type']} codec={s.get('codec_name')}")
    for s in j["streams"]:
        if s.get("disposition", {}).get("attached_pic"): fails.append(f"attached_pic stream #{s['index']}")
        for k, v in s.get("tags", {}).items():
            if k not in ALLOWED_STREAM_TAGS or v not in ALLOWED_STREAM_TAGS[k]:
                fails.append(f"stream #{s['index']} tag {k}={v!r}")
        for sd in s.get("side_data_list", []):
            fails.append(f"stream #{s['index']} side data: {sd.get('side_data_type')}")
    if j.get("chapters"): fails.append(f"{len(j['chapters'])} chapters present")
    if j.get("programs"): fails.append("programs present")
    for k, v in j["format"].get("tags", {}).items():
        if k not in ALLOWED_FMT_TAGS: fails.append(f"format tag {k}={v!r}")
    if "mp4" not in j["format"]["format_name"]: fails.append("container is not mov/mp4")
    # exiftool
    ex = subprocess.run(["exiftool", "-a", "-G1", "-s", "-ee", out], capture_output=True, text=True).stdout
    ex = "\n".join(l for l in ex.splitlines() if not l.startswith("[System]") and not l.startswith("[ExifTool]"))
    ok_line = re.compile(r"HandlerDescription\s*: (VideoHandler|SoundHandler)\s*$|Composite\]\s+Rotation\s*: 0\s*$")
    bad = [l for l in ex.splitlines() if FORBIDDEN_EXIF.search(l.split(":")[0]) and not ok_line.search(l)]
    for l in bad: fails.append("exiftool: " + " ".join(l.split()))
    for l in ex.splitlines():
        if re.search(r"(Create|Modify)Date", l) and not re.search(r": (0000:00:00 00:00:00|1904:01:01 00:00:00)\s*$", l):
            fails.append("exiftool date: " + " ".join(l.split()))
    info["exiftool_lines"] = len(ex.splitlines())
    # raw byte scan: encoder signatures, GPS patterns, and any source tag value
    blob = open(out, "rb").read()
    needles = [b"x264", b"x265", b"Lavf", b"Lavc", b"libx", b"Apple", b"\xa9xyz", b"com.apple"]
    sj = ffprobe_json(src)
    vals = set()
    for t in [sj["format"].get("tags", {})] + [s.get("tags", {}) for s in sj["streams"]] + [c.get("tags", {}) for c in sj.get("chapters", [])]:
        for k, v in t.items():
            if len(str(v)) >= 5 and k not in ("major_brand", "compatible_brands", "encoder", "handler_name"): vals.add(str(v))
    needles += [v.encode() for v in vals] + [src.split("/")[-1].rsplit(".", 1)[0].encode()]
    for n in needles:
        if n in blob: fails.append(f"raw bytes contain {n[:40]!r}")
    if re.search(rb"[+-]\d{1,3}\.\d{2,}[+-]\d{1,3}\.\d{2,}", blob): fails.append("ISO6709-like GPS string in bytes")
    return fails, info, j


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("source"); ap.add_argument("plan"); ap.add_argument("output")
    ap.add_argument("--allow-audio", action="store_true")
    ap.add_argument("--tol", type=int, default=10, help="fill tolerance in 8-bit levels (scaled x4 for 10-bit)")
    ap.add_argument("--frac-bad", type=float, default=0.005, help="allowed fraction of strict-interior pixels beyond tol")
    ap.add_argument("--margin", type=int, default=4, help="edge ring (px) excluded from the strict coverage test")
    ap.add_argument("--psnr-min", type=float, default=28.0, help="outside-box luma PSNR floor, dB")
    ap.add_argument("--psnr-guard", type=int, default=24, help="px dilation of boxes excluded from PSNR")
    ap.add_argument("--json")
    a = ap.parse_args()
    plan, praw = load_plan(a.plan)
    res = {"fails": [], "warn": []}
    F = res["fails"]

    # ---- (i) timestamps / counts
    sts, svs = src_timestamps(a.source)
    oc = av.open(a.output); ovs = oc.streams.video[0]
    otb = ovs.time_base
    ots, frames_planes = [], []
    # (ii)/(iii) streaming pass
    fmt = ovs.codec_context.pix_fmt
    W, H = ovs.codec_context.width, ovs.codec_context.height
    sh = 2 if "10" in fmt else 0
    tol = a.tol << sh
    srcit = src_raw_frames(a.source, fmt, W, H)
    nbox = ncov_fail = nbox_tot = 0
    ring_ok = ring_tot = 0
    worst = []; psnr_bad = []; psnr_min = 1e9; soft_fail = []
    n = 0; maxdev = 0; depth_hist = {}
    ypeak = (1 << (8 + sh)) - 1
    for fr in oc.decode(ovs):
        ots.append(fr.pts * otb if fr.pts is not None else None)
        sp = next(srcit, None)
        if sp is None:
            n += 1; continue
        op = frame_planes(fr)
        boxes = plan.get(n, [])
        mask = np.ones((H, W), bool)
        for (x0, y0, x1, y1, style) in boxes:
            x0, y0, x1, y1 = max(0, x0), max(0, y0), min(W, x1), min(H, y1)
            if x1 <= x0 or y1 <= y0: continue
            nbox_tot += 1
            mask[max(0, y0 - a.psnr_guard):y1 + a.psnr_guard, max(0, x0 - a.psnr_guard):x1 + a.psnr_guard] = False
            Y = op[0][y0:y1, x0:x1].astype(np.int32)
            Cx0, Cy0, Cx1, Cy1 = -(-x0 // 2), -(-y0 // 2), x1 // 2, y1 // 2  # chroma samples fully inside the box
            U, V = op[1][Cy0:Cy1, Cx0:Cx1].astype(np.int32), op[2][Cy0:Cy1, Cx0:Cx1].astype(np.int32)
            if style == "solid":
                # fill colour = per-frame median of the box interior (renderer-independent), must be flat
                m = a.margin
                inner = np.zeros(Y.shape, bool)
                if y1 - y0 > 2 * m and x1 - x0 > 2 * m: inner[m:-m, m:-m] = True
                else: inner[:] = True
                fy = int(np.median(Y[inner]))
                fu = int(np.median(U)) if U.size else 128 << sh
                fv_ = int(np.median(V)) if V.size else 128 << sh
                devY = np.abs(Y - fy)
                core_bad = int((devY[inner] > tol).sum())
                yy, xx = np.nonzero(devY > tol)
                if yy.size:
                    dd = np.minimum.reduce([xx, yy, (x1 - x0 - 1) - xx, (y1 - y0 - 1) - yy])
                    for k, c in zip(*np.unique(dd, return_counts=True)): depth_hist[int(k)] = depth_hist.get(int(k), 0) + int(c)
                devC = max(int(np.abs(U - fu).max()) if U.size else 0, int(np.abs(V - fv_).max()) if V.size else 0)
                ring = ~inner
                ring_tot += int(ring.sum()); ring_ok += int((devY[ring] <= tol).sum())
                maxdev = max(maxdev, int(devY[inner].max()))
                # fill must differ from the source in the region unless the source itself was ~fill (dark area)
                hard = int((devY[inner] > 4 * tol).sum())
                if core_bad > a.frac_bad * inner.sum() or hard or devC > 3 * tol:
                    ncov_fail += 1
                    if len(worst) < 8: worst.append(dict(frame=n, box=[x0, y0, x1, y1], core_bad_px=core_bad, chroma_dev=devC))
            else:
                a_ = laplace(op[0][y0:y1, x0:x1]); b_ = laplace(sp[0][y0:y1, x0:x1])
                if a_.size > 16 and b_.std() > 1e-3:
                    corr = 0.0 if a_.std() < 1e-3 else float(np.corrcoef(a_.ravel(), b_.ravel())[0, 1])
                    if abs(corr) > 0.3:  # weak heuristic: no correlation of fine detail with the source
                        soft_fail.append((n, round(corr, 2)))
        # (iii) outside-box luma PSNR
        if mask.any():
            d = (op[0].astype(np.float32) - sp[0].astype(np.float32))[mask]
            mse = float((d * d).mean())
            ps = 99.0 if mse < 1e-9 else 10 * math.log10(ypeak ** 2 / mse)
            psnr_min = min(psnr_min, ps)
            if ps < a.psnr_min and len(psnr_bad) < 10: psnr_bad.append((n, round(ps, 1)))
        n += 1
    extra = sum(1 for _ in srcit)
    oc.close()

    cnt_ok = (len(sts) == len(ots) == n and extra == 0)
    if not cnt_ok: F.append(f"frame count: source {len(sts)} (raw {n + extra}) vs output {len(ots)}")
    pts_diff = None
    if len(sts) == len(ots):
        bad = [(i, float(s), float(o)) for i, (s, o) in enumerate(zip(sts, ots)) if s is None or o is None or abs(s - o) > FR(1, 2000)]
        pts_diff = max((abs(float(s - o)) for s, o in zip(sts, ots) if s is not None and o is not None), default=0)
        if bad: F.append(f"timestamps differ on {len(bad)} frames, first: {bad[:3]}")
    # output (re)ordering/monotonic
    if any(b is not None and a_ is not None and b <= a_ for a_, b in zip(ots, ots[1:])): F.append("output pts not strictly increasing")
    # expected frame indexes in plan must exist
    if plan and max(plan) >= len(ots): F.append(f"plan references frame {max(plan)} >= output frame count {len(ots)}")
    if ncov_fail: F.append(f"{ncov_fail}/{nbox_tot} boxes not fully covered; worst: {worst}")
    if soft_fail: F.append(f"{len(soft_fail)} non-solid boxes still show source detail: {soft_fail[:5]}")
    if psnr_bad: F.append(f"outside-box PSNR below {a.psnr_min} dB on frames {psnr_bad} (min {psnr_min:.1f})")
    res.update(frames_src=len(sts), frames_out=len(ots), max_pts_diff_s=pts_diff, boxes=nbox_tot,
               boxes_uncovered=ncov_fail, max_core_dev=maxdev, ring_within_tol=round(ring_ok / ring_tot, 4) if ring_tot else None,
               psnr_outside_min=round(psnr_min, 1), off_tol_pixels_by_depth_from_edge=dict(sorted(depth_hist.items())))
    # ---- (iv)
    mf, info, _ = audit_metadata(a.source, a.output, a.allow_audio)
    F.extend(mf)
    # colour tags must be preserved (a changed matrix/transfer = visible colour shift)
    sv = ffprobe_json(a.source); ov = ffprobe_json(a.output)
    s0 = next(x for x in sv["streams"] if x["codec_type"] == "video" and not x["disposition"].get("attached_pic"))
    o0 = next(x for x in ov["streams"] if x["codec_type"] == "video")
    ct = {k: (s0.get(k), o0.get(k)) for k in ("color_range", "color_space", "color_transfer", "color_primaries", "pix_fmt")}
    res["colour_tags"] = ct
    # stream-level duration / audio sync sanity (warn only; last-frame duration and AAC priming move these by ~20 ms)
    def sdur(j, typ):
        s = [x for x in j["streams"] if x["codec_type"] == typ and not x.get("disposition", {}).get("attached_pic")]
        return (float(s[0].get("start_time", 0)), float(s[0].get("duration", 0))) if s else None
    for typ in ("video", "audio"):
        a_, b_ = sdur(sv, typ), sdur(ov, typ)
        if a_ and b_:
            res[f"{typ}_start_dur_src_out"] = (a_, b_)
            if abs(a_[0] - b_[0]) > 0.05 or abs(a_[1] - b_[1]) > 0.05:
                res["warn"].append(f"{typ} start/duration moved: src {a_} out {b_}")
        elif a_ and typ == "video":
            F.append("video stream missing")
    for k, (x, y) in ct.items():
        if x != y: res["warn"].append(f"{k}: source {x} -> output {y}")
    res["pass"] = not F
    print(("PASS" if res["pass"] else "FAIL"), {k: v for k, v in res.items() if k not in ("fails", "warn", "pass")})
    for f in F: print("  -", f[:300])
    for w in res["warn"]: print("  ~ warn:", w)
    if a.json: json.dump(res, open(a.json, "w"), indent=1, default=str)
    sys.exit(0 if res["pass"] else 1)


if __name__ == "__main__":
    main()
