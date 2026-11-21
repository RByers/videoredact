#!/usr/bin/env bash
# Smoke test for the installed toolchain. Root: $VIDEOREDACT_ROOT (default repo root).
set -euo pipefail
ROOT="${VIDEOREDACT_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
SAMPLES="${SAMPLES_DIR:-/Users/rbagent/code/videoredact/samples}"
export PATH="$ROOT/vendor/bin:$PATH"
echo "== ffmpeg/ffprobe"; ffmpeg -version | head -1; ffprobe -version | head -1
echo "== encoders"; ffmpeg -hide_banner -encoders 2>/dev/null | grep -E 'libx264|libx265|videotoolbox|aac_at|libopenh264' || true
cd "$ROOT"
"$ROOT/.venv/bin/python" -I - "$ROOT" "$SAMPLES" <<'PY'
import sys, glob, os
root, samples = sys.argv[1:3]
import av, cv2, numpy, onnxruntime, fastapi, uvicorn, scipy, pytest, Vision, Quartz
for m in (av, cv2, numpy, onnxruntime, fastapi, uvicorn, scipy, pytest):
    print("import ok", m.__name__, getattr(m, "__version__", ""))
print("CSRT available:", hasattr(cv2, "TrackerCSRT_create"))
print("ORT providers:", onnxruntime.get_available_providers())
f = sorted(glob.glob(os.path.join(samples, "*")))[0]
print("sample:", os.path.basename(f))
with av.open(f) as c:
    for i, fr in enumerate(c.decode(video=0)):
        if i >= 10:
            break
    rgb = fr.to_ndarray(format="rgb24")
bgr = rgb[:, :, ::-1].copy()
h, w = bgr.shape[:2]
print("frame", w, "x", h)
det = cv2.FaceDetectorYN.create(os.path.join(root, "models/face_detection_yunet_2023mar.onnx"), "", (w, h), 0.5)
_, faces = det.detect(bgr)
print("YuNet faces:", 0 if faces is None else len(faces))
data = rgb.tobytes()
prov = Quartz.CGDataProviderCreateWithData(None, data, len(data), None)
cs = Quartz.CGColorSpaceCreateDeviceRGB()
cg = Quartz.CGImageCreate(w, h, 8, 24, w * 3, cs, Quartz.kCGBitmapByteOrderDefault, prov, None, False, Quartz.kCGRenderingIntentDefault)
req = Vision.VNDetectFaceRectanglesRequest.alloc().init()
handler = Vision.VNImageRequestHandler.alloc().initWithCGImage_options_(cg, None)
ok, err = handler.performRequests_error_([req], None)
print("Vision ok:", ok, err, "faces:", len(req.results() or []))
PY
