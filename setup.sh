#!/bin/bash
set -e
cd "$(dirname "$0")"

echo "[1/2] Installing websockets (user install)..."
python3 -m pip install --user --break-system-packages websockets

echo "[2/2] Creating data directory..."
mkdir -p data

echo ""
echo "Setup complete. Run: bash start.sh"
