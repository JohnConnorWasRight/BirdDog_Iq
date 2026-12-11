#!/bin/sh
# Install plc-bench into a local virtualenv.
# Standalone diagnostics only: no model runtime and no network call while Bird Dog is running.
# From an offline bundle, wheels/ is used and nothing is downloaded.
# Works on a Mac mini and on other Macs.
set -eu
cd "$(dirname "$0")/.."

python3 -m venv .venv
if [ -d wheels ] && [ -n "$(ls -A wheels 2>/dev/null || true)" ]; then
  echo "Offline bundle: installing plc-bench from wheels. No network."
  .venv/bin/pip install --no-index --find-links wheels .
else
  .venv/bin/pip install .
fi

echo "Bird Dog is installed."
echo "Standalone. The page runs deterministic diagnostics on this computer."
echo "Start it with: scripts/run_mac.sh"
echo "Then open the page on this computer, port 4747."
