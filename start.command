#!/bin/zsh
# Start the TSMOM dashboard (if it isn't already running) and open it in the browser.
# Double-click in Finder, or run ./start.command from a terminal.
cd "$(dirname "$0")"
DIR="$PWD"
URL="http://127.0.0.1:8769/"
PY="$DIR/.venv/bin/python"          # project environment, see README
[[ -x "$PY" ]] || PY="$(command -v python3)"

if ! curl -s -o /dev/null --max-time 1 "$URL"; then
  echo "starting dashboard server…"
  mkdir -p "$DIR/reports/logs"; nohup "$PY" "$DIR/app/server.py" >> "$DIR/reports/logs/app.log" 2>&1 &
  for i in {1..40}; do
    curl -s -o /dev/null --max-time 1 "$URL" && break
    sleep 0.25
  done
fi
if curl -s -o /dev/null --max-time 1 "$URL"; then
  [[ -n "$NO_OPEN" ]] || open "$URL"
  echo "TSMOM dashboard: $URL   (stop it with ./stop.command)"
else
  echo "dashboard failed to start — see reports/logs/app.log"; tail -20 "$DIR/reports/logs/app.log"; exit 1
fi
