#!/bin/sh
# Build a folder you can copy to an air-gapped computer on a USB stick.
# Run this on a machine that matches that computer (a Mac for a Mac mini,
# Linux for a Linux box) while it still has internet. Wheels are specific
# to the operating system and CPU.
set -eu
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
OUT="$ROOT/dist/plc-bench-offline"
rm -rf "$OUT"
mkdir -p "$OUT/wheels"
tar -C "$ROOT" \
  --exclude .venv \
  --exclude dist \
  --exclude data \
  --exclude .git \
  --exclude __pycache__ \
  --exclude '*.egg-info' \
  --exclude wheels \
  -cf - . | tar -C "$OUT" -xf -
python3 -m pip download "$ROOT" \
  "pylogix>=1.0" \
  "python-snap7>=3.2" \
  "asyncua>=1.1" \
  "pymodbus>=3.6" \
  "fastmcp>=2.0" \
  "acd-tools>=0.1" \
  -d "$OUT/wheels"
tar -C "$ROOT/dist" -czf "$ROOT/dist/plc-bench-offline.tar.gz" plc-bench-offline
echo "Wrote $ROOT/dist/plc-bench-offline.tar.gz"
echo "Standalone bundle. No model runtime. Copy it to the air-gapped machine and run scripts/install_mac.sh or scripts/install_linux.sh"
