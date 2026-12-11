#!/usr/bin/env bash
# smoke-test.sh — end-to-end lifecycle test for the agent-container platform.
# Creates a throwaway container, verifies the full workstation stack, checks
# persistence across destroy/recreate, and cleans up after itself.
set -euo pipefail

AC="$(cd "$(dirname "$0")/.." && pwd)/bin/ac"
NAME="smoke-test"

step() { printf '\n== %s ==\n' "$*"; }
pass()  { printf '  ✓ %s\n' "$*"; }
fail()  { printf '  ✗ %s\n' "$*" >&2; exit 1; }

cleanup() { "$AC" destroy "$NAME" --purge >/dev/null 2>&1 || true; }
trap cleanup EXIT

step "create"
cleanup   # remove any leftovers from a failed previous run
"$AC" create "$NAME" >/dev/null
pass "container created and started"

step "desktop"
geometry="$("$AC" exec "$NAME" xdotool getdisplaygeometry | tr -d '[:space:]')"
[ "$geometry" = "1280800" ] || fail "unexpected display geometry: $geometry"
pass "Xvfb display up (1280x800)"

step "virtual audio"
"$AC" exec "$NAME" bash -c 'pactl info | grep -q "Server String"' \
  || fail "pipewire-pulse not answering pactl"
pass "pipewire-pulse responds to pactl"

step "browser"
title="$("$AC" exec "$NAME" bash -c \
  'chromium --headless=new --dump-dom https://example.com 2>/dev/null \
   | grep -o "<title>[^<]*</title>"')"
case "$title" in *"Example Domain"*) ;; *) fail "chromium render: $title";; esac
pass "chromium renders a page over the network"

step "pi"
piversion="$("$AC" exec "$NAME" pi --version)"
case "$piversion" in [0-9]*) pass "pi installed ($piversion)";; *) fail "pi: $piversion";; esac

step "persistence across stop/start"
"$AC" exec "$NAME" bash -c 'echo smoke-data > ~/smoke-marker'
"$AC" stop "$NAME" >/dev/null
"$AC" start "$NAME" >/dev/null
"$AC" exec "$NAME" bash -c 'grep -q smoke-data ~/smoke-marker' \
  || fail "data lost after stop/start"
pass "data survived stop/start"

step "persistence across destroy/recreate"
"$AC" destroy "$NAME" >/dev/null
"$AC" create "$NAME" >/dev/null
"$AC" exec "$NAME" bash -c 'grep -q smoke-data ~/smoke-marker' \
  || fail "data lost after destroy/recreate"
pass "data survived destroy/recreate (volume kept)"

printf '\nALL SMOKE TESTS PASSED\n'
