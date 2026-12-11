#!/bin/bash
# friday-ctl.sh — systemd replacement for the container: supervises the
# backend hub (vw_backend.server) and the agent (vw_agent.agent) with pidfiles.
# Run INSIDE the container:  ac exec friday deploy/friday-ctl.sh start|stop|status|logs
set -euo pipefail

REPO="$HOME/virtual-worker"
RUN="$HOME/vw-data/run"
LOG="$HOME/vw-data/logs"
PY="$REPO/.venv/bin/python3"

export PYTHONPATH="$REPO/common:$REPO/backend:$REPO/agent"
export VW_SOCKET="${VW_SOCKET:-/home/agent/vw-data/run/agent.sock}"
export VW_DB="${VW_DB:-/home/agent/vw-data/db/kb.db}"

mkdir -p "$RUN" "$LOG"

alive() { [ -f "$1" ] && kill -0 "$(cat "$1")" 2>/dev/null; }

start_proc() {
  local name="$1" module="$2"
  local pidfile="$RUN/$name.pid"
  if alive "$pidfile"; then echo "$name: already running (pid $(cat "$pidfile"))"; return 0; fi
  : > "$RUN/${name}-launch.out"
  nohup "$PY" -m "$module" >> "$LOG/$name.log" 2>&1 &
  echo $! > "$pidfile"
  echo "$name: started (pid $(cat "$pidfile"))"
}

cmd_start() {
  start_proc backend vw_backend.server
  sleep 2
  start_proc agent vw_agent.agent
  echo "logs:  tail -f $LOG/*.log"
}

cmd_stop() {
  for name in agent backend; do
    local pidfile="$RUN/$name.pid"
    if alive "$pidfile"; then
      kill "$(cat "$pidfile")" 2>/dev/null || true
      echo "$name: stopped"
    fi
    rm -f "$pidfile"
  done
}

cmd_status() {
  for name in backend agent; do
    local pidfile="$RUN/$name.pid"
    if alive "$pidfile"; then
      echo "$name: running (pid $(cat "$pidfile"))"
    else
      echo "$name: DOWN"
    fi
  done
  pactl list short sinks 2>/dev/null | grep vw_ || echo "audio buses: not created yet (agent creates them at startup)"
}

cmd_logs() { tail -n "${1:-40}" "$LOG/backend.log" "$LOG/agent.log" 2>/dev/null; }

case "${1:-status}" in
  start)  cmd_start ;;
  stop)   cmd_stop ;;
  status) cmd_status ;;
  logs)   shift; cmd_logs "${1:-40}" ;;
  *) echo "usage: friday-ctl.sh start|stop|status|logs [n]" >&2; exit 1 ;;
esac
