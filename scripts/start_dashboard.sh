#!/usr/bin/env bash
# Start the GreenShift dashboard for a demo, with one command.
#
#   ./scripts/start_dashboard.sh            # live UK grid
#   ./scripts/start_dashboard.sh --reset    # wipe ledger/events/trainer first
#   ./scripts/start_dashboard.sh --offline  # simulated grid (no Wi-Fi needed)
#
# Uses port 8050: on macOS, port 5000 belongs to AirPlay Receiver, which
# answers "403 Access denied" and makes the dashboard look broken.
set -euo pipefail
cd "$(dirname "$0")/.."

PORT="${PORT:-8050}"
GS=".venv/bin/greenshift"

for arg in "$@"; do
  case "$arg" in
    --reset)   rm -rf .greenshift && echo "Reset: ledger, events, spikes and trainer state cleared." ;;
    --offline) export CARBON_SOURCE=sim && echo "Offline: using the simulated grid." ;;
    *) echo "Unknown option: $arg" >&2; exit 2 ;;
  esac
done

if [ ! -x "$GS" ]; then
  echo "No virtual environment found. Set it up once with:" >&2
  echo "  /opt/homebrew/bin/python3.11 -m venv .venv && .venv/bin/pip install -e '.[dev]'" >&2
  exit 1
fi

if lsof -nP -iTCP:"$PORT" -sTCP:LISTEN >/dev/null 2>&1; then
  echo "Port $PORT is already in use. Is the dashboard already running?" >&2
  echo "Stop it with Ctrl+C in its window, or run with another port: PORT=8051 $0" >&2
  exit 1
fi

URL="http://127.0.0.1:$PORT"
echo "Starting GreenShift dashboard on $URL  (Ctrl+C to stop)"
( sleep 2; open "$URL" 2>/dev/null || true ) &
exec "$GS" serve --port "$PORT"
