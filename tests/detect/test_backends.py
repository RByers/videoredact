"""Detector adapters on empty / synthetic frames (needs models; CoreML or CPU, whatever the machine offers)."""
from __future__ import annotations

import numpy as np
import pytest

from videoredact.common.paths import model_path
from videoredact.common.presets import MODELS

pytestmark = pytest.mark.models


def _need(*ids):
    if not all(model_path(MODELS[i]["file"]).exists() for i in ids):
        pytest.skip("models not installed")


def test_onnx_cut_removes_nms():
    _need("plate_yolov9t")
    from videoredact.detect.onnx_edit import cut_outputs, list_nodes
    from videoredact.detect.plates import CUT
    raw = model_path(MODELS["plate_yolov9t"]["file"]).read_bytes()
    assert any(n["op_type"] == "NonMaxSuppression" for n in list_nodes(raw))
    cut = cut_outputs(raw, CUT)
    assert not any(n["op_type"] == "NonMaxSuppression" for n in list_nodes(cut))


@pytest.mark.parametrize("det_id,model", [("plate_yolov9t", "plate_yolov9t"), ("rtmo_head", "rtmo_m"),
                                          ("scrfd10g", "scrfd10g")])
def test_adapters_on_empty_frame(det_id, model):
    """Empty results used to crash the CoreML EP (end2end NMS / RTMO filter): must return [] now."""
    _need(model)
    from videoredact.detect.backends import create
    d = create(det_id)
    img = np.zeros((720, 1280, 3), np.uint8)
    views = ("full", "tiles")
    assert d.detect(img, views) == []
    assert d.provider in ("CoreML", "CPU", "CPU+CoreML")
    d.close()


def test_backend_falls_back_to_cpu(monkeypatch):
    _need("scrfd10g")
    from videoredact.detect.backends import create
    monkeypatch.setenv("VIDEOREDACT_FORCE_CPU", "1")
    d = create("scrfd10g")
    assert d.provider == "CPU"
    rng = np.random.default_rng(0)
    out = d.detect(rng.integers(0, 255, (480, 640, 3), dtype=np.uint8), ("full", "tiles"))
    assert isinstance(out, list) and all(len(x) == 6 and isinstance(x[0], float) for x in out)
