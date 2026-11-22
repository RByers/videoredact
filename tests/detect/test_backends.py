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
    from videoredact.common.onnx_edit import cut_outputs, list_nodes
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
    assert d.provider in ("CoreML", "CPU", "CoreML+CPU")
    import onnxruntime as ort
    if det_id == "rtmo_head" and "CoreMLExecutionProvider" in ort.get_available_providers():
        assert d.provider == "CoreML+CPU"          # the split must not silently fall back to CPU
    d.close()


def test_backend_falls_back_to_cpu(monkeypatch):
    _need("scrfd10g")
    from videoredact.detect.backends import create
    monkeypatch.setenv("VIDEOREDACT_FORCE_CPU", "1")
    d = create("scrfd10g")
    assert (d.provider, d.accel) == ("CPU", "cpu")
    rng = np.random.default_rng(0)
    out = d.detect(rng.integers(0, 255, (480, 640, 3), dtype=np.uint8), ("full", "tiles"))
    assert isinstance(out, list) and all(len(x) == 6 and isinstance(x[0], float) for x in out)


def test_fix_input_dims_and_split_match_original():
    """Static-shape SCRFD and the split RTMO (CoreML backbone + CPU tail) give the original model's outputs."""
    _need("scrfd10g")
    _need("rtmo_m")
    import onnxruntime as ort
    from videoredact.common.paths import model_path
    from videoredact.common.presets import MODELS
    from videoredact.common.onnx_edit import fix_input_dims, list_nodes, split
    cpu = ["CPUExecutionProvider"]
    rng = np.random.default_rng(0)

    raw = model_path(MODELS["scrfd10g"]["file"]).read_bytes()
    fixed = ort.InferenceSession(fix_input_dims(raw, {2: 640, 3: 640}), providers=cpu)
    assert fixed.get_inputs()[0].shape == [1, 3, 640, 640]
    x = {"input.1": rng.standard_normal((1, 3, 640, 640)).astype(np.float32)}
    for a, b in zip(ort.InferenceSession(raw, providers=cpu).run(None, x), fixed.run(None, x)):
        assert np.allclose(a, b, atol=1e-5)

    # ANE variant: the ResNet-D AveragePools' ceil_mode=1 -> 0 is exact on the static 640 input
    from videoredact.common.onnx_edit import set_int_attr
    floor, n = set_int_attr(fix_input_dims(raw, {2: 640, 3: 640}), "AveragePool", "ceil_mode", 0)
    assert n == 3
    for a, b in zip(fixed.run(None, x), ort.InferenceSession(floor, providers=cpu).run(None, x)):
        assert np.array_equal(a, b)

    raw = model_path(MODELS["rtmo_m"]["file"]).read_bytes()
    last_conv = max(i for i, n in enumerate(list_nodes(raw)) if n["op_type"] == "Conv")
    head, tail, cross = split(raw, last_conv)
    head = ort.InferenceSession(fix_input_dims(head, {0: 1}), providers=cpu)
    tail = ort.InferenceSession(tail, providers=cpu)
    full = ort.InferenceSession(raw, providers=cpu)
    img = np.full((1, 3, 640, 640), 114, np.float32)
    img[:, :, 100:600, 250:400] = rng.integers(0, 255, (1, 3, 500, 150))
    ref = full.run(None, {"input": img})
    out = tail.run(None, dict(zip(cross, head.run(cross, {"input": img}))))
    for a, b in zip(ref, out):
        assert a.shape == b.shape and np.allclose(a, b, atol=1e-3)


def test_scrfd_accel_ane_with_gpu_fallback(monkeypatch):
    """SCRFD defaults to the Neural Engine (CoreML NeuralNetwork format, whole graph in one partition) and falls back
    to the GPU (MLProgram) when that format cannot be loaded."""
    _need("scrfd10g")
    import onnxruntime as ort
    if "CoreMLExecutionProvider" not in ort.get_available_providers():
        pytest.skip("no CoreML EP")
    monkeypatch.delenv("VIDEOREDACT_SCRFD_ACCEL", raising=False)
    from videoredact.detect import scrfd
    img = np.zeros((720, 1280, 3), np.uint8)
    d = scrfd.SCRFD(lanes=2)
    assert (d.provider, d.accel, len(d.pool.sessions)) == ("CoreML", "ane", 2)
    assert d.detect(img, ("full", "tiles")) == []
    # fp16 on the ANE: face scores stay within a few thousandths of the CPU's
    from videoredact.common.paths import model_path
    from videoredact.common.presets import MODELS
    from videoredact.common.onnx_edit import fix_input_dims
    cpu = ort.InferenceSession(fix_input_dims(model_path(MODELS["scrfd10g"]["file"]).read_bytes(), {2: 640, 3: 640}),
                               providers=["CPUExecutionProvider"])
    x = {"input.1": np.random.default_rng(0).standard_normal((1, 3, 640, 640)).astype(np.float32)}
    for a, b in zip(cpu.run(None, x)[:3], d.sess.run(None, x)[:3]):
        assert np.abs(a - b).max() < 0.02
    d.close()

    real = scrfd.ort_session

    def no_ane(model, *a, coreml=None, **kw):
        if (coreml or {}).get("ModelFormat") == "NeuralNetwork":
            return (None, "") if kw.get("cpu_fallback", True) is False else real(model, "cpu")
        return real(model, *a, coreml=coreml, **kw)
    monkeypatch.setattr(scrfd, "ort_session", no_ane)
    d = scrfd.SCRFD(lanes=2)
    assert (d.provider, d.accel, len(d.pool.sessions)) == ("CoreML", "gpu", 2)
    d.close()
    monkeypatch.setenv("VIDEOREDACT_SCRFD_ACCEL", "gpu")
    monkeypatch.setattr(scrfd, "ort_session", real)
    assert scrfd.SCRFD().accel == "gpu"
