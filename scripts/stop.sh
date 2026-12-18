#!/bin/bash
# Stops the dashboard (both modes). Changes no data: review history, demo data and the CRM are untouched.
# Only stops a process that is verifiably this dashboard: the port answers /health as bellhaven-sync in that mode,
# the process is the one listening there (or the one recorded at start), its command is our `python app.py`,
# and (where macOS can tell) it runs from this project folder. Anything else is left alone.
cd "$(dirname "$0")/.." || exit 1
ROOT="$(pwd -P)"
say() { printf "%s\n" "$*"; }
say ""
say "  Stopping the Bellhaven review dashboard..."
stopped=0
for MODE in demo assessment; do
  if [ "$MODE" = "demo" ]; then PORT=5051; else PORT=5050; fi
  PIDFILE="logs/server-$MODE.pid"
  H="$(curl -fsS --max-time 2 "http://127.0.0.1:$PORT/health" 2>/dev/null)"
  if ! printf "%s" "$H" | grep -q '"app": *"bellhaven-sync"' || ! printf "%s" "$H" | grep -q "\"mode\": *\"$MODE\""; then
    rm -f "$PIDFILE"
    continue   # nothing of ours is answering on this port
  fi
  PIDS=""
  [ -f "$PIDFILE" ] && PIDS="$(cat "$PIDFILE")"
  command -v lsof >/dev/null 2>&1 && PIDS="$PIDS $(lsof -tiTCP:$PORT -sTCP:LISTEN 2>/dev/null)"
  for PID in $(printf "%s\n" $PIDS | sort -u); do
    kill -0 "$PID" 2>/dev/null || continue
    CMD="$(ps -p "$PID" -o command= 2>/dev/null)"
    case "$CMD" in
      *"python app.py"*) ;;
      *) say "  NOTE  Process $PID on port $PORT is not the dashboard; left alone."; continue ;;
    esac
    if command -v lsof >/dev/null 2>&1; then
      CWD="$(lsof -a -p "$PID" -d cwd -Fn 2>/dev/null | sed -n 's/^n//p' | head -1)"
      if [ -n "$CWD" ] && [ "$(cd "$CWD" 2>/dev/null && pwd -P)" != "$ROOT" ]; then
        say "  NOTE  Process $PID runs from another folder ($CWD); left alone."
        continue
      fi
    fi
    kill "$PID" 2>/dev/null
    n=0; while kill -0 "$PID" 2>/dev/null && [ $n -lt 10 ]; do sleep 0.5; n=$((n + 1)); done
    kill -0 "$PID" 2>/dev/null && kill -9 "$PID" 2>/dev/null
    say "  OK  Stopped the $MODE dashboard (process $PID)"
    stopped=1
  done
  rm -f "$PIDFILE"
done
[ $stopped -eq 0 ] && say "  Nothing to stop: no dashboard was running."
say ""
say "  No data was changed. You can close this window."
say ""
