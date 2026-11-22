"""Injectable registry of every callable the pipeline/server takes from other workstreams: the eight stage
functions plus the interactive helpers. Default = the real implementation, imported lazily (so a stub that still
raises NotImplementedError never breaks import). Tests (and VIDEOREDACT_STAGE_PLUGIN=<module>, whose register(reg)
is called once in every process) can override any name."""
from __future__ import annotations

import contextlib
import importlib
import os
import sys
import threading
from typing import Any, Callable, Iterator

from ..common.jobs import STAGE_FUNCS

DEFAULTS: dict[str, str] = {
    **STAGE_FUNCS,
    "preview_frame": "videoredact.render:preview_frame",
    "thumb_frame": "videoredact.render:thumb_frame",
    "follow_object": "videoredact.track:follow_object",
    "hygiene_audit": "videoredact.export:hygiene_audit",
    "calibrate": "videoredact.bench:calibrate",
}
_overrides: dict[str, Callable[..., Any]] = {}
_lock = threading.Lock()
_plugin_loaded = False


def _load_plugin() -> None:
    global _plugin_loaded
    if _plugin_loaded:
        return
    _plugin_loaded = True
    mod = os.environ.get("VIDEOREDACT_STAGE_PLUGIN")
    if mod:
        importlib.import_module(mod).register(sys.modules[__name__])


def get(name: str) -> Callable[..., Any]:
    """The callable for a stage / helper name (override first, else the real implementation)."""
    _load_plugin()
    with _lock:
        fn = _overrides.get(name)
    if fn is not None:
        return fn
    mod, attr = DEFAULTS[name].split(":")
    return getattr(importlib.import_module(mod), attr)


def set_override(name: str, fn: Callable[..., Any]) -> None:
    if name not in DEFAULTS:
        raise KeyError(name)
    with _lock:
        _overrides[name] = fn


def clear_overrides() -> None:
    with _lock:
        _overrides.clear()


@contextlib.contextmanager
def override(**fns: Callable[..., Any]) -> Iterator[None]:
    """with registry.override(detect=fake_detect, ...): ... (restores the previous overrides on exit)."""
    for k in fns:
        if k not in DEFAULTS:
            raise KeyError(k)
    with _lock:
        old = dict(_overrides)
        _overrides.update(fns)
    try:
        yield
    finally:
        with _lock:
            _overrides.clear()
            _overrides.update(old)
