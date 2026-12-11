#!/bin/sh
# Install plc-bench into a local virtualenv and prepare a local Ollama model.
# From an offline bundle, wheels/ is used and nothing is downloaded.
set -eu
cd "$(dirname "$0")/.."

python3 -m venv .venv
if [ -d wheels ] && [ -n "$(ls -A wheels 2>/dev/null || true)" ]; then
  OFFLINE=1
  .venv/bin/pip install --no-index --find-links wheels .
else
  OFFLINE=0
  .venv/bin/pip install .
fi

echo "Bird Dog is installed."
echo "Start it with: scripts/run_linux.sh"
echo "Then open http://127.0.0.1:4747"

if [ "${PLC_BENCH_SKIP_OLLAMA:-}" = "1" ]; then
  echo "Skipping Ollama setup (PLC_BENCH_SKIP_OLLAMA=1)."
  exit 0
fi

MODEL="${OLLAMA_MODEL:-qwen2.5-coder:7b}"

if ! command -v ollama >/dev/null 2>&1; then
  echo "Ollama is not installed. The agent needs it on this computer for local tool-calling."
  if [ "$OFFLINE" = "1" ]; then
    echo "This copy was built for an air-gapped machine, so Ollama was not downloaded."
    echo "Install Ollama from a USB copy of https://ollama.com/download/linux"
    echo "Then, while that machine still had a network, the model should already have been pulled:"
    echo "  ollama pull ${MODEL}"
    exit 0
  fi
  install_ollama=0
  if [ "${PLC_BENCH_INSTALL_OLLAMA:-}" = "1" ]; then
    install_ollama=1
  elif [ -t 0 ]; then
    printf "Install Ollama now with the official installer? [y/N] "
    read -r answer || answer=""
    case "$answer" in
      y|Y|yes|YES) install_ollama=1 ;;
    esac
  fi
  if [ "$install_ollama" = "1" ]; then
    curl -fsSL https://ollama.com/install.sh | sh
  else
    echo "Install Ollama from https://ollama.com/download/linux"
    echo "Then run: ollama pull ${MODEL}"
    echo "Or re-run this script with PLC_BENCH_INSTALL_OLLAMA=1"
    exit 0
  fi
fi

if ! command -v ollama >/dev/null 2>&1; then
  echo "Ollama is still not on PATH. Install it, then run: ollama pull ${MODEL}"
  exit 0
fi

if [ "$OFFLINE" = "1" ]; then
  echo "Offline bundle: not pulling a model. If ${MODEL} is not already in Ollama, copy it before you disconnect."
  exit 0
fi

echo "Pulling ${MODEL} so this computer can run the agent with the network disconnected."
echo "A larger option, when memory allows: ollama pull qwen2.5-coder:14b"
if ! ollama pull "$MODEL"; then
  echo "Could not pull ${MODEL}. When this computer is online, run: ollama pull ${MODEL}"
fi
