#!/bin/bash
# bootstrap-container.sh — idempotent, run INSIDE the friday container as the
# agent user (via ac exec). Sets up the uv venv, Playwright Chromium, data dirs
# and the vw/vw-admin CLI. Display (:0) and audio (PipeWire) are already up via
# the container entrypoint.
set -euo pipefail

REPO="$HOME/virtual-worker"
cd "$REPO"

echo "==> toolchain (pinned in image)"
uv --version

echo "==> python deps (uv.lock, frozen)"
uv sync --frozen

echo "==> playwright chromium (pinned by lockfile)"
.venv/bin/python3 -m playwright install chromium

echo "==> data dirs"
mkdir -p "$HOME/vw-data/run" "$HOME/vw-data/db" "$HOME/vw-data/logs" "$HOME/vw-data/config"

echo "==> worker.env (secrets arrive via container env from --env-file; this file is a fallback overlay)"
if [ ! -f "$HOME/vw-data/config/worker.env" ]; then
  cp deploy/env.template "$HOME/vw-data/config/worker.env"
fi
chmod 600 "$HOME/vw-data/config/worker.env" 2>/dev/null || true

echo "==> CLI on PATH"
mkdir -p "$HOME/.local/bin"
ln -sf "$REPO/deploy/vw-wrapper.sh" "$HOME/.local/bin/vw"
ln -sf "$REPO/deploy/vw-wrapper.sh" "$HOME/.local/bin/vw-admin"
grep -q '.local/bin' "$HOME/.bashrc" 2>/dev/null || echo 'export PATH="$HOME/.local/bin:$PATH"' >> "$HOME/.bashrc"

echo "bootstrap done. start with: deploy/friday-ctl.sh start"
