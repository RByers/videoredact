"""WS-RENDER: renderer (CONTRACTS.md section 8; ARCHITECTURE sections 11-13). PyAV decode ->
common.plan.materialise_all -> common.paint.paint_planes -> PyAV encode, plus the exact preview frame.

Pixel path (shared by render and preview_frame): media.paint_frame (decode -> planes -> rotation baked -> paint).
Output hygiene: new MP4, streams created before the first mux, +bitexact, +faststart, no metadata, colour tags
copied, SEI NAL units stripped, audio always re-encoded (AAC), per-frame pts and time base preserved (VFR/offset).
"""
from __future__ import annotations

import threading
import time
from fractions import Fraction
from pathlib import Path
from typing import Optional

import numpy as np

from ..common.jsonio import atomic_write_json, read_json, read_model, sha256_file, sha256_json
from ..common.log import stage_logger
from ..common.paths import JobPaths
from ..common.plan import materialise, materialise_all, motion_context
from ..common.progress import (Cancelled, CancelToken, IntegrityError, ProgressFn, StageError, StageResult,
                               null_progress)
from ..common.video import FrameReader, open_video
from ..contracts.models import AudioPlan, IndexDoc, PlanDoc, RenderMeta, Settings
from . import media

__all__ = ["render", "preview_frame", "thumb_frame", "source_frames", "write_default_thumbs", "plan_hash", "forget_preview"]

# test hook: callable(n, planes, fmt) invoked with exactly the planes handed to the encoder for frame n
_TAP = None


def plan_hash(plan: PlanDoc) -> str:
    return sha256_json(plan)


def _load_motion(job: JobPaths):
    return read_json(job.motion) if job.motion.exists() else None


def _src_bitrate(job: JobPaths) -> Optional[int]:
    try:
        for s in read_json(job.probe).get("streams", []):
            if s.get("codec_type") == "video" and s.get("bit_rate"):
                return int(s["bit_rate"])
    except Exception:  # noqa: BLE001 - probe.json is advisory
        pass
    return None


def _check_plan_matches(plan: PlanDoc, index: IndexDoc) -> None:
    v = plan.video
    if (v.width, v.height, v.n_frames) != (index.width, index.height, index.n_frames):
        raise IntegrityError(f"plan.video {v.width}x{v.height}/{v.n_frames} != index "
                             f"{index.width}x{index.height}/{index.n_frames}")


def _cached(job: JobPaths, psha: str, quality: str) -> Optional[RenderMeta]:
    try:
        meta = read_model(job.render_meta, RenderMeta)
        if (meta.plan_sha256 == psha and meta.stats.get("quality") == quality and job.render_out.exists()
                and sha256_file(job.render_out) == meta.sha256):
            return meta
    except Exception:  # noqa: BLE001
        pass
    return None


def render(job: JobPaths, settings: Settings, progress: ProgressFn = null_progress,
           cancel: CancelToken | None = None, force: bool = False) -> StageResult:
    """plan.json (+ motion.json if present) -> render/out.mp4 + render/meta.json (RenderMeta, plan_rev/plan_sha256).
    Boxes = common.plan.materialise_all(plan, motion_context(motion.json or None)) mapped with
    common.video.display_box_to_planes; paint with common.paint.paint_planes (via media.paint_frame, which is also
    what preview_frame runs). Per-frame pts + time base preserved, rotation baked, VideoToolbox H.264 (SDR) /
    HEVC Main10 (10-bit, HDR), libx264/x265 if settings.quality == "archival" (or VideoToolbox is unavailable);
    SEI stripped; no metadata; audio per plan.audio (AAC re-encode, mute ranges zeroed +-150 ms, never packet
    copy; mute seconds are relative to the first video frame). Idempotent: an up-to-date output is reused
    unless force."""
    log = stage_logger(job, "render")
    index = read_model(job.index, IndexDoc)
    plan = read_model(job.plan, PlanDoc)
    _check_plan_matches(plan, index)
    psha = plan_hash(plan)
    if not force:
        meta = _cached(job, psha, settings.quality)
        if meta is not None:
            log.info("render up to date (plan rev %s); reused", plan.rev)
            progress(1, 1, "up to date")
            return StageResult(outputs=["render/out.mp4", "render/meta.json"], stats={"reused": True})
    boxes = materialise_all(plan, motion_context(_load_motion(job)))
    job.render_dir.mkdir(parents=True, exist_ok=True)
    part = job.render_dir / "out.part.mp4"
    spec_used, fell_back = None, False
    t0 = time.monotonic()
    for use_vt in ((True, False) if settings.quality != "archival" else (False,)):
        spec = media.choose_encoder(index, settings.quality, _src_bitrate(job), use_vt)
        try:
            stats = _render_once(job, index, plan, boxes, spec, part, progress, cancel, log)
            spec_used = spec
            break
        except Cancelled:
            part.unlink(missing_ok=True)
            raise
        except (StageError, IntegrityError):
            part.unlink(missing_ok=True)
            raise
        except Exception as e:  # noqa: BLE001
            part.unlink(missing_ok=True)
            if use_vt and settings.quality != "archival":
                log.warning("VideoToolbox encode failed (%s); falling back to software", e.__class__.__name__)
                fell_back = True
                continue
            raise
    assert spec_used is not None
    part.replace(job.render_out)
    elapsed = time.monotonic() - t0
    stats.update(quality=settings.quality, vt_fallback=fell_back, encoder=spec_used.codec,
                 fps=round(index.n_frames / elapsed, 1) if elapsed else None)
    atomic_write_json(job.render_meta, RenderMeta(
        sha256=sha256_file(job.render_out), plan_rev=plan.rev, plan_sha256=psha, codec=spec_used.codec,
        frames=index.n_frames, elapsed_s=round(elapsed, 2), stats=stats))
    log.info("rendered %d frames in %.1fs (%s)", index.n_frames, elapsed, spec_used.codec)
    return StageResult(outputs=["render/out.mp4", "render/meta.json"], stats=stats)


def _render_once(job: JobPaths, index: IndexDoc, plan: PlanDoc, boxes: dict, spec: media.EncSpec, dest: Path,
                 progress: ProgressFn, cancel: CancelToken | None, log) -> dict:
    import av
    c, vs = open_video(job.source())
    tags = {k: getattr(vs.codec_context, k, None) for k in ("color_primaries", "color_trc", "colorspace",
                                                             "color_range")}
    tb = vs.time_base
    out = av.open(str(dest), "w", format="mp4", options={"movflags": "+faststart", "fflags": "+bitexact"})
    try:
        venc = out.add_stream(spec.codec, rate=Fraction(index.fps[0], max(1, index.fps[1])), options=spec.options)
        W, H = ((index.coded_height, index.coded_width) if index.rotation in (90, 270)
                else (index.coded_width, index.coded_height))
        cc = venc.codec_context
        cc.width, cc.height, cc.pix_fmt = W, H, spec.pix_fmt
        cc.time_base = tb
        venc.time_base = tb
        if spec.bit_rate:
            cc.bit_rate = spec.bit_rate
        if "265" in spec.codec or "hevc" in spec.codec:
            try:
                cc.codec_tag = "hvc1"
            except Exception:  # noqa: BLE001
                log.warning("could not set hvc1 tag")
        media.set_colour(cc, tags)
        sar = Fraction(index.sar[0], index.sar[1]) if index.sar[0] and index.sar[1] else Fraction(1)
        if index.rotation in (90, 270):
            sar = 1 / sar                           # rotating the pixels inverts their aspect ratio
        if sar != 1:
            try:
                cc.sample_aspect_ratio = sar
                venc.sample_aspect_ratio = sar
            except Exception:  # noqa: BLE001
                log.warning("could not set SAR")
        bsf = media.sei_filter(venc, spec.sei_types)
        video_start = float(index.pts[0] * Fraction(*index.time_base))
        atr: Optional[media.AudioTranscoder] = None
        audio: AudioPlan = plan.audio
        n_audio_dropped = max(0, len(c.streams.audio) - 1) if audio.mode == "keep" else len(c.streams.audio)
        if audio.mode == "keep" and c.streams.audio:
            atr = media.AudioTranscoder(str(job.source()), out, video_start, audio.mute)
        block = plan.render.block_px
        n = -1
        t_last = 0.0
        for n, fr in enumerate(c.decode(vs)):
            if cancel is not None and cancel.is_set():
                raise Cancelled()
            if n >= index.n_frames or fr.pts != index.pts[n]:
                raise IntegrityError(f"decoded frame {n} (pts {fr.pts}) does not match index.json")
            planes, fmt, full = media.paint_frame(fr, index, boxes.get(n, ()), block)
            if _TAP is not None:
                _TAP(n, planes, fmt)
            nf = media.planes_frame(planes, fmt)
            if spec.pix_fmt != fmt:
                nf = nf.reformat(format=spec.pix_fmt)
            nf.pts, nf.time_base = fr.pts, tb
            for p in venc.encode(nf):
                for q in bsf.filter(p):
                    out.mux(q)
            if atr is not None:
                t_last = float(fr.pts * tb)
                atr.pump(t_last + 0.5)
            progress(n + 1, index.n_frames, "render")
        if n + 1 != index.n_frames:
            raise IntegrityError(f"decoded {n + 1} frames, index.json has {index.n_frames}")
        for p in venc.encode(None):
            for q in bsf.filter(p):
                out.mux(q)
        for q in bsf.filter(None):
            out.mux(q)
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
        c.close()
    return {"audio": audio.mode if atr is not None else "none", "audio_streams_dropped": n_audio_dropped,
            "mute_ranges": len(audio.mute) if atr is not None else 0, "hdr_sei_stripped": index.hdr}


# ---------------------------------------------------------------------------------------------------- preview
class _PreviewCtx:
    """Per-job cache for preview_frame: open source reader + parsed plan/motion (invalidated by file stamps)."""

    def __init__(self, job: JobPaths):
        self.lock = threading.Lock()
        self.job = job
        self.stamp: tuple = ()
        self.index_stamp = None
        self.reader: Optional[FrameReader] = None
        self.index: Optional[IndexDoc] = None
        self.plan: Optional[dict] = None
        self.ctx = None

    @staticmethod
    def _st(p: Path):
        try:
            s = p.stat()
            return (s.st_mtime_ns, s.st_size)
        except FileNotFoundError:
            return None

    def refresh(self) -> None:
        j = self.job
        stamp = (self._st(j.index), self._st(j.plan), self._st(j.motion))
        if stamp == self.stamp and self.reader is not None:
            return
        if self.reader is None or stamp[0] != self.index_stamp:
            if self.reader is not None:
                self.reader.close()
            self.index = read_model(j.index, IndexDoc)
            self.reader = FrameReader(j.source(), self.index)
            self.index_stamp = stamp[0]
        self.plan = read_model(j.plan, PlanDoc).model_dump(mode="json", by_alias=True)
        self.ctx = motion_context(_load_motion(j))
        self.stamp = stamp


_PREVIEW: dict[tuple[str, str], _PreviewCtx] = {}
_PREVIEW_LOCK = threading.Lock()


def _pctx(job: JobPaths, slot: str = "view") -> _PreviewCtx:
    """The cached preview state for (job, slot). Each slot has its own decoder, so a sequential reader (thumbnails)
    is never made to re-seek by the interactive viewer and vice versa."""
    with _PREVIEW_LOCK:
        return _PREVIEW.setdefault((str(job.root), slot), _PreviewCtx(job))


def preview_frame(job: JobPaths, n: int, mode: str = "final"):
    """RGB uint8 array (display orientation) of frame n exactly as render paints it (mode "final": same
    media.paint_frame as render, so the pixels equal what is handed to the encoder) or unredacted ("source").
    Colour conversion for display honours the source matrix (preview only)."""
    if mode not in ("final", "source"):
        raise ValueError("mode must be 'final' or 'source'")
    return _preview(_pctx(job), n, mode)


def thumb_frame(job: JobPaths, n: int):
    """preview_frame(job, n, "source") on a decoder of its own: thumbnail batches ask for frames in increasing order,
    which this reader then decodes sequentially (FrameReader re-seeks only on a backward step or a long gap)."""
    return _preview(_pctx(job, "thumbs"), n, "source")


def source_frames(job: JobPaths, ns):
    """Yield (n, RGB display-space source frame) for the increasing frame numbers `ns`, exactly as
    preview_frame(job, n, "source") shows them, from one sequential decode on a reader of its own (closed after)."""
    index = read_model(job.index, IndexDoc)
    matrix = media.colour_matrix(index)
    with FrameReader(job.source(), index) as reader:
        for n in ns:
            planes, fmt, _ = media.paint_frame(reader.get(n), index, [], 0)
            yield n, media.planes_to_rgb(planes, fmt, matrix)


def write_default_thumbs(job: JobPaths, objects, progress: ProgressFn = null_progress,
                         cancel: Optional[CancelToken] = None) -> int:
    """Replace <job>/thumbs/ with every object's objects-list thumbnail (common.thumbs.default_key), in one
    sequential sweep over the frames that hold them. Returns the number written; progress (frames, of, msg)."""
    import shutil
    from ..common import thumbs as T
    by_n: dict[int, list] = {}
    for o in objects:
        k = T.default_key(o)
        by_n.setdefault(k[1], []).append(k)
    shutil.rmtree(T.thumb_dir(job), ignore_errors=True)
    ns, written = sorted(by_n), 0
    if not ns:
        return 0                                            # manual-only plan: nothing to decode
    for i, (n, img) in enumerate(source_frames(job, ns)):
        if cancel is not None and cancel.is_set():
            raise Cancelled()
        for k in by_n[n]:
            try:
                T.save_thumb(job, k, T.crop_jpeg(img, k[2]))
                written += 1
            except ValueError:
                pass                                        # off-frame box: the server reports it on request
        progress(i + 1, len(ns), "thumbnails")
    return written


def _preview(pc: _PreviewCtx, n: int, mode: str):
    with pc.lock:
        pc.refresh()
        fr = pc.reader.get(n)
        boxes = materialise(pc.plan, n, pc.ctx) if mode == "final" else []
        planes, fmt, _ = media.paint_frame(fr, pc.index, boxes, pc.plan["render"]["block_px"])
        return media.planes_to_rgb(planes, fmt, media.colour_matrix(pc.index))


def preview_planes(job: JobPaths, n: int):
    """Test helper: the painted planes of frame n (what the encoder is fed) via the preview path."""
    pc = _pctx(job)
    with pc.lock:
        pc.refresh()
        fr = pc.reader.get(n)
        return media.paint_frame(fr, pc.index, materialise(pc.plan, n, pc.ctx), pc.plan["render"]["block_px"])[:2]


def forget_preview(job: Optional[JobPaths] = None) -> None:
    """Close cached preview readers (one job, or all). Call before purging a job directory so no deleted source stays
    open (and on disk) inside the server process."""
    with _PREVIEW_LOCK:
        keys = [k for k in _PREVIEW if job is None or k[0] == str(job.root)]
        for k in keys:
            pc = _PREVIEW.pop(k, None)
            if pc is not None:
                with pc.lock:
                    if pc.reader is not None:
                        pc.reader.close()
                        pc.reader = None
