#!/usr/bin/env bash
# common.sh — shared helpers for the `ac` CLI.
# All agent-container resources follow the naming convention:
#   container: ac-<name>    volume: ac-<name>-data

# Prefix for every resource this tool manages. Never touch anything else.
AC_PREFIX="ac-"
AC_IMAGE="localhost/ac-workstation:latest"
AC_HOME="/home/agent"

ac_container() { printf '%s%s' "$AC_PREFIX" "$1"; }
ac_volume()    { printf '%s%s-data' "$AC_PREFIX" "$1"; }

die()  { printf 'ac: %s\n' "$*" >&2; exit 1; }
info() { printf 'ac: %s\n' "$*"; }

require_podman() {
  command -v podman >/dev/null 2>&1 || die "podman not found in PATH"
}

# Assert a bare agent name (no ac- prefix, no path chars).
require_name() {
  [ -n "${1:-}" ] || die "missing container name — usage: ac <command> <name>"
  case "$1" in
    *[!a-zA-Z0-9_-]*) die "invalid name '$1' (allowed: letters, digits, -, _)" ;;
  esac
}

container_exists() {
  podman container exists "$(ac_container "$1")"
}

require_container() {
  container_exists "$1" || die "no such agent-container: $(ac_container "$1")"
}

container_running() {
  [ "$(podman container inspect --format '{{.State.Status}}' "$(ac_container "$1")" 2>/dev/null)" = "running" ]
}

# List ac-* container names (bare names, without prefix).
list_containers() {
  podman ps -a --format '{{.Names}}' 2>/dev/null | grep "^${AC_PREFIX}" | sed "s/^${AC_PREFIX}//" || true
}

# Host port published for the container's VNC (empty if none/running-not).
ac_vnc_host_port() {
  podman port "$(ac_container "$1")" 5900 2>/dev/null | awk -F: '{print $NF}' | head -1
}
