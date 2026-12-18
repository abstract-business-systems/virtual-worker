#!/usr/bin/env bash
# friday-container-up.sh — one command, reproducible: build the vendored
# workstation image + sandbox layer, (re)create the hardened friday container
# with secrets, ship this repo into it, bootstrap and start the worker.
# Idempotent: re-run any time; the persistent volume keeps data across recreations.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
NAME="friday"
ENV_FILE="$REPO_ROOT/deploy/friday.env"

log() { printf '==> %s\n' "$*"; }

[ -f "$ENV_FILE" ] || { echo "missing $ENV_FILE (create it from this template)"; exit 1; }
if grep -q '^GOOGLE_EMAIL=$' "$ENV_FILE"; then
  log "note: GOOGLE_EMAIL is empty in friday.env — Meet joins will be guest-only until you fill it in"
fi

log "building and starting the hardened sandbox (see deploy/friday-sandbox.sh)"
FRIDAY_NAME="$NAME" FRIDAY_ENV="$ENV_FILE" FRIDAY_MEM=8g FRIDAY_CPUS=4 \
  "$REPO_ROOT/deploy/friday-sandbox.sh" up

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
