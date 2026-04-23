#!/bin/bash
cd "$(dirname "$0")"
echo "Starting harness-PMC at http://localhost:8000"
exec python3 server.py
