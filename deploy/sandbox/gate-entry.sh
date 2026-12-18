#!/bin/bash
# Fail-closed start gate. The host installs the egress firewall into this
# container's network namespace, then creates /tmp/.vw-fw-ready. Without that
# (e.g. a plain `podman start`), the container exits instead of running open.
set -euo pipefail
for _ in $(seq 1 300); do
  [ -e /tmp/.vw-fw-ready ] && break
  sleep 0.2
done
[ -e /tmp/.vw-fw-ready ] || { echo "[gate] firewall not installed within 60s; refusing to start" >&2; exit 1; }
mkdir -p /tmp/.X11-unix && chmod 1777 /tmp/.X11-unix
exec /usr/local/bin/entrypoint.sh
