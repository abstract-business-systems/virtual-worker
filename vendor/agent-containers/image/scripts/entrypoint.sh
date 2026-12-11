#!/usr/bin/env bash
# Workstation entrypoint: headless desktop + virtual audio + VNC.
# Runs as the unprivileged `agent` user. All services log to stdout/stderr
# so `podman logs` shows everything.
set -euo pipefail

log() { echo "[entrypoint] $*"; }

: "${VNC_PORT:=5900}"
: "${SCREEN_SIZE:=1920x1200x24}"   # fits a 1920x1080 browser window + title bar
export DISPLAY=":0"

# Runtime dir for user session services (PipeWire, D-Bus).
export XDG_RUNTIME_DIR="/tmp/agent-runtime"
mkdir -p "$XDG_RUNTIME_DIR"
chmod 700 "$XDG_RUNTIME_DIR"

# Session D-Bus (WirePlumber requires it).
export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"

cleanup() {
  log "shutting down"
  jobs -p | xargs -r kill 2>/dev/null || true
}
trap cleanup EXIT INT TERM

log "starting Xvfb on $DISPLAY (${SCREEN_SIZE})"
Xvfb "$DISPLAY" -screen 0 "$SCREEN_SIZE" -nolisten tcp &

log "starting Openbox"
openbox &

log "starting session D-Bus"
dbus-daemon --session --address="$DBUS_SESSION_BUS_ADDRESS" --nofork --nopidfile &

log "starting PipeWire"
pipewire &

log "starting WirePlumber"
wireplumber &

log "starting pipewire-pulse"
pipewire-pulse &

log "starting x11vnc on port $VNC_PORT"
x11vnc -display "$DISPLAY" -rfbport "$VNC_PORT" -forever -shared -nopw -o /dev/stdout &

log "workstation is up (desktop=$DISPLAY, vnc=$VNC_PORT)"

# Stay in the foreground; exit if any core service dies.
wait -n
log "a core service exited; stopping workstation"
exit 1
