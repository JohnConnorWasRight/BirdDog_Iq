#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
if [ ! -x .venv/bin/bench ]; then
  echo "Run scripts/install_linux.sh first." >&2
  exit 1
fi
exec .venv/bin/bench --host 127.0.0.1 --port 4747
