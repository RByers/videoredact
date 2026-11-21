#!/bin/sh
# One command: ./run.sh SRC_VIDEO [OUTDIR] [PORT] [--objects N --max-seconds S --gop G]
# Builds proxy+fake tracks (if OUTDIR missing) then serves on 127.0.0.1 only.
set -e
ROOT="${VIDEOREDACT_ROOT:-/Users/rbagent/code/videoredact}"; PY="$ROOT/.venv/bin/python"; HERE="$(cd "$(dirname "$0")" && pwd)"
SRC="$1"; OUT="${2:-$ROOT/work/proto-ui/demo}"; PORT="${3:-8701}"; [ $# -ge 3 ] && shift 3 || shift $#
[ -f "$OUT/proxy.mp4" ] || "$PY" "$HERE/make_proxy.py" "$SRC" "$OUT" "$@"
echo "open http://127.0.0.1:$PORT/   (add ?selftest=1[&perf=1&tag=name] for the accuracy self-test)"
exec "$PY" "$HERE/server.py" "$OUT" --port "$PORT"
