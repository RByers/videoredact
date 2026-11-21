#!/usr/bin/env bash
# Build a self-contained, offline install bundle for an air-gapped Mac (arm64) into <dest> (e.g. a USB stick).
#
#   scripts/deploy_to_usb.sh /Volumes/STICK/videoredact-deploy
#
# Writes into <dest>:
#   videoredact-bundle.tar        code (git archive of HEAD) + vendor/{bin,exiftool,python,uv,wheels} + models/
#                                 + licenses.json + SHA256SUMS (of every file inside)
#   videoredact-bundle.tar.sha256
#   install.sh                    install.sh <target-folder>: verify, unpack, de-quarantine, offline venv, smoke test
#
# Toolchain source: $VIDEOREDACT_ROOT (default: this checkout), i.e. where scripts/install_deps.sh put vendor/ and
# models/. Excluded: samples/, work/, prototypes/ media, .venv (rebuilt offline from vendor/wheels on the target),
# download caches. Requires git (code = committed HEAD only; uncommitted changes are NOT shipped).
set -euo pipefail

[ $# -eq 1 ] || { echo "usage: $0 <dest-dir>" >&2; exit 2; }
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SRC="${VIDEOREDACT_ROOT:-$HERE}"
DEST="$1"
mkdir -p "$DEST"
DEST="$(cd "$DEST" && pwd)"

for d in vendor/bin vendor/exiftool vendor/python vendor/uv vendor/wheels models; do
  [ -e "$SRC/$d" ] || { echo "missing $SRC/$d (run scripts/install_deps.sh first)" >&2; exit 1; }
done
if [ -n "$(git -C "$HERE" status --porcelain --untracked-files=no)" ]; then
  echo "warning: uncommitted changes in $HERE are not included (bundle = HEAD $(git -C "$HERE" rev-parse --short HEAD))" >&2
fi

STAGE="$(mktemp -d "${TMPDIR:-/tmp}/vr-bundle.XXXXXX")"
trap 'rm -rf "$STAGE"' EXIT
B="$STAGE/videoredact"
mkdir -p "$B"

echo "== code (git archive HEAD)"
git -C "$HERE" archive --format=tar HEAD -- . ':(exclude)prototypes' ':(exclude)samples' ':(exclude)work' | tar -x -C "$B"
git -C "$HERE" rev-parse HEAD > "$B/BUNDLE_COMMIT"

echo "== vendor + models"
mkdir -p "$B/vendor" "$B/models"
# -P: keep symlinks as links (vendor/python has a version alias link); no xattrs / AppleDouble in the tar
for d in bin exiftool uv wheels; do cp -RP "$SRC/vendor/$d" "$B/vendor/"; done
mkdir -p "$B/vendor/python"
for p in "$SRC"/vendor/python/cpython-*; do
  if [ -L "$p" ]; then ln -s "$(basename "$(readlink "$p")")" "$B/vendor/python/$(basename "$p")"
  else cp -RP "$p" "$B/vendor/python/"; fi
done
rm -rf "$B/vendor/python/.temp" "$B/vendor/python/.lock"
cp -P "$SRC"/models/*.onnx "$B/models/"
[ -d "$SRC/models/licenses" ] && cp -RP "$SRC/models/licenses" "$B/models/" || true
find "$B" -name '__pycache__' -prune -exec rm -rf {} + ; find "$B" -name '.DS_Store' -delete

echo "== SHA256SUMS"
( cd "$B" && find . -type f ! -name SHA256SUMS | LC_ALL=C sort | xargs shasum -a 256 > SHA256SUMS )

echo "== tar"
COPYFILE_DISABLE=1 tar --no-xattrs -c -f "$DEST/videoredact-bundle.tar.part" -C "$STAGE" videoredact 2>/dev/null \
  || COPYFILE_DISABLE=1 tar -c -f "$DEST/videoredact-bundle.tar.part" -C "$STAGE" videoredact
mv "$DEST/videoredact-bundle.tar.part" "$DEST/videoredact-bundle.tar"
( cd "$DEST" && shasum -a 256 videoredact-bundle.tar > videoredact-bundle.tar.sha256 )
cp "$HERE/scripts/install_bundle.sh" "$DEST/install.sh"
chmod +x "$DEST/install.sh"
sync
du -sh "$DEST/videoredact-bundle.tar"
echo "done: $DEST  (on the target Mac: $DEST/install.sh <install-folder>)"
