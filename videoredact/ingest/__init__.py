"""WS-RENDER: ingest stage (CONTRACTS.md section 8). Copy the source off the stick, hash, probe, index, proxy.

Order: free-space check -> resumable hashed copy to source/src.<ext> (0444) -> ffprobe (probe.json) + refusals ->
ONE PyAV decode pass that writes the frame index (pts per frame, keyframes) and the browser proxy (CFR, one proxy
frame per source frame, rotation baked, <= 1080p, short GOP, AAC audio) -> index.json -> marker source/ingest.json.
Outputs appear by atomic rename; a re-run after a crash resumes the copy (.part) and skips finished work.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import shutil
import time
from fractions import Fraction
from pathlib import Path
from typing import Optional

from ..common.jobs import load_job
from ..common.jsonio import atomic_write_json, read_json
from ..common.log import stage_logger
from ..common.paths import JobPaths
from ..common.progress import (Cancelled, CancelToken, IntegrityError, ProgressFn, StageError, StageResult,
                               UnsupportedInput, null_progress)
from ..common.video import display_size, ffprobe_json, frame_planes, planes_to_frame, rotate_planes, stream_rotation
from ..contracts.models import AudioInfo, IndexDoc, ProxyInfo, Settings

CHUNK = 8 << 20
F_NOCACHE = getattr(fcntl, "F_NOCACHE", 48)
COPY_SHARE = 0.15            # share of the progress bar given to the copy; the decode pass gets the rest

__all__ = ["ingest", "probe_refusals"]


# ------------------------------------------------------------------------------------------------ copy
def _cancel(cancel: CancelToken | None) -> None:
    if cancel is not None and cancel.is_set():
        raise Cancelled()


def _sha_file(path: Path, progress=None, cancel=None) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        try:
            fcntl.fcntl(f.fileno(), F_NOCACHE, 1)
        except OSError:
            pass
        while b := f.read(CHUNK):
            h.update(b)
            _cancel(cancel)
            if progress:
                progress(len(b))
    return h.hexdigest()


def _copy_source(src: Path, job: JobPaths, progress: ProgressFn, cancel, log) -> tuple[Path, str, int]:
    """Resumable copy with sha256 of the source stream, then an uncached re-read of the copy. Returns
    (dest, sha256, size)."""
    size = src.stat().st_size
    job.source_dir.mkdir(parents=True, exist_ok=True)
    dest = job.source_dir / f"src{src.suffix.lower() or '.bin'}"
    marker = job.source_dir / "ingest.json"
    if dest.exists() and marker.exists():
        try:
            m = read_json(marker)
            if m.get("size") == dest.stat().st_size == size and m.get("sha256"):
                log.info("source copy already present; reused")
                return dest, m["sha256"], size
        except Exception:  # noqa: BLE001
            pass
    free = shutil.disk_usage(job.root).free
    if free < 4 * size:
        raise StageError(f"not enough free space on the work disk: {free / 1e9:.1f} GB free, "
                         f"{4 * size / 1e9:.1f} GB needed (4x the source)", 2)
    for old in job.source_dir.glob("src.*"):
        if old != dest:
            old.unlink()
    part = dest.with_name(dest.name + ".part")
    if dest.exists():
        os.chmod(dest, 0o644)
        dest.unlink()
    h = hashlib.sha256()
    off = 0
    if part.exists() and 0 < part.stat().st_size <= size:
        # resume only if the partial copy is a true prefix of the source (compare while re-hashing it)
        ok = True
        with open(part, "rb") as f, open(src, "rb") as g:
            while b := f.read(CHUNK):
                _cancel(cancel)
                if g.read(len(b)) != b:
                    ok = False
                    break
                h.update(b)
                off += len(b)
        if ok:
            log.info("resuming copy at %d of %d bytes", off, size)
        else:
            log.warning("partial copy does not match the source; restarting the copy")
            h, off = hashlib.sha256(), 0
            part.unlink()
    else:
        part.unlink(missing_ok=True)
    with open(src, "rb") as fi, open(part, "ab") as fo:
        fi.seek(off)
        done = off
        while b := fi.read(CHUNK):
            h.update(b)
            fo.write(b)
            done += len(b)
            _cancel(cancel)
            progress(COPY_SHARE * 0.5 * done / max(1, size), 1.0, "copying from source")
        fo.flush()
        os.fsync(fo.fileno())
    digest = h.hexdigest()
    if part.stat().st_size != size:
        raise IntegrityError(f"copy has {part.stat().st_size} bytes, source {size}")
    got = {"n": 0}

    def tick(n):
        got["n"] += n
        progress(COPY_SHARE * (0.5 + 0.5 * got["n"] / max(1, size)), 1.0, "verifying copy")
    if _sha_file(part, tick, cancel) != digest:
        part.unlink(missing_ok=True)
        raise IntegrityError("working copy hash differs from the source read (copy corrupted); retry")
    os.replace(part, dest)
    os.chmod(dest, 0o444)
    return dest, digest, size


# ------------------------------------------------------------------------------------------------ probe
def _displaymatrix_flipped(sd: dict) -> bool:
    txt = sd.get("displaymatrix")
    if not txt:
        return False
    rows = []
    for line in str(txt).splitlines():
        if ":" in line:
            vals = line.split(":", 1)[1].split()
            if len(vals) >= 3:
                rows.append([int(v) for v in vals[:3]])
    if len(rows) < 2:
        return False
    det = rows[0][0] * rows[1][1] - rows[0][1] * rows[1][0]
    return det < 0


def probe_refusals(j: dict) -> tuple[dict, list[str]]:
    """(main video stream, warnings). Raises UnsupportedInput (exit 4) for what the pipeline cannot redact safely:
    more than one video stream, flips / non-90-degree rotation, multi-view (MV-HEVC), no video, non-420-able
    exotic layouts are converted and only warned about."""
    vids = [s for s in j.get("streams", []) if s.get("codec_type") == "video"
            and not (s.get("disposition") or {}).get("attached_pic")]
    if not vids:
        raise UnsupportedInput("no video stream")
    if len(vids) > 1:
        raise UnsupportedInput(f"{len(vids)} video streams (only single-stream files are supported)")
    v = vids[0]
    warn: list[str] = []
    for sd in v.get("side_data_list", []) or []:
        t = str(sd.get("side_data_type", ""))
        if t == "Display Matrix":
            if _displaymatrix_flipped(sd):
                raise UnsupportedInput("mirrored display matrix (flip) is not supported")
            rot = float(sd.get("rotation", 0))
            if abs(rot - 90 * round(rot / 90)) > 0.5:
                raise UnsupportedInput(f"rotation {rot} degrees is not a multiple of 90")
        if "stereo 3d" in t.lower() and str(v.get("codec_name")) == "hevc" and "view" in json.dumps(sd).lower() \
                and sd.get("view", "unspecified") not in ("unspecified", "packed"):
            raise UnsupportedInput("multi-view HEVC (MV-HEVC) is not supported")
    if "view_ids" in json.dumps(v.get("side_data_list", [])).lower():
        raise UnsupportedInput("multi-view video is not supported")
    if (v.get("field_order") or "progressive") not in ("progressive", "unknown"):
        warn.append(f"interlaced field order {v.get('field_order')}: frames are redacted as decoded (no deinterlace)")
    if int(v.get("width") or 0) % 2 or int(v.get("height") or 0) % 2:
        raise UnsupportedInput("odd coded dimensions are not supported")
    return v, warn


def _frac(s, default=Fraction(0)) -> Fraction:
    try:
        a, b = str(s).replace(":", "/").split("/")       # ffprobe prints SAR as "4:3" and rates as "30000/1001"
        return Fraction(int(a), int(b)) if int(b) and int(a) else default
    except (ValueError, ZeroDivisionError):
        return default


# ------------------------------------------------------------------------------------------------ proxy
def _proxy_dims(dw: int, dh: int) -> tuple[int, int]:
    sc = min(1.0, 1920 / max(dw, dh), 1080 / min(dw, dh))
    return max(2, int(round(dw * sc / 2)) * 2), max(2, int(round(dh * sc / 2)) * 2)


def _open_proxy_encoder(out, fps: Fraction, w: int, h: int, use_vt: bool):
    tb = 1 / fps
    if use_vt:
        br = int(min(max(0.18 * w * h * float(fps), 2e6), 40e6))
        st = out.add_stream("h264_videotoolbox", rate=fps, options={"allow_sw": "1"})
        st.codec_context.bit_rate = br
    else:
        st = out.add_stream("libx264", rate=fps, options={"preset": "veryfast", "crf": "18", "sc_threshold": "0",
                                                          "keyint_min": "12"})
    cc = st.codec_context
    cc.width, cc.height, cc.pix_fmt = w, h, "yuv420p"
    cc.gop_size, cc.max_b_frames = 12, 0
    cc.time_base = tb
    st.time_base = tb
    for k, v in (("color_primaries", 1), ("color_trc", 1), ("colorspace", 1), ("color_range", 1)):
        try:
            setattr(cc, k, v)
        except Exception:  # noqa: BLE001
            pass
    return st


def _to_proxy_frame(fr, pre_w: int, pre_h: int, rotation: int, dst_cs):
    """Decoded frame -> yuv420p proxy frame (scaled, SAR applied by the target size, rotation baked)."""
    from av.video.reformatter import Colorspace as CS
    src_cs = {1: CS.ITU709, 5: CS.ITU601, 6: CS.ITU601, 9: CS.BT2020}.get(getattr(fr, "colorspace", 0))
    kw = {"src_colorspace": src_cs} if src_cs is not None else {}
    f2 = fr.reformat(width=pre_w, height=pre_h, format="yuv420p", dst_colorspace=dst_cs, interpolation="BICUBIC", **kw)
    if not rotation:
        return f2
    planes, fmt, _ = frame_planes(f2)
    return planes_to_frame(rotate_planes(planes, rotation), fmt)


def _decode_pass(job: JobPaths, src: Path, v: dict, probe: dict, progress: ProgressFn, cancel, log) -> IndexDoc:
    import av
    from av.video.reformatter import Colorspace as CS
    from ..render.media import AudioTranscoder
    c = av.open(str(src))
    vs = c.streams.video[0]
    vs.thread_type = "AUTO"
    rot = stream_rotation(v)
    sar_f = _frac(v.get("sample_aspect_ratio"), Fraction(1)) or Fraction(1)
    sar = (sar_f.numerator, sar_f.denominator)
    cw, ch = int(v["width"]), int(v["height"])      # decoded (cropped) size, not the codec-aligned coded size
    dw, dh = display_size(cw, ch, sar, rot)
    pw, ph = _proxy_dims(dw, dh)
    pre_w, pre_h = (ph, pw) if rot in (90, 270) else (pw, ph)
    est_frames = int(v.get("nb_frames") or 0) or max(1, int(float(v.get("duration") or probe["format"].get("duration")
                                                                   or 0) * float(_frac(v.get("avg_frame_rate")) or 25)))
    # fps first from the container; corrected after the pass if the stream does not carry it
    fps = _frac(v.get("avg_frame_rate")) or _frac(v.get("r_frame_rate")) or Fraction(25)
    tb = vs.time_base
    part = job.tmp / "proxy.part.mp4"
    job.tmp.mkdir(parents=True, exist_ok=True)
    pts: list[int] = []
    keys: list[int] = []
    pix = None
    bits = 8

    def run(use_vt: bool, retry: bool = False) -> None:
        nonlocal pix, bits, fps
        part.unlink(missing_ok=True)
        pts.clear()
        keys.clear()
        if retry:
            c.seek(0)
        out = av.open(str(part), "w", format="mp4", options={"movflags": "+faststart"})
        try:
            venc = _open_proxy_encoder(out, fps, pw, ph, use_vt)
            atr = None
            vstart = None
            has_a = bool(c.streams.audio)
            for n, fr in enumerate(c.decode(vs)):
                _cancel(cancel)
                if fr.pts is None:
                    raise UnsupportedInput("video frames without timestamps are not supported")
                if n == 0:
                    pix = fr.format.name
                    bits = fr.format.components[0].bits
                    vstart = float(fr.pts * tb)
                    if has_a:
                        atr = AudioTranscoder(str(src), out, vstart, [], rebase=True)
                pts.append(int(fr.pts))
                if fr.key_frame:
                    keys.append(n)
                nf = _to_proxy_frame(fr, pre_w, pre_h, rot, CS.ITU709)
                nf.pts, nf.time_base = n, 1 / fps
                for p in venc.encode(nf):
                    out.mux(p)
                if atr is not None:
                    atr.pump(float(fr.pts * tb) + 0.5)
                if n % 4 == 0:
                    progress(COPY_SHARE + (1 - COPY_SHARE) * min(1.0, (n + 1) / est_frames), 1.0, "indexing + proxy")
            for p in venc.encode(None):
                out.mux(p)
            if atr is not None:
                atr.finish()
            out.close()
            out = None
        finally:
            if out is not None:
                try:
                    out.close()
                except Exception:  # noqa: BLE001
                    pass

    try:
        try:
            run(True)
        except (Cancelled, StageError):
            raise
        except Exception as e:  # noqa: BLE001
            log.warning("VideoToolbox proxy encode failed (%s); using libx264", e.__class__.__name__)
            run(False, retry=True)
        n_frames = len(pts)
        if n_frames == 0:
            raise UnsupportedInput("no decodable video frames")
        if len(set(pts)) != n_frames:
            raise IntegrityError("duplicate frame timestamps in the source (cannot index frames uniquely)")
        has_audio = bool(c.streams.audio)
        a = c.streams.audio[0] if has_audio else None
        ainfo = AudioInfo(present=has_audio, codec=a.codec_context.name if a else None,
                          channels=a.codec_context.channels if a else None, sample_rate=a.rate if a else None)
    finally:
        c.close()
    avg = _frac(v.get("avg_frame_rate"))
    dur = float(v.get("duration") or probe["format"].get("duration") or 0.0)
    if not avg:
        t_span = (max(pts) - min(pts)) * tb
        avg = (Fraction(n_frames - 1) / t_span).limit_denominator(1001) if n_frames > 1 and t_span > 0 else fps
    if avg != fps:        # proxy was written at the stream's nominal rate; align the index with what was written
        avg = fps
    if not dur:
        dur = n_frames / float(avg)
    os.replace(part, job.proxy)
    trc, prim = v.get("color_transfer"), v.get("color_primaries")
    hdr = trc in ("smpte2084", "arib-std-b67") or (prim == "bt2020" and bits > 8)
    return IndexDoc(
        n_frames=n_frames, time_base=(tb.numerator, tb.denominator), pts=pts, keyframes=keys,
        fps=(avg.numerator, avg.denominator), duration_s=dur, width=dw, height=dh, coded_width=cw, coded_height=ch,
        rotation=rot, sar=sar, pix_fmt=pix or str(v.get("pix_fmt")), bit_depth=int(bits),
        color={"primaries": prim, "trc": trc, "space": v.get("color_space"), "range": v.get("color_range")},
        hdr=bool(hdr), codec=str(v.get("codec_name")),
        proxy=ProxyInfo(width=pw, height=ph, fps=(avg.numerator, avg.denominator)), audio=ainfo)


# ------------------------------------------------------------------------------------------------ stage
def ingest(job: JobPaths, settings: Settings, progress: ProgressFn = null_progress,
           cancel: CancelToken | None = None) -> StageResult:
    """Reads job.json source.path. Writes source/src.<ext> (chmod 0444; refuse if free space < 4x size),
    probe.json (ffprobe), index.json (IndexDoc via one PyAV decode pass), proxy.mp4 (CFR, 1 proxy frame per
    source frame, <= 1920x1080, H.264 VideoToolbox, -g 12 -bf 0, rotation baked, audio AAC if present).
    Returns stats {"sha256": <source sha256>, "n_frames", "mpx_frames"}; the pipeline copies sha256 into job.json.
    Raises UnsupportedInput (exit 4) for flips/odd rotation, >1 video stream, MV-HEVC.
    Resumable: a partial copy continues from the .part file; a finished ingest (marker + outputs) is reused.
    Interlaced field-coded files cannot be told apart from frame pictures after decoding and are accepted
    (warning in the log); frames are redacted as decoded."""
    log = stage_logger(job, "ingest")
    doc = load_job(job)
    src_path = Path(doc.source.path)
    marker = job.source_dir / "ingest.json"
    if marker.exists() and job.index.exists() and job.proxy.exists() and job.probe.exists():
        try:
            m = read_json(marker)
            cur = next(iter(sorted(job.source_dir.glob("src.*")) or [None]))
            if cur is not None and not cur.name.endswith(".part") and m.get("size") == cur.stat().st_size:
                progress(1, 1, "already ingested")
                return StageResult(outputs=_outputs(job, cur), stats=m["stats"])
        except Exception:  # noqa: BLE001
            pass
    if not src_path.exists() and not any(job.source_dir.glob("src.*")):
        raise StageError(f"source not found: is the drive mounted? ({src_path.name})", 2)
    t0 = time.monotonic()
    if src_path.exists():
        dest, sha, size = _copy_source(src_path, job, progress, cancel, log)
    else:                                  # stick gone but a complete copy exists
        dest = next(p for p in job.source_dir.glob("src.*") if not p.name.endswith(".part"))
        sha, size = _sha_file(dest, None, cancel), dest.stat().st_size
    log.info("source copied: %d bytes, sha256 %s", size, sha)
    probe = ffprobe_json(dest)
    atomic_write_json(job.probe, probe)
    v, warns = probe_refusals(probe)
    for w in warns:
        log.warning(w)
    index = _decode_pass(job, dest, v, probe, progress, cancel, log)
    atomic_write_json(job.index, index, indent=None)
    stats = {"sha256": sha, "n_frames": index.n_frames, "mpx_frames": round(index.width * index.height / 1e6 *
                                                                           index.n_frames, 3),
             "warnings": warns, "elapsed_s": round(time.monotonic() - t0, 2)}
    atomic_write_json(marker, {"size": size, "sha256": sha, "stats": stats})
    progress(1, 1, "ingest done")
    log.info("ingest done: %d frames, proxy %dx%d", index.n_frames, index.proxy.width, index.proxy.height)
    return StageResult(outputs=_outputs(job, dest), stats=stats)


def _outputs(job: JobPaths, dest: Path) -> list[str]:
    return [str(dest.relative_to(job.root)), "probe.json", "index.json", "proxy.mp4"]
