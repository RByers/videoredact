#!/usr/bin/env bash
# Idempotent, rootless, brew-free toolchain installer for videoredact (macOS arm64).
# Install root: $VIDEOREDACT_ROOT (default: repo root containing this script).
# Layout: vendor/{uv,python,bin,wheels,cache}, .venv, models/
# Every downloaded file's SHA-256 is recorded in scripts/deps.lock (trust-on-first-use) and
# verified on every later download. uv and ffmpeg are additionally verified against
# the checksums their publishers post next to the artifacts.
#
# ffmpeg source: Martin Riedl's static macOS build server (ffmpeg.martin-riedl.de). Chosen because it
# ships native arm64 builds with --enable-gpl libx264/libx265 + VideoToolbox, publishes a .sha256 per file,
# and is linked from ffmpeg.org's download page. evermeet.cx is x86_64-only (Rosetta), so rejected.
# Neither publishes GPG signatures for arm64 builds, so SHA-256 (+ codesign -v after extract) is the check.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
ROOT="${VIDEOREDACT_ROOT:-$REPO_ROOT}"
LOCK="$SCRIPT_DIR/deps.lock"
V="$ROOT/vendor"

UV_VERSION=0.13.9
PY_VERSION=3.12
FFMPEG_REL=1795207104_9.1
FFMPEG_BASE="https://ffmpeg.martin-riedl.de/download/macos/arm64/$FFMPEG_REL"
ZOO_COMMIT=48b10fa505aeb51fbd127fc60a5c660040e823b7
SCRFD_HF_COMMIT=33c1063c49c785b7652d3fd529f86fa4f149392b
EXIFTOOL_VERSION=13.64

[ "$(uname -s)-$(uname -m)" = "Darwin-arm64" ] || { echo "macOS arm64 only" >&2; exit 1; }

# Keep every cache under vendor/ so nothing lands in $HOME.
export UV_CACHE_DIR="$V/cache/uv"
export UV_PYTHON_INSTALL_DIR="$V/python"
export PIP_CACHE_DIR="$V/cache/pip"
export UV_PYTHON_PREFERENCE=only-managed UV_NO_CONFIG=1
export PIP_DISABLE_PIP_VERSION_CHECK=1
mkdir -p "$V/bin" "$V/wheels" "$V/cache/dl" "$ROOT/models" "$UV_CACHE_DIR" "$PIP_CACHE_DIR"
touch "$LOCK"

sha() { shasum -a 256 "$1" | awk '{print $1}'; }
lock_get() { awk -v n="$1" '$2==n{print $1}' "$LOCK"; }
lock_put() { echo "$2  $1  $3" >> "$LOCK"; }

# fetch NAME URL DEST [PUBLISHED_SHA]: download, verify vs lock and publisher sha, record.
fetch() {
  local name="$1" url="$2" dest="$3" pub="${4:-}" want got
  want="$(lock_get "$name")"
  if [ -f "$dest" ] && [ -n "$want" ] && [ "$(sha "$dest")" = "$want" ]; then return 0; fi
  echo "downloading $name"
  curl -fsSL --proto '=https' --tlsv1.2 -o "$dest.part" "$url"
  got="$(sha "$dest.part")"
  if [ -n "$pub" ] && [ "$got" != "$pub" ]; then rm -f "$dest.part"; echo "FATAL: $name differs from publisher sha256" >&2; exit 1; fi
  if [ -n "$want" ] && [ "$got" != "$want" ]; then rm -f "$dest.part"; echo "FATAL: $name differs from deps.lock" >&2; exit 1; fi
  mv "$dest.part" "$dest"
  [ -n "$want" ] || lock_put "$name" "$got" "$url"
}

# ---- uv ----
UV="$V/uv/uv"
if [ ! -x "$UV" ] || [ "$("$UV" --version 2>/dev/null | awk '{print $2}')" != "$UV_VERSION" ]; then
  T="$V/cache/dl/uv-$UV_VERSION.tar.gz"
  U="https://github.com/astral-sh/uv/releases/download/$UV_VERSION/uv-aarch64-apple-darwin.tar.gz"
  PUB="$(curl -fsSL --proto '=https' "$U.sha256" | awk '{print $1}')"
  fetch "uv-$UV_VERSION-aarch64-apple-darwin.tar.gz" "$U" "$T" "$PUB"
  mkdir -p "$V/uv"; tar -xzf "$T" -C "$V/uv" --strip-components=1
fi
ln -sf ../uv/uv "$V/bin/uv"

# ---- Python 3.12 (python-build-standalone; uv verifies its own embedded sha256) + venv ----
"$UV" python install "$PY_VERSION"
[ -x "$ROOT/.venv/bin/python" ] || "$UV" venv --python "$PY_VERSION" "$ROOT/.venv"
PY="$ROOT/.venv/bin/python"

# ---- Python packages ----
cd "$ROOT"
REQ="$REPO_ROOT/requirements.txt"   # the repo's pinned set (not $ROOT's, which may be another checkout)
if [ ! -f "$REQ" ]; then
  "$UV" pip compile "$SCRIPT_DIR/requirements.in" --python "$PY" --python-version "$PY_VERSION" \
     --no-header --no-annotate -o "$REQ"
fi
"$UV" pip install --python "$PY" -r "$REQ" pip
# opencv and PyAV each bundle libavdevice with the same ObjC class names; rename opencv's (see the script).
"$PY" -I "$SCRIPT_DIR/patch_cv2_objc.py"
# Offline wheel cache for: uv pip install --no-index --find-links vendor/wheels -r requirements.txt
"$PY" -m pip download -q -r "$REQ" -d "$V/wheels" --only-binary=:all:

# ---- ffmpeg / ffprobe ----
if [ ! -x "$V/bin/ffmpeg" ] || [ ! -x "$V/bin/ffprobe" ]; then
  for t in ffmpeg ffprobe; do
    PUB="$(curl -fsSL --proto '=https' "$FFMPEG_BASE/$t.zip.sha256" | awk '{print $1}')"
    fetch "$t-$FFMPEG_REL.zip" "$FFMPEG_BASE/$t.zip" "$V/cache/dl/$t-$FFMPEG_REL.zip" "$PUB"
    unzip -qo "$V/cache/dl/$t-$FFMPEG_REL.zip" -d "$V/bin"
    chmod +x "$V/bin/$t"
    xattr -dr com.apple.quarantine "$V/bin/$t" 2>/dev/null || true
    codesign -v "$V/bin/$t"
  done
fi

# ---- models ----
ZOO="https://github.com/opencv/opencv_zoo/raw/$ZOO_COMMIT/models"
fetch face_detection_yunet_2023mar.onnx "$ZOO/face_detection_yunet/face_detection_yunet_2023mar.onnx" "$ROOT/models/face_detection_yunet_2023mar.onnx"
fetch face_recognition_sface_2021dec.onnx "$ZOO/face_recognition_sface/face_recognition_sface_2021dec.onnx" "$ROOT/models/face_recognition_sface_2021dec.onnx"
fetch yolo-v9-t-640-license-plates-end2end.onnx \
  "https://github.com/ankandrew/open-image-models/releases/download/assets/yolo-v9-t-640-license-plates-end2end.onnx" \
  "$ROOT/models/yolo-v9-t-640-license-plates-end2end.onnx"

# SCRFD-10G (InsightFace buffalo_l det_10g.onnx). NON-COMMERCIAL weights (InsightFace model licence),
# accepted for this non-commercial demo. Official source is the 280 MB buffalo_l.zip GitHub release
# (deepinsight/insightface v0.7); we fetch the single identical file from the public-data/insightface
# Hugging Face mirror (pinned commit), sha256 pre-recorded in deps.lock.
SCRFD_URL="https://huggingface.co/public-data/insightface/resolve/$SCRFD_HF_COMMIT/models/buffalo_l/det_10g.onnx"
fetch scrfd_10g_bnkps_det_10g.onnx "$SCRFD_URL" "$ROOT/models/scrfd_10g_bnkps.onnx"

# RTMO-m body7 640 (Apache-2.0, OpenMMLab): zip holds <dir>/end2end.onnx; keep only the ONNX.
RTMO=rtmo-m_16xb16-600e_body7-640x640-39e78cc4_20231211
if [ "$(lock_get "$RTMO.onnx")" = "" ] || [ ! -f "$ROOT/models/$RTMO.onnx" ] || [ "$(sha "$ROOT/models/$RTMO.onnx")" != "$(lock_get "$RTMO.onnx")" ]; then
  fetch "$RTMO.zip" "https://download.openmmlab.com/mmpose/v1/projects/rtmo/onnx_sdk/$RTMO.zip" "$V/cache/dl/$RTMO.zip"
  D="$V/cache/dl/rtmo-x"; rm -rf "$D"; mkdir -p "$D"
  unzip -qo "$V/cache/dl/$RTMO.zip" '*end2end.onnx' -d "$D"
  F="$(find "$D" -name end2end.onnx | head -1)"
  [ -n "$(lock_get "$RTMO.onnx")" ] || lock_put "$RTMO.onnx" "$(sha "$F")" "extracted from $RTMO.zip"
  [ "$(sha "$F")" = "$(lock_get "$RTMO.onnx")" ] || { echo "FATAL: $RTMO.onnx differs from deps.lock" >&2; exit 1; }
  mv "$F" "$ROOT/models/$RTMO.onnx"; rm -rf "$D"
fi

# ---- exiftool (pure Perl; runs with macOS /usr/bin/perl). Verified against exiftool.org/checksums.txt ----
ET="Image-ExifTool-$EXIFTOOL_VERSION"
if [ ! -x "$V/exiftool/exiftool" ] || [ "$("$V/exiftool/exiftool" -ver 2>/dev/null)" != "$EXIFTOOL_VERSION" ]; then
  PUB="$(curl -fsSL --proto '=https' https://exiftool.org/checksums.txt | awk -v f="SHA2-256($ET.tar.gz)=" '$1==f{print $2}')"
  # exiftool.org links its release tarball to SourceForge (redirects stay HTTPS-only via --proto).
  fetch "$ET.tar.gz" "https://sourceforge.net/projects/exiftool/files/$ET.tar.gz/download" "$V/cache/dl/$ET.tar.gz" "$PUB"
  rm -rf "$V/exiftool"; mkdir -p "$V/exiftool"
  tar -xzf "$V/cache/dl/$ET.tar.gz" -C "$V/exiftool" --strip-components=1 "$ET/exiftool" "$ET/lib"
fi
printf '#!/bin/sh\nexec /usr/bin/perl "$(dirname "$0")/../exiftool/exiftool" "$@"\n' > "$V/bin/exiftool"
chmod +x "$V/bin/exiftool"

# Downloads are only needed until extracted; disk is tight.
[ "${KEEP_CACHE:-0}" = 1 ] || rm -rf "$V/cache"

echo "OK. Install root: $ROOT"
du -sh "$V" "$ROOT/.venv" "$ROOT/models"
