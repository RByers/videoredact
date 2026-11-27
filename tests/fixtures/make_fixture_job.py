#!/usr/bin/env python3
"""Build a tiny synthetic clip and a COMPLETE, schema-valid job directory with fake detections, tracks, motion,
plan and review items, so WS-SERVER / WS-WEB / WS-RENDER can work before WS-DETECT lands.

  PYTHONPATH=<repo> VIDEOREDACT_ROOT=<install root> .venv/bin/python tests/fixtures/make_fixture_job.py WORK [--render]

WORK becomes a work root (use it as VIDEOREDACT_WORK): WORK/stick/fixture_clip.mp4 (the "thumb drive" source),
WORK/jobs/j_fixture0001/..., WORK/batches/b_fixture.json. --manual instead builds j_manual0001 / b_manual: a
manual-only job (detect + motion disabled -> "skipped", no detect/ motion.json tracks.json; plan = operator
regions only, incl. a 3-keyframe motion path). Both can live in one WORK. --render also writes render/out.mp4 (painted with
common.paint, encoded with PyAV libx264), render/meta.json and a sample verify/report.json.

Scene (640x360, 30 fps, 90 frames, B-frames, AAC sine, a FIXTURE_SECRET title tag for hygiene tests):
  frames 0-59 : textured background panning +2 px/frame in x (camera pan), face A (large) moving right,
                face B (small, 20x24) moving diagonally, detected every 2nd frame and missed in 30-35.
  frame 60    : shot cut (new background, static camera). Face B continues as a new track (never linked across
                the cut), face C static. Every frame stamps n as 12 binary cells (8x8 px) at the bottom left.
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from fractions import Fraction
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from videoredact.common import presets  # noqa: E402
from videoredact.common.jobs import create_job, update_job  # noqa: E402
from videoredact.common.jsonio import atomic_write_json, sha256_file, sha256_json, write_jsonl_gz  # noqa: E402
from videoredact.common.log import audit_append, now_iso  # noqa: E402
from videoredact.common.paths import JobPaths, tool  # noqa: E402
from videoredact.contracts import dump  # noqa: E402
from videoredact.contracts.models import (AudioInfo, AudioPlan, BatchDoc, DetectMeta, DetectorMeta, IndexDoc,  # noqa: E402
                                          MotionDoc, PlanDoc, PlanObject, ProxyInfo, ReviewDoc, ReviewItem,
                                          ReviewState, Settings, TrackObject, TracksDoc, VideoRef)

W, H, FPS, N, CUT = 640, 360, 30, 90, 60
JOB_ID, BATCH_ID = "j_fixture0001", "b_fixture"
MANUAL_JOB_ID, MANUAL_BATCH_ID = "j_manual0001", "b_manual"


def face_box(name: str, n: int):
    """Ground-truth face boxes (x0, y0, x1, y1) or None."""
    if name == "A" and n < CUT:
        x = 60 + 4 * n
        return (x, 100, x + 44, 156)
    if name == "B" and 10 <= n:
        x, y = 400 + 1.5 * n, 60 + 1.0 * n
        return (x, y, x + 20, y + 24)
    if name == "C" and n >= CUT:
        return (150, 180, 190, 230)
    return None


def draw_frame(n: int, rng_bg: list[np.ndarray]) -> np.ndarray:
    bg = rng_bg[0] if n < CUT else rng_bg[1]
    img = np.roll(bg, 2 * n if n < CUT else 0, axis=1).copy()
    yy, xx = np.mgrid[0:H, 0:W]
    for name in "ABC":
        b = face_box(name, n)
        if b is None:
            continue
        cx, cy, rx, ry = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2, (b[2] - b[0]) / 2, (b[3] - b[1]) / 2
        img[((xx - cx) / rx) ** 2 + ((yy - cy) / ry) ** 2 <= 1] = (224, 172, 140)
        for ex in (cx - rx * 0.4, cx + rx * 0.4):
            img[((xx - ex) / (rx * 0.15)) ** 2 + ((yy - (cy - ry * 0.2)) / (ry * 0.1)) ** 2 <= 1] = (30, 30, 30)
        img[(abs(yy - (cy + ry * 0.45)) < max(1, ry * 0.06)) & (abs(xx - cx) < rx * 0.4)] = (120, 40, 40)
    for i in range(12):   # frame-number barcode (bit i at x = 8*i), white = 1
        img[H - 8:H, 8 * i:8 * i + 8] = 255 if (n >> i) & 1 else 0
    return img


def make_video(path: Path) -> None:
    rng = np.random.default_rng(0)
    bgs = []
    for k in range(2):
        small = rng.integers(40, 200, size=(H // 8, W // 8, 3), dtype=np.uint8)
        big = np.kron(small, np.ones((8, 8, 1), dtype=np.uint8))
        big[:, :, k] //= 2
        bgs.append(big)
    path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [tool("ffmpeg"), "-hide_banner", "-loglevel", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24",
           "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-", "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000",
           "-map", "0:v", "-map", "1:a", "-shortest", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-g", "30", "-bf", "2",
           "-c:a", "aac", "-b:a", "96k", "-metadata", "title=FIXTURE_SECRET_TITLE",
           "-metadata", "creation_time=2024-05-06T07:08:09Z", str(path)]
    p = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    for n in range(N):
        p.stdin.write(draw_frame(n, bgs).tobytes())
    p.stdin.close()
    if p.wait() != 0:
        raise RuntimeError("ffmpeg failed")


def build_index(src: Path) -> IndexDoc:
    import av
    with av.open(str(src)) as c:
        vs = c.streams.video[0]
        pts, keys, pix = [], [], None
        for i, fr in enumerate(c.decode(vs)):
            pts.append(int(fr.pts))
            if fr.key_frame:
                keys.append(i)
            pix = fr.format.name
        tb, rate = vs.time_base, Fraction(vs.average_rate)
        cc = vs.codec_context
        has_a = bool(c.streams.audio)
        a = c.streams.audio[0] if has_a else None
        return IndexDoc(n_frames=len(pts), time_base=(tb.numerator, tb.denominator), pts=pts, keyframes=keys,
                        fps=(rate.numerator, rate.denominator), duration_s=len(pts) / float(rate), width=W, height=H,
                        coded_width=cc.width, coded_height=cc.height, rotation=0, sar=(1, 1), pix_fmt=pix,
                        bit_depth=8, color={"range": "tv"}, hdr=False, codec=cc.name,
                        proxy=ProxyInfo(width=W, height=H, fps=(FPS, 1)),
                        audio=AudioInfo(present=has_a, codec=a.codec_context.name if a else None,
                                        channels=a.channels if a else None, sample_rate=a.rate if a else None))


def detections() -> dict[str, list]:
    """Fake detector output (display px). Face A every frame (score .9), B every 2nd frame (score .45, missed
    30-35), C every frame; a 0.15 candidate (possible face) at frames 40-45; head boxes every 2nd frame."""
    face, head = [], []
    for n in range(N):
        d = []
        if face_box("A", n):
            d.append([*face_box("A", n), 0.9, "face"])
        b = face_box("B", n)
        if b and n % 2 == 0 and not 30 <= n <= 35:
            d.append([*b, 0.45, "face"])
        if face_box("C", n):
            d.append([*face_box("C", n), 0.8, "face"])
        if 40 <= n <= 45:
            d.append([300.0, 250.0, 314.0, 266.0, 0.15, "face"])
        face.append({"n": n, "d": [[round(float(v), 2) if not isinstance(v, str) else v for v in x] for x in d]})
        if n % 2 == 0:
            h = []
            if face_box("A", n):
                x0, y0, x1, y1 = face_box("A", n)
                h.append([x0 - 8, y0 - 14, x1 + 8, y1 + 6, 0.7, "head"])
            head.append({"n": n, "d": h})
    return {"scrfd10g": face, "rtmo_head": head}


def tracks_from_truth() -> TracksDoc:
    def keys(name, frames, kind_every=1, score=0.9):
        out = []
        for n in frames:
            b = face_box(name, n)
            out.append([n, *[float(v) for v in b], "det" if n % kind_every == 0 else "pad", score])
        return out
    a = keys("A", range(0, CUT), 1, 0.9)
    a = [[0, *a[0][1:5], "det", 0.9]] + a[1:]
    b1 = [k for k in keys("B", range(10, CUT), 2, 0.45) if k[5] == "det" and not 30 <= k[0] <= 35]
    b1.append([CUT - 1, *[float(v) for v in face_box("B", CUT - 1)], "pad", 0.0])
    b2 = [k for k in keys("B", range(CUT, N), 2, 0.45) if k[5] == "det"] + \
         [[N - 1, *[float(v) for v in face_box("B", N - 1)], "pad", 0.0]]
    c = [[CUT, 150.0, 180.0, 190.0, 230.0, "det", 0.8], [N - 1, 150.0, 180.0, 190.0, 230.0, "det", 0.8]]
    hx = [[n, *[float(v) for v in face_box("A", n)], "det", 0.7] for n in (0, 20, 40, 58)]
    hx = [[k[0], k[1] - 8, k[2] - 14, k[3] + 8, k[4] + 6, k[5], k[6]] for k in hx]
    objs = [TrackObject(id="t1", cls="face", keys=a, max_score=0.9, n_det=60, risk=0.1),
            TrackObject(id="t2", cls="face", keys=b1, max_score=0.45, n_det=len(b1) - 1, flags=["long_gap:28-36"],
                        risk=0.6),
            TrackObject(id="t3", cls="face", keys=b2, max_score=0.45, n_det=len(b2) - 1, risk=0.4),
            TrackObject(id="t4", cls="face", keys=c, max_score=0.8, n_det=30, risk=0.1),
            TrackObject(id="t5", cls="head", keys=hx, max_score=0.7, n_det=4, risk=0.2)]
    return TracksDoc(n_frames=N, params={"fixture": True, "max_gap_s": 1.5, "pad_s": 0.5}, objects=objs)


def motion() -> MotionDoc:
    T = [(1.0, 0.0, 0.0, 0.0, 1.0, 0.0)] + [(1.0, 0.0, 2.0 if n < CUT else 0.0, 0.0, 1.0, 0.0) for n in range(1, N)]
    T[CUT] = (1.0, 0.0, 0.0, 0.0, 1.0, 0.0)
    mag = [0.0] + [2.0 if n < CUT else 0.0 for n in range(1, N)]
    mag[CUT] = 0.0
    conf = [1.0] * N
    conf[CUT] = 0.0
    return MotionDoc(n_frames=N, analysis_scale=0.25, T=T, conf=conf, mag=mag, cuts=[CUT])


def make_fixture(work: Path, render: bool = False, manual: bool = False) -> JobPaths:
    """manual=True: decision-11 manual-only job j_manual0001 (detect + motion disabled -> "skipped"; no detect/,
    motion.json or tracks.json; plan holds only operator regions incl. a keyframed motion path)."""
    work = Path(work)
    os.environ["VIDEOREDACT_WORK"] = str(work)
    src = work / "stick" / "fixture_clip.mp4"
    if not src.exists():
        make_video(src)
    job_id, batch_id = (MANUAL_JOB_ID, MANUAL_BATCH_ID) if manual else (JOB_ID, BATCH_ID)
    if (work / "jobs" / job_id).exists():
        shutil.rmtree(work / "jobs" / job_id)
    settings = Settings()
    if manual:
        settings.detect.enabled = False
        settings.motion.enabled = False
    job = create_job(src, settings, batch_id=batch_id, work=work, job_id=job_id)
    # --- ingest outputs
    job.source_dir.mkdir(exist_ok=True)
    dst = job.source_dir / "src.mp4"
    shutil.copyfile(src, dst)
    os.chmod(dst, 0o444)
    atomic_write_json(job.probe, {"fixture": True, "note": "ffprobe JSON would be here"})
    ix = build_index(dst)
    atomic_write_json(job.index, ix, indent=None)
    subprocess.run([tool("ffmpeg"), "-hide_banner", "-loglevel", "error", "-y", "-i", str(dst), "-c:v", "libx264",
                    "-pix_fmt", "yuv420p", "-g", "12", "-bf", "0", "-fps_mode", "cfr", "-r", str(FPS), "-c:a", "aac",
                    "-map_metadata", "-1", str(job.proxy)], check=True)
    outs = {"ingest": ["source/src.mp4", "index.json", "proxy.mp4", "probe.json"], "plan": ["plan.json", "review.json"]}
    if manual:
        mo = None
        objs = [
            PlanObject(id="m1", cls="region", origin="manual", label="motion path (3 keyframes)", follow="none",
                       span=(10, 80), keys=[[10, 40.0, 200.0, 100.0, 260.0, "manual", 0.0],
                                            [45, 300.0, 120.0, 380.0, 200.0, "manual", 0.0],
                                            [70, 520.0, 220.0, 580.0, 280.0, "manual", 0.0]]),
            PlanObject(id="m2", cls="region", origin="manual", style="solid", label="static OSD", follow="none",
                       span=(0, N - 1), keys=[[0, 0.0, 0.0, 120.0, 24.0, "manual", 0.0]])]
        review = ReviewDoc(items=[])
        done = ["ingest", "plan"]
        source = {"settings": sha256_json(settings)}
    else:
        mo = motion()
        atomic_write_json(job.motion, mo, indent=None)
        for k, rows in detections().items():
            write_jsonl_gz(job.detections(k), rows)
        atomic_write_json(job.detect_meta, DetectMeta(preset="balanced", n_frames=N, elapsed_s=0.0, detectors=[
            DetectorMeta(id="scrfd10g", model=presets.MODELS["scrfd10g"]["file"],
                         sha256=presets.MODELS["scrfd10g"]["sha256"], classes=["face"], provider="fixture",
                         store_threshold=0.1, apply_threshold=0.3, frames_run=N),
            DetectorMeta(id="rtmo_head", model=presets.MODELS["rtmo_m"]["file"], sha256=presets.MODELS["rtmo_m"]["sha256"],
                         classes=["head"], provider="fixture", store_threshold=0.3, apply_threshold=0.3,
                         frames_run=N // 2)]))
        tr = tracks_from_truth()
        atomic_write_json(job.tracks, tr)
        objs = [PlanObject(id=o.id, cls=o.cls, origin=o.origin, keys=o.keys, flags=o.flags, track=o.id)
                for o in tr.objects]
        # follow="scene": one operator keyframe; boxes elsewhere come from motion.json (camera pans +2 px/frame)
        objs.append(PlanObject(id="m1", cls="region", origin="manual", follow="scene", span=(0, CUT - 1),
                               label="poster (follow scene)", keys=[[5, 20.0, 20.0, 80.0, 60.0, "manual", 0.0]]))
        objs.append(PlanObject(id="m2", cls="region", origin="manual", enabled=False, style="solid",
                               label="disabled demo", span=(0, N - 1), keys=[[0, 560.0, 300.0, 620.0, 340.0, "manual", 0.0]]))
        # follow="object": tracker output stored as ordinary keys (prop), one operator correction (manual)
        objs.append(PlanObject(id="m3", cls="face", origin="follow_object", follow="object", label="tracked face C",
                               keys=[[CUT, 150.0, 180.0, 190.0, 230.0, "manual", 0.0],
                                     [75, 151.0, 181.0, 191.0, 231.0, "prop", 0.0],
                                     [N - 1, 150.0, 180.0, 190.0, 230.0, "prop", 0.0]]))
        review = ReviewDoc(items=[
            ReviewItem(id="r1", prio="P1", kind="long_gap", obj="t2", n0=28, n1=36, note="detections missing 30-35"),
            ReviewItem(id="r2", prio="P1", kind="edge", obj="t1", n0=55, n1=59),
            ReviewItem(id="r3", prio="P2", kind="candidate", n0=40, n1=45, box=(300.0, 250.0, 314.0, 266.0),
                       note="possible face 0.15"),
            ReviewItem(id="r4", prio="P3", kind="low_score", obj="t3", n0=60, n1=89)])
        done = ["ingest", "motion", "detect", "track", "plan"]
        outs.update(motion=["motion.json"], detect=["detect/meta.json", "detect/scrfd10g.jsonl.gz",
                                                    "detect/rtmo_head.jsonl.gz"], track=["tracks.json"])
        source = {"tracks": sha256_file(job.tracks), "settings": sha256_json(settings)}
    plan = PlanDoc(video=VideoRef(width=W, height=H, n_frames=N, fps=(FPS, 1)),
                   render=presets.default_render_params(settings, W, H), audio=AudioPlan(mode="keep"), objects=objs,
                   source=source)
    atomic_write_json(job.plan, plan)
    atomic_write_json(job.review, review)
    atomic_write_json(job.review_state, ReviewState())
    if render:
        _render(job, plan, mo, ix)
        done += ["render", "verify"]
        outs.update(render=["render/out.mp4", "render/meta.json"], verify=["verify/report.json"])

    def mark(d):
        d.source.sha256 = sha256_file(src)
        for s in done:
            st = d.stages[s]
            st.state, st.started, st.finished, st.fraction, st.elapsed_s = "done", now_iso(), now_iso(), 1.0, 0.1
            st.outputs = {o: sha256_file(job.root / o) for o in outs[s]}
    update_job(job, mark, verify_pass=True)
    for s in done:
        job.log(s).write_text(f"{now_iso()} INFO fixture: {s} done\n")
        audit_append(job, "worker", f"{s}.done", {"fixture": True})
    atomic_write_json(work / "batches" / f"{batch_id}.json", BatchDoc(
        id=batch_id, name="Manual-only fixture" if manual else "Fixture batch", created=now_iso(), settings=settings,
        jobs=[job_id], state="done", started=now_iso(), finished=now_iso()))
    return job


def _render(job: JobPaths, plan: PlanDoc, mo, ix: IndexDoc) -> None:
    """Minimal fixture renderer (NOT the product renderer): decode -> common.paint -> libx264, no audio."""
    import av
    from videoredact.common.paint import paint_planes
    from videoredact.common.plan import materialise_all, motion_context
    from videoredact.common.video import frame_planes, planes_to_frame
    from videoredact.contracts.models import RenderMeta, VerifyCheck, VerifyReport
    boxes = materialise_all(plan, motion_context(mo))
    job.render_dir.mkdir(exist_ok=True)
    with av.open(str(job.source())) as inp, av.open(str(job.render_out), "w", format="mp4") as out:
        vs = inp.streams.video[0]
        st = out.add_stream("libx264", rate=FPS, options={"crf": "18", "x264-params": "no-info=1"})
        st.width, st.height, st.pix_fmt = W, H, "yuv420p"
        st.codec_context.time_base = vs.time_base
        for n, fr in enumerate(inp.decode(vs)):
            planes, fmt, full = frame_planes(fr)
            paint_planes(planes, [(b[0], b[1], b[2], b[3], b[4]) for b in boxes.get(n, [])], plan.render.block_px)
            nf = planes_to_frame(planes, fmt)
            nf.pts, nf.time_base = fr.pts, fr.time_base
            for p in st.encode(nf):
                out.mux(p)
        for p in st.encode(None):
            out.mux(p)
    psha = sha256_json(plan)
    rsha = sha256_file(job.render_out)
    atomic_write_json(job.render_meta, RenderMeta(sha256=rsha, plan_rev=plan.rev, plan_sha256=psha, codec="libx264",
                                                  frames=ix.n_frames, elapsed_s=0.0, stats={"fixture": True}))
    atomic_write_json(job.verify_report, VerifyReport(
        status="pass", created=now_iso(), render_sha256=rsha, plan_rev=plan.rev, plan_sha256=psha,
        validator={"model": "yunet", "threshold": 0.2, "independent": True, "fixture": True},
        checks=[VerifyCheck(id=c, status="pass", detail="fixture (not actually checked)")
                for c in ("frames", "pts", "coverage", "pixelate", "fidelity", "container", "metadata", "bytescan",
                          "audio", "redetect")]))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("work")
    ap.add_argument("--render", action="store_true")
    ap.add_argument("--manual", action="store_true", help="manual-only job (no detections, no motion data)")
    a = ap.parse_args()
    job = make_fixture(Path(a.work), a.render, a.manual)
    print(job.root)
    return 0


if __name__ == "__main__":
    sys.exit(main())
