#!/bin/bash
# Shared launcher for "Start Demo.command" and "Start Assessment.command".
# Starts the review dashboard in the background, waits until it answers, then opens it in your browser.
# It never runs the pipeline, never resets data and never writes to any CRM.
# (Written for the bash 3.2 that ships with macOS.)

MODE="${1:-demo}"
cd "$(dirname "$0")/.." || exit 1
ROOT="$(pwd)"
if [ "$MODE" = "assessment" ]; then
  PORT=5050; LABEL="ASSESSMENT MODE  (Clipboard's assessment CRM: Approve writes real changes)"
else
  MODE="demo"; PORT=5051; LABEL="DEMO MODE  (synthetic data: safe to practise and reset)"
fi
URL="http://127.0.0.1:$PORT"
mkdir -p logs
LOG="logs/server-$MODE.log"
PIDFILE="logs/server-$MODE.pid"

say()  { printf "%s\n" "$*"; }
ok()   { printf "  OK  %s\n" "$*"; }
fail() {
  printf "\n  PROBLEM: %s\n" "$1"
  [ -n "$2" ] && printf "  What to do: %s\n" "$2"
  if [ -n "$3" ] && [ -f "$LOG" ]; then
    printf "\n  Last lines of %s (share these if you need help):\n" "$LOG"
    tail -n 15 "$LOG" | sed 's/^/    /'
  fi
  printf "\n  No data was changed. You can close this window.\n\n"
  exit 1
}
open_url() { if command -v open >/dev/null 2>&1; then open "$1"; else say "  Open $1 in your browser."; fi; }
health() { curl -fsS --max-time 2 "$URL/health" 2>/dev/null; }

say ""
say "  Bellhaven review dashboard"
say "  $LABEL"
say "  Project folder: $ROOT"
say ""

# 1) Already running? Reuse it instead of starting a duplicate.
H="$(health)"
if printf "%s" "$H" | grep -q '"app": *"bellhaven-sync"'; then
  if printf "%s" "$H" | grep -q "\"mode\": *\"$MODE\""; then
    ok "Already running at $URL. Opening it."
    open_url "$URL"; say ""; exit 0
  fi
  fail "Port $PORT is running the dashboard in a different mode." "Double-click 'Stop Dashboard.command', then start again."
fi

# 2) Find Python 3.9 or newer.
PY=""
for c in "$ROOT/.venv/bin/python" /opt/anaconda3/bin/python3 "$HOME/anaconda3/bin/python3" \
         "$HOME/opt/anaconda3/bin/python3" "$HOME/miniconda3/bin/python3" /opt/homebrew/bin/python3 \
         /usr/local/bin/python3 "$(command -v python3 2>/dev/null)" /usr/bin/python3; do
  [ -n "$c" ] && [ -x "$c" ] || continue
  if "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' >/dev/null 2>&1; then PY="$c"; break; fi
done
[ -n "$PY" ] || fail "Python 3.9 or newer was not found on this Mac." \
  "Install Python from https://www.python.org/downloads/ (or Anaconda), then double-click the launcher again."

# 3) Is the port free? (another program may be using it)
if "$PY" -c 'import socket,sys; s=socket.socket(); s.settimeout(1); sys.exit(0 if s.connect_ex(("127.0.0.1", int(sys.argv[1])))==0 else 1)' "$PORT"; then
  fail "Port $PORT is already used by another program." \
    "If it is an old dashboard, double-click 'Stop Dashboard.command'. Otherwise close that program and try again."
fi

printf "\n==== %s  starting %s mode ====\n" "$(date '+%Y-%m-%d %H:%M:%S')" "$MODE" >> "$LOG"

# 4) Private Python environment + packages (first run only; needs internet once).
if [ ! -x .venv/bin/python ]; then
  say "  First-time setup: creating a private Python environment (about a minute)..."
  "$PY" -m venv .venv >>"$LOG" 2>&1 || fail "Could not create the Python environment (.venv)." "See the log below." yes
fi
if ! .venv/bin/python -c "import flask, bs4, requests" >/dev/null 2>&1; then
  say "  Installing required packages (first run only, needs internet)..."
  .venv/bin/python -m pip install --quiet --disable-pip-version-check -r requirements.txt >>"$LOG" 2>&1 \
    || fail "Could not install the required packages." "Check your internet connection and try again." yes
fi
ok "Python environment ready"

# 5) Assessment mode needs the API token in .env (never printed).
if [ "$MODE" = "assessment" ]; then
  grep -Eq '^[[:space:]]*CRM_API_TOKEN=[^[:space:]]+' .env 2>/dev/null || fail "No API token found." \
    "Create a file named .env in the project folder with one line: CRM_API_TOKEN=your-token  (see .env.example)."
  ok "API token found in .env (not shown)"
fi

# 6) Start the dashboard in the background.
say "  Starting the dashboard..."
FLASK_SKIP_DOTENV=1 BELLHAVEN_MODE="$MODE" nohup .venv/bin/python app.py >>"$LOG" 2>&1 &
PID=$!
echo "$PID" > "$PIDFILE"

# 7) Wait until it answers, then open the browser. (The first Demo launch also builds the demo queue.)
i=0
while [ $i -lt 60 ]; do
  if health | grep -q "\"mode\": *\"$MODE\""; then
    ok "Dashboard running at $URL  (process $PID)"
    open_url "$URL"
    say ""
    say "  You can close this window. The dashboard keeps running."
    say "  Stop it:    double-click 'Stop Dashboard.command'"
    say "  Restart it: Stop Dashboard, then double-click this launcher again"
    [ "$MODE" = "assessment" ] && say "  Reminder: in Assessment mode, Approve writes to Clipboard's assessment CRM."
    say ""
    exit 0
  fi
  if ! kill -0 "$PID" 2>/dev/null; then
    rm -f "$PIDFILE"
    fail "The dashboard stopped while starting." "See the log below." yes
  fi
  sleep 1
  i=$((i + 1))
done
fail "The dashboard did not answer within 60 seconds." \
  "It may still be starting: try opening $URL. If not, run Stop Dashboard and start again." yes
