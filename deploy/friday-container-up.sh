#!/usr/bin/env bash
# friday-container-up.sh — one command, reproducible: build the vendored
# workstation image, (re)create the friday container with secrets, ship this
# repo into it, bootstrap and start the worker. Idempotent: re-run any time;
# the persistent volume keeps data across recreations.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
AC="$REPO_ROOT/vendor/agent-containers/bin/ac"
NAME="friday"
IMAGE="localhost/ac-workstation:latest"
ENV_FILE="$REPO_ROOT/deploy/friday.env"

log() { printf '==> %s\n' "$*"; }

[ -f "$ENV_FILE" ] || { echo "missing $ENV_FILE (create it from this template)"; exit 1; }
if grep -q '^GOOGLE_EMAIL=$' "$ENV_FILE"; then
  log "note: GOOGLE_EMAIL is empty in friday.env — Meet joins will be guest-only until you fill it in"
fi

log "building image from vendored agent-containers"
podman build -q -t "$IMAGE" "$REPO_ROOT/vendor/agent-containers/image/" >/dev/null

log "(re)creating container (volume survives)"
"$AC" destroy "$NAME" >/dev/null 2>&1 || true
"$AC" create "$NAME" --env "$ENV_FILE" --mem 8g --cpus 4

log "shipping this repo into the container (excludes .venv, caches)"
podman exec "ac-$NAME" mkdir -p /home/agent/virtual-worker
tar -C "$REPO_ROOT" \
    --exclude=.venv --exclude=__pycache__ --exclude=.pytest_cache \
    --exclude='.git' \
    -cf - . | podman exec -i "ac-$NAME" tar -xf - -C /home/agent/virtual-worker

log "bootstrapping inside the container"
podman exec "ac-$NAME" bash /home/agent/virtual-worker/deploy/bootstrap-container.sh

log "starting the worker"
podman exec "ac-$NAME" bash /home/agent/virtual-worker/deploy/friday-ctl.sh start

sleep 3
log "status"
podman exec "ac-$NAME" bash /home/agent/virtual-worker/deploy/friday-ctl.sh status

cat <<EOF

done. next:
  status:  podman exec ac-$NAME bash ~/virtual-worker/deploy/friday-ctl.sh status
  logs:    podman exec ac-$NAME bash ~/virtual-worker/deploy/friday-ctl.sh logs 100
  vw:      vendor/agent-containers/bin/ac shell $NAME   # then: vw status
EOF
