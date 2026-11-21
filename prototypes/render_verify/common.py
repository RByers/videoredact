"""Shared helpers for the render/verify prototype (NOT production code)."""
import json, subprocess
import numpy as np

FFPROBE = "/Users/rbagent/code/videoredact/vendor/bin/ffprobe"
FFMPEG = "/Users/rbagent/code/videoredact/vendor/bin/ffmpeg"


def ffprobe_json(path, *extra):
    out = subprocess.check_output([FFPROBE, "-v", "error", "-show_format", "-show_streams",
                                   "-show_chapters", "-show_programs", "-of", "json", *extra, path])
    return json.loads(out)


def probe_rotation(path):
    """Display-matrix rotation (deg, ffmpeg convention: counter-clockwise) read with ffprobe,
    independently of PyAV."""
    j = ffprobe_json(path)
    for s in j["streams"]:
        if s["codec_type"] == "video" and not s.get("disposition", {}).get("attached_pic"):
            for sd in s.get("side_data_list", []):
                if "rotation" in sd:
                    return int(round(sd["rotation"])) % 360
            return 0
    return 0


def frame_planes(frame):
    """VideoFrame (yuv420p / yuv420p10le) -> list of 2-D numpy copies (Y, U, V)."""
    bps = 2 if "10" in frame.format.name else 1
    dt = np.uint16 if bps == 2 else np.uint8
    out = []
    for p in frame.planes:
        a = np.frombuffer(p, dtype=dt).reshape(p.height, p.line_size // bps)[:, :p.width]
        out.append(a.copy())
    return out


def planes_to_frame(planes, fmt):
    import av
    h, w = planes[0].shape
    nf = av.VideoFrame(w, h, fmt)
    bps = 2 if "10" in fmt else 1
    dt = np.uint16 if bps == 2 else np.uint8
    for p, a in zip(nf.planes, planes):
        dst = np.frombuffer(p, dtype=dt).reshape(p.height, p.line_size // bps)
        dst[:a.shape[0], :a.shape[1]] = a
    return nf


def rotate_planes(planes, rotation):
    """Rotate planes counter-clockwise by `rotation` degrees (same as ffmpeg autorotate)."""
    k = (rotation // 90) % 4
    return [np.ascontiguousarray(np.rot90(p, k)) for p in planes] if k else planes


def load_plan(path):
    """-> ({frame_idx: [(x0,y0,x1,y1,style), ...]}, raw plan)  (x1,y1 exclusive, display-oriented pixels)"""
    plan = json.load(open(path))
    by = {}
    for r in plan["regions"]:
        style = r.get("style", "solid")
        for k, b in r["frames"].items():
            by.setdefault(int(k), []).append((int(b[0]), int(b[1]), int(b[2]), int(b[3]), style))
    return by, plan
