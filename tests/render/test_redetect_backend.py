"""Validator backends: YuNet on the CoreML EP (static shapes, batched tiles, OpenCV-identical post-processing) must
give the same detections as cv2.FaceDetectorYN on the CPU, and any CoreML problem must fall back to cv2."""
from __future__ import annotations

import numpy as np
import pytest

from videoredact.common.paths import install_root, model_path
from videoredact.verify import redetect

MODEL = model_path("face_detection_yunet_2023mar.onnx")
SAMPLES = [install_root() / "samples" / n for n in ("crowd_tessa_demo_720p.webm", "bodycam_lapd_1080p.webm",
                                                    "portrait_krakow_protest_608x1080.webm")]
pytestmark = pytest.mark.skipif(not MODEL.exists(), reason="YuNet model not available")


def _coreml() -> bool:
    try:
        import onnxruntime as ort
        return "CoreMLExecutionProvider" in ort.get_available_providers()
    except ImportError:
        return False


def _frames(path, k: int, step: int = 45) -> list[np.ndarray]:
    import av
    out = []
    with av.open(str(path)) as c:
        for i, fr in enumerate(c.decode(video=0)):
            if i % step == 0:
                out.append(fr.to_ndarray(format="bgr24"))
            if len(out) == k:
                break
    return out


def _same(a: list, b: list) -> None:
    assert len(a) == len(b), (a, b)
    for x, y in zip(sorted(a), sorted(b)):
        assert max(abs(u - v) for u, v in zip(x, y)) < 0.01, (x, y)


@pytest.mark.skipif(not _coreml(), reason="CoreML EP not available")
@pytest.mark.parametrize("sample", SAMPLES, ids=lambda p: p.stem)
def test_coreml_matches_cv2_on_real_frames(sample):
    if not sample.exists():
        pytest.skip("sample clip not available")
    ml = redetect.YuNet(MODEL, 0.2, 2)
    cpu = redetect.YuNet(MODEL, 0.2, 2, provider="cpu")
    assert ml.backend == "CoreML" and cpu.backend == "CPU (cv2)"
    found = 0
    for n, bgr in enumerate(_frames(sample, 6)):          # n even -> full frame + batched tiles
        a, b = ml.detect(bgr, n), cpu.detect(bgr, n)
        _same(a, b)
        found += len(a)
    assert ml.backend == "CoreML" and found > 0


def test_force_cpu_uses_cv2(monkeypatch):
    monkeypatch.setenv("VIDEOREDACT_FORCE_CPU", "1")
    assert redetect.YuNet(MODEL).backend == "CPU (cv2)"


def test_coreml_failure_falls_back_to_cv2():
    bgr = np.full((720, 1280, 3), 128, np.uint8)
    ref = redetect.YuNet(MODEL, provider="cpu").detect(bgr, 0)
    yn = redetect.YuNet(MODEL)

    class Broken:
        def run(self, imgs):
            raise RuntimeError("simulated CoreML failure")
    yn._ort = Broken()
    yn.backend = "CoreML"
    assert yn.detect(bgr, 0) == ref and yn.backend == "CPU (cv2)"


@pytest.mark.skipif(not _coreml(), reason="CoreML EP not available")
def test_coreml_session_cross_check_rejects_mismatch(monkeypatch):
    monkeypatch.setattr(redetect, "CHECK_TOL", -1.0)       # every CoreML/CPU comparison "fails"
    bgr = np.full((480, 640, 3), 90, np.uint8)
    yn = redetect.YuNet(MODEL)
    yn.detect(bgr, 1)
    assert yn.backend == "CPU (cv2)"
