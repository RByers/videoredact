#!/usr/bin/env bash
# Offline installer shipped next to videoredact-bundle.tar by scripts/deploy_to_usb.sh (copied as install.sh).
#
#   ./install.sh <install-folder>        e.g. ./install.sh ~/Applications/videoredact
#
# Verifies the bundle and every file in it, unpacks to <install-folder>, removes quarantine xattrs, checks the
# ffmpeg code signature (warning only), creates .venv OFFLINE from the bundled CPython + wheels (no network),
# and runs a smoke test. Re-running over an existing install replaces code/vendor/models but keeps nothing else.
set -euo pipefail

[ $# -eq 1 ] || { echo "usage: $0 <install-folder>" >&2; exit 2; }
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TAR="$HERE/videoredact-bundle.tar"
[ "$(uname -s)-$(uname -m)" = "Darwin-arm64" ] || { echo "macOS arm64 only" >&2; exit 1; }
[ -f "$TAR" ] || { echo "no $TAR" >&2; exit 1; }

echo "== verify bundle"
( cd "$HERE" && shasum -a 256 -c videoredact-bundle.tar.sha256 )

mkdir -p "$1"
DEST="$(cd "$1" && pwd)"
case "$DEST" in /|/System*|/usr*|/bin*|/sbin*) echo "refusing to install into $DEST" >&2; exit 1;; esac
if [ -e "$DEST/videoredact" ]; then rm -rf "$DEST/videoredact.old"; mv "$DEST/videoredact" "$DEST/videoredact.old"; fi

echo "== unpack to $DEST/videoredact"
tar -x -f "$TAR" -C "$DEST"
R="$DEST/videoredact"
( cd "$R" && shasum -a 256 -c --quiet SHA256SUMS ) || { echo "file checksum mismatch" >&2; exit 1; }
xattr -dr com.apple.quarantine "$R" 2>/dev/null || true
codesign -v "$R/vendor/bin/ffmpeg" 2>/dev/null && echo "ffmpeg signature ok" || echo "warning: ffmpeg not signed/verifiable (ok for ad-hoc builds)"

echo "== offline venv"
export UV_PYTHON_INSTALL_DIR="$R/vendor/python" UV_PYTHON_PREFERENCE=only-managed UV_OFFLINE=1 UV_NO_CONFIG=1
export UV_CACHE_DIR="$R/vendor/cache/uv"
UV="$R/vendor/uv/uv"
"$UV" venv -q --python 3.12 "$R/.venv"
"$UV" pip install -q --python "$R/.venv/bin/python" --no-index --find-links "$R/vendor/wheels" -r "$R/requirements.txt"
"$R/.venv/bin/python" -I "$R/scripts/patch_cv2_objc.py"
rm -rf "$R/vendor/cache"

echo "== smoke test"
SMOKE="$(mktemp -d "${TMPDIR:-/tmp}/vr-smoke.XXXXXX")"
trap 'rm -rf "$SMOKE"' EXIT
export VIDEOREDACT_ROOT="$R" VIDEOREDACT_WORK="$SMOKE/work"
"$R/bin/redact" --version
"$R/bin/redact" licenses > /dev/null && echo "licences ok"
"$R/vendor/bin/ffmpeg" -v error -f lavfi -i "testsrc2=size=320x240:rate=25" -f lavfi -i "sine=frequency=440" \
  -t 2 -c:v libx264 -pix_fmt yuv420p -c:a aac "$SMOKE/smoke.mp4"
"$R/bin/redact" run --manual "$SMOKE/smoke.mp4" > "$SMOKE/run.txt" 2>&1 || { cat "$SMOKE/run.txt"; exit 1; }
"$R/bin/redact" status
"$R/.venv/bin/python" -I -c "import onnxruntime, cv2, av; print('runtime ok', onnxruntime.__version__, cv2.__version__)"
echo "installed: $R"
echo "launch:    $R/bin/redact serve"
