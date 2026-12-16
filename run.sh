#!/usr/bin/env bash
# Local run:   ./run.sh
# With tunnel: ./run.sh tunnel   (needs cloudflared; prints a public https URL for judges + TradingView)
set -e
cd "$(dirname "$0")"
[ -d .venv ] || python3 -m venv .venv
. .venv/bin/activate
pip install -q -r requirements.txt
[ -f .env ] || cp .env.example .env
if [ "$1" = "tunnel" ]; then
  (cloudflared tunnel --url http://localhost:8000 2>&1 | grep -o 'https://[a-z0-9-]*\.trycloudflare\.com' | head -1 | sed 's/^/PUBLIC URL: /') &
fi
exec uvicorn backend.app:app --host 0.0.0.0 --port 8000
