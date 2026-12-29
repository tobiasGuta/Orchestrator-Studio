#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"

if [ ! -d ".venv" ]; then
  echo "[orch] Creating Python virtual environment (.venv)..."
  python3 -m venv .venv
fi

source .venv/bin/activate
if [[ ! -f .venv/.requirements || requirements.txt -nt .venv/.requirements ]]; then
  python -m pip install -q -r requirements.txt
  touch .venv/.requirements
fi

echo "[orch] Running environment preflight..."
python verify_env.py || echo "[orch] Preflight reported warnings (you can still launch UI / dry-run mode)."

echo "[orch] Starting Orchestrator Studio (open the private link printed below)"
exec uvicorn backend.main:app --host 127.0.0.1 --port 8765 --no-proxy-headers
