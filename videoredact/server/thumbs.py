"""Object thumbnails, batched. A thumbnail is a crop of one source frame, and a random source frame is expensive
(seek to the keyframe before it and decode forward: ~1.5 s on 4K VP9 with 100-frame GOPs), while the next frame of
a sequential decode is cheap (~35 ms). So thumbnails are never decoded one request at a time: every request joins a
per-job queue, and one worker thread per job decodes the queued frames in increasing frame order (an elevator
sweep) on a decoder of its own (registry "thumb_frame"), cropping every thumbnail wanted from each frame it visits.
Opening a job's review (or its first thumbnail request) queues the default thumbnail of every plan object, so one
sweep fills the whole objects list. Results are keyed by (object, frame, box) - an edited box is a new key, never
stale - and kept in memory and in <job>/thumbs/ (so reopening a job decodes nothing; purge removes them)."""
from __future__ import annotations

import asyncio
import hashlib
import os
import threading
from typing import Optional

import cv2
import numpy as np

from ..common.paths import JobPaths
from ..common.progress import StageError
from ..pipeline import registry
from .core import ApiError

Key = tuple                      # (oid, n, (x0, y0, x1, y1))
MAX_SIDE = 128
WAIT_S = 600.0                   # a sweep over a long video can take minutes; the request just waits for its turn
MAX_CACHED = 20000


def thumb_key(oid: str, n: int, box) -> Key:
    return (oid, int(n), tuple(round(float(v), 2) for v in box[:4]))


def _resize(img: np.ndarray) -> np.ndarray:
    h0, w0 = img.shape[:2]
    if max(h0, w0) <= MAX_SIDE:
        return img
    s = MAX_SIDE / max(h0, w0)
    return cv2.resize(img, (max(1, round(w0 * s)), max(1, round(h0 * s))), interpolation=cv2.INTER_AREA)


def crop_jpeg(img: np.ndarray, box) -> bytes:
    """JPEG of the object box plus a 30 % margin, longest side <= 128. ApiError 404 if the box is off-frame."""
    H, W = img.shape[:2]
    x0, y0, x1, y1 = box[:4]
    mx, my = max(4.0, 0.3 * (x1 - x0)), max(4.0, 0.3 * (y1 - y0))
    a, b = max(0, int(x0 - mx)), max(0, int(y0 - my))
    c, d = min(W, int(x1 + mx) + 1), min(H, int(y1 + my) + 1)
    if c - a < 2 or d - b < 2:
        raise ApiError(404, "empty_crop", "object box outside the frame")
    out = _resize(img[b:d, a:c])
    ok, buf = cv2.imencode(".jpg", cv2.cvtColor(np.ascontiguousarray(out), cv2.COLOR_RGB2BGR),
                           [cv2.IMWRITE_JPEG_QUALITY, 80])
    if not ok:
        raise ApiError(500, "encode_failed", "jpeg")
    return buf.tobytes()


def _frame_error(e: Exception) -> ApiError:
    if isinstance(e, ApiError):
        return e
    if isinstance(e, NotImplementedError):
        return ApiError(501, "not_implemented", str(e))
    if isinstance(e, StageError):
        return ApiError(409, "preview_failed", str(e))
    if isinstance(e, (FileNotFoundError, IndexError)):
        return ApiError(404, "not_available", str(e))
    return ApiError(500, "thumb_failed", f"{e.__class__.__name__}: {e}")


class JobThumbs:
    def __init__(self, job: JobPaths):
        self.job = job
        self.cond = threading.Condition()
        self.done: dict[Key, object] = {}                  # key -> jpeg bytes | ApiError
        self.pending: dict[int, dict[Key, tuple]] = {}     # frame -> {key: box}
        self.waiters: dict[Key, list[tuple[asyncio.AbstractEventLoop, asyncio.Future]]] = {}
        self.worker: Optional[threading.Thread] = None
        self.pos = -1                                      # last frame decoded (the sweep continues upward from it)
        self.prefetched_for: object = None                 # the plan object whose thumbnails were queued
        self.closed = False

    # -------------------------------------------------------------------------------------------- requests
    def _file(self, key: Key):
        return self.job.root / "thumbs" / (hashlib.sha1(repr(key).encode()).hexdigest()[:24] + ".jpg")

    def _queue(self, key: Key) -> None:
        if key in self.done:
            return
        try:
            self.done[key] = self._file(key).read_bytes()
        except OSError:
            self.pending.setdefault(key[1], {})[key] = key[2]

    def _save(self, key: Key, data: bytes) -> None:
        f = self._file(key)
        try:
            f.parent.mkdir(exist_ok=True)
            tmp = f.with_name(f"{f.stem}.{threading.get_ident()}.part")
            tmp.write_bytes(data)
            os.replace(tmp, f)
        except OSError:
            pass                                           # the disk copy is only a cache

    def prefetch(self, plan, keys) -> None:
        """Queue `keys` once per plan document (a changed plan is a new object from pipeline.docs)."""
        with self.cond:
            if self.prefetched_for is plan:
                return
            self.prefetched_for = plan
            self.done = {k: v for k, v in self.done.items() if isinstance(v, bytes)}    # retry failures
            if len(self.done) > MAX_CACHED:
                self.done.clear()
            for k in keys:
                self._queue(k)
            self._start()

    async def get(self, key: Key, timeout: float = WAIT_S) -> bytes:
        """The thumbnail's JPEG once the sweep reaches it. Waits on the event loop, not on a server thread, so
        requests the browser abandoned (a re-rendered list) cost nothing while they wait."""
        loop = asyncio.get_running_loop()
        fut = None
        with self.cond:
            if key in self.done:
                v = self.done[key]
            elif self.closed:
                v = None
            else:
                self._queue(key)
                fut = loop.create_future()
                self.waiters.setdefault(key, []).append((loop, fut))
                self._start()
        if fut is not None:
            try:
                v = await asyncio.wait_for(fut, timeout)
            except asyncio.TimeoutError:
                raise ApiError(503, "thumb_timeout", "thumbnail not ready yet")
        if v is None:
            raise ApiError(404, "not_available", "job is gone")
        if isinstance(v, ApiError):
            raise v
        return v

    def _wake(self, results: dict) -> None:
        """Resolve the futures of `results`' keys (call with self.cond held)."""
        for k, v in results.items():
            for loop, fut in self.waiters.pop(k, ()):
                loop.call_soon_threadsafe(_resolve, fut, v)

    # -------------------------------------------------------------------------------------------- worker
    def _start(self) -> None:
        if self.pending and self.worker is None and not self.closed:
            self.worker = threading.Thread(target=self._run, name=f"thumbs-{self.job.id}", daemon=True)
            self.worker.start()

    def _next(self) -> Optional[tuple[int, dict[Key, tuple]]]:
        with self.cond:
            if self.closed or not self.pending:
                self.worker = None
                self.cond.notify_all()
                return None
            ahead = [n for n in self.pending if n > self.pos]
            n = min(ahead) if ahead else min(self.pending)
            return n, self.pending.pop(n)

    def _run(self) -> None:
        frame = registry.get("thumb_frame")
        while (nxt := self._next()) is not None:
            n, want = nxt
            out: dict[Key, object] = {}
            try:
                img = frame(self.job, n)
            except Exception as e:  # noqa: BLE001 - reported to every request waiting on this frame
                err = _frame_error(e)
                out = {k: err for k in want}
            else:
                for k, box in want.items():
                    try:
                        out[k] = crop_jpeg(img, box)
                    except ApiError as e:
                        out[k] = e
                    else:
                        self._save(k, out[k])
            with self.cond:
                self.done.update(out)
                self.pos = n
                self._wake(out)
                self.cond.notify_all()

    def close(self) -> None:
        with self.cond:
            self.closed = True
            self.pending.clear()
            self._wake({k: None for k in list(self.waiters)})
            self.cond.notify_all()
            w = self.worker
        if w is not None and w is not threading.current_thread():
            w.join()


def _resolve(fut: asyncio.Future, v) -> None:
    if not fut.done():                                     # the request may have been cancelled meanwhile
        fut.set_result(v)


_JOBS: dict[str, JobThumbs] = {}
_LOCK = threading.Lock()


def for_job(job: JobPaths) -> JobThumbs:
    with _LOCK:
        jt = _JOBS.get(str(job.root))
        if jt is None or jt.closed:
            jt = _JOBS[str(job.root)] = JobThumbs(job)
        return jt


def forget(job: Optional[JobPaths] = None) -> None:
    """Stop the thumbnail worker(s) and drop cached thumbnails (one job, or all) - before purging a job."""
    with _LOCK:
        keys = [str(job.root)] if job is not None else list(_JOBS)
        gone = [_JOBS.pop(k) for k in keys if k in _JOBS]
    for jt in gone:
        jt.close()
