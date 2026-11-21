# Model and binary licenses (as stated at source)

Checked 2026-11-21. Hashes are in `scripts/deps.lock`. `models/` itself is gitignored.

| Model file | Source | License stated at source | Notes |
|---|---|---|---|
| `face_detection_yunet_2023mar.onnx` | opencv/opencv_zoo @ 48b10fa, `models/face_detection_yunet` | MIT (README: "All files in this directory are licensed under MIT License") | README cites WIDER Face only as the evaluation set. Training-data terms are not stated. |
| `face_recognition_sface_2021dec.onnx` | opencv/opencv_zoo @ 48b10fa, `models/face_recognition_sface` | Apache-2.0 (directory LICENSE + README) | Training-data terms not stated at source. Used only for per-video person grouping. |
| `yolo-v9-t-640-license-plates-end2end.onnx` | ankandrew/open-image-models, release tag `assets` | MIT (repository LICENSE, Copyright 2024 ankandrew). The release page carries no separate weight license | **Concern:** training-data license is not stated, and the YOLOv9 architecture lineage is GPL-3 (WongKinYiu). Confirm with the author before any distribution (experiment P6). Internal use is low risk. |

Binaries and runtimes
- ffmpeg/ffprobe 9.1 (Martin Riedl static arm64 build): built `--enable-gpl --enable-version3` with libx264/libx265, so **GPL-3**. Fine for internal use. Source-offer obligations apply if the folder is given to third parties.
- uv 0.13.9: Apache-2.0 / MIT. Python 3.12 (python-build-standalone): PSF license.
- PyAV and opencv wheels bundle their own FFmpeg libs (LGPL). Both ship a `libavdevice` dylib, so macOS prints an Objective-C "class implemented in both" warning when av and cv2 are imported in one process. It is harmless for decode and encode, but avoid AVFoundation capture APIs.
