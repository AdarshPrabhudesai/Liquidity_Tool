#!/usr/bin/env bash
# Double-click to start the Liquidity Tool, then open it in your browser.
cd "$(dirname "$0")"
if ! command -v python3 >/dev/null 2>&1; then
  echo "python3 not found. Install Python 3 from https://www.python.org/downloads/ and try again."
  read -r -p "Press Enter to close..."; exit 1
fi
if [ ! -x .venv/bin/uvicorn ]; then
  echo "First run: setting up Python environment (about a minute)..."
  python3 -m venv .venv || { read -r -p "venv failed. Press Enter to close..."; exit 1; }
  ./.venv/bin/pip install -q --upgrade pip
  ./.venv/bin/pip install -q -r requirements.txt || { read -r -p "Install failed. Press Enter to close..."; exit 1; }
fi
( for i in $(seq 1 30); do
    if curl -s -o /dev/null http://127.0.0.1:8000/; then open http://localhost:8000; break; fi
    sleep 1
  done ) &
echo ""
echo "Liquidity Tool running at http://localhost:8000  (close this window or press Ctrl+C to stop)"
exec ./.venv/bin/uvicorn backend.main:app --host 127.0.0.1 --port 8000
