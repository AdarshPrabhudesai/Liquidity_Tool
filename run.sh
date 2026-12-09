#!/usr/bin/env bash
# Start the Liquidity Tool at http://localhost:8000
set -e
cd "$(dirname "$0")"
if [ ! -d .venv ]; then
  python3 -m venv .venv
  ./.venv/bin/pip install -q --upgrade pip
  ./.venv/bin/pip install -q -r requirements.txt
fi
echo "Liquidity Tool running at http://localhost:8000"
exec ./.venv/bin/uvicorn backend.main:app --host 127.0.0.1 --port 8000 --reload
