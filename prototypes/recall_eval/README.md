# Face/head recall evaluation (throwaway prototype)

Quantitative follow-up to `prototypes/detect_track/` behind `docs/research/proto-recall.md`.
Not production code: hard-coded paths, no tests. Reuses `../detect_track/common.py` (tiling, YuNet model path,
video decoding) and its 44-frame review set.

Everything large lives in the gitignored scratch dir `/Users/rbagent/code/videoredact/work/proto-recall/`
(`RECALL_WORK` overrides): `data/` WIDER FACE val, `models/` downloaded ONNX, `dets/` cached detections,
`frames/`, `sheets/`. Never commit any of it. WIDER FACE is CC BY-NC-ND 4.0 (evaluation only, not redistributed).

## Setup (once)
```sh
W=/Users/rbagent/code/videoredact/work/proto-recall; mkdir -p $W/dl $W/data $W/models/scrfd $W/models/openmmlab
HF=https://huggingface.co/datasets/CUHK-CSE/wider_face/resolve/main/data
curl -L -o $W/dl/WIDER_val.zip $HF/WIDER_val.zip        # sha256 f9efbd09...a58a17a (362 MB)
curl -L -o $W/dl/wider_face_split.zip $HF/wider_face_split.zip
curl -L -o $W/dl/eval_tools.zip http://shuoyang1213.me/WIDERFACE/support/eval_script/eval_tools.zip
cd $W/data && unzip -q ../dl/WIDER_val.zip && unzip -q ../dl/wider_face_split.zip \
  && unzip -q -j ../dl/eval_tools.zip '*ground_truth/*.mat' -d gt_mat
# person / pose models (Apache-2.0, OpenMMLab; unzip, keep end2end.onnx renamed to <zip name>.onnx)
#   https://download.openmmlab.com/mmpose/v1/projects/rtmo/onnx_sdk/rtmo-m_16xb16-600e_body7-640x640-39e78cc4_20231211.zip
#   https://download.openmmlab.com/mmpose/v1/projects/rtmposev1/onnx_sdk/yolox_m_8xb8-300e_humanart-c2c7a14a.zip
#   https://download.openmmlab.com/mmpose/v1/projects/rtmposev1/onnx_sdk/rtmpose-m_simcc-body7_pt-body7_420e-256x192-e48f03d0_20230504.zip
# reference only, NON-COMMERCIAL InsightFace weights -> $W/models/scrfd/
#   https://huggingface.co/public-data/insightface/resolve/main/models/buffalo_l/det_10g.onnx   (SCRFD-10G-KPS)
#   https://huggingface.co/immich-app/scrfd_34g_gnkps/resolve/main/detection/model.onnx  -> scrfd_34g_gnkps.onnx
swiftc -O vision_cli.swift -o $W/vision_cli
```
No new Python packages are needed (numpy, scipy, OpenCV, onnxruntime, pyobjc already in the venv).

## Run
```sh
PY=/Users/rbagent/code/videoredact/.venv/bin/python
$PY run_wider.py yunet_tiles          # one candidate over the fixed 500-image subset (seed 0) -> dets/<cand>.json
#   yunet_{full,tiles,up2,multi} scrfd10_{full,tiles,multi} scrfd34_{full,tiles} rtmo_{full,tiles}
#   yolox_{full,tiles} vision
$PY score.py table                    # recall by face-height bucket / easy-med-hard, masked area (all CONFIGS)
$PY score.py table Ym "yunet_multi:face@0.4|rtmo_tiles:head@0.5"   # ad-hoc unions
$PY score.py sweep yunet_multi        # threshold sweep;  `dilate` / `cover` = sensitivity to those choices
$PY project_frames.py extract         # 44 project frames -> frames/*.png
$PY project_frames.py pyobjc_vs_swift # Vision binding check (same pixels)
$PY project_frames.py detect yunet_multi rtmo_tiles yolox_tiles vision
$PY project_frames.py sheets          # grey = old union, colours = new ensemble terms -> sheets/*.jpg
$PY bench.py mixkit_4437.mp4 15       # 1080p throughput, CoreML EP vs CPU (run alone)
```

Files: `wider.py` (GT loader, subset, redaction match: GT centre covered and >= 70% of GT area inside the union
of dilated boxes), `detectors.py` (YuNet raw/tiled, SCRFD decode, YOLOX person, RTMPose top-down, RTMO,
keypoints -> head box), `vision_cli.swift` (Vision faces rev 3, human rectangles upper/full, body-pose head
joints), `score.py` (union configs + tables), `project_frames.py`, `bench.py`.

Status: `yolox_tiles` was dropped (2.2 s/img on CPU, killed half-way); everything else in the list ran on 500 images.
`misses.py <config> [min_px]` renders a chip sheet of residual misses.

Known issues: ORT CoreML EP fails on the YOLOX end2end NMS and on RTMPose's dynamic batch (both run on CPU,
RTMPose can use CoreML with batch 1). No cross-tile NMS on purpose (union is what gets drawn).
