#!/usr/bin/env bash
# friday-container-up.sh — one command, reproducible: build the vendored
# workstation image + sandbox layer, (re)create the hardened friday container
# with secrets, ship this repo into it, bootstrap and start the worker.
# Idempotent: re-run any time; the persistent volume keeps data across recreations.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
NAME="friday"
RT="${FRIDAY_RUNTIME:-podman}"
ENV_FILE="${FRIDAY_ENV:-$REPO_ROOT/deploy/friday.env}"

log() { printf '==> %s\n' "$*"; }

[ -f "$ENV_FILE" ] || { echo "missing $ENV_FILE (create it from this template)"; exit 1; }
if grep -q '^GOOGLE_EMAIL=$' "$ENV_FILE"; then
  log "note: GOOGLE_EMAIL is empty in friday.env — Meet joins will be guest-only until you fill it in"
fi

log "building and starting the hardened sandbox (see deploy/friday-sandbox.sh)"
FRIDAY_RUNTIME="$RT" FRIDAY_NAME="$NAME" FRIDAY_ENV="$ENV_FILE" FRIDAY_MEM="${FRIDAY_MEM:-8g}" FRIDAY_CPUS="${FRIDAY_CPUS:-4}" \
  "$REPO_ROOT/deploy/friday-sandbox.sh" up

log "shipping this repo into the container (excludes .venv, caches)"
$RT exec "ac-$NAME" mkdir -p /home/agent/virtual-worker
tar -C "$REPO_ROOT" \
    --exclude=.venv --exclude=__pycache__ --exclude=.pytest_cache \
    --exclude='.git' --exclude=deploy/friday.env \
    -cf - . | $RT exec -i "ac-$NAME" tar -xf - -C /home/agent/virtual-worker

log "bootstrapping inside the container"
$RT exec "ac-$NAME" bash /home/agent/virtual-worker/deploy/bootstrap-container.sh

log "starting the worker"
$RT exec "ac-$NAME" bash /home/agent/virtual-worker/deploy/friday-ctl.sh start

sleep 3
log "status"
$RT exec "ac-$NAME" bash /home/agent/virtual-worker/deploy/friday-ctl.sh status

cat <<EOF

done. next:
  status:  $RT exec ac-$NAME bash ~/virtual-worker/deploy/friday-ctl.sh status
  logs:    $RT exec ac-$NAME bash ~/virtual-worker/deploy/friday-ctl.sh logs 100
  vw:      vendor/agent-containers/bin/ac shell $NAME   # then: vw status
EOF
