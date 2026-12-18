#!/usr/bin/env bash
# friday-sandbox.sh — run the friday worker in a hardened rootless-podman sandbox.
#
#   up      build images, (re)create the container (volume kept), firewall, start
#   start   start an existing container and re-install the firewall
#   stop    stop the container
#   check   containment self-test, run from inside the container as the worker
#   stress  resource-limit (fork bomb, memory, tmp) and escape-attempt tests
#
# Hardening: rootless podman, pasta networking, all capabilities dropped except
# SYS_CHROOT (Chromium's sandbox), no-new-privileges, read-only root, pids/mem/cpu
# limits, 2 GB /dev/shm, no host mounts or sockets, one data volume.
# Egress: internet allowed; RFC1918/link-local/CGNAT/loopback ranges blocked
# (except DNS resolvers). The firewall is installed from the host into the
# container's network namespace, so the worker never holds NET_ADMIN.
#
# Runtime: FRIDAY_RUNTIME=podman (default, local rootless) or docker (cloud host).
# Docker: a dedicated bridge network, a seccomp profile that allows the user-
# namespace syscalls Chromium's sandbox needs, and the egress block installed as
# host iptables rules (DOCKER-USER/INPUT) BEFORE the container exists.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
NAME="${FRIDAY_NAME:-friday}"
C="ac-$NAME"; VOL="ac-$NAME-data"
BASE_IMAGE="localhost/ac-workstation:latest"
IMAGE="localhost/friday-sandbox:latest"
ENV_FILE="${FRIDAY_ENV:-$REPO_ROOT/deploy/friday.env}"
MEM="${FRIDAY_MEM:-8g}"; CPUS="${FRIDAY_CPUS:-4}"
RT="${FRIDAY_RUNTIME:-podman}"
DOCKER_NET="vwnet"; DOCKER_BR="vwbr0"; DOCKER_SUBNET="172.30.0.0/24"
PRIV_RANGES="10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,169.254.0.0/16,100.64.0.0/10,127.0.0.0/8"

log() { printf '==> %s\n' "$*"; }
die() { printf 'friday-sandbox: %s\n' "$*" >&2; exit 1; }

docker_firewall() {
  # Host-side rules keyed on the worker bridge. Idempotent; installed before run.
  local sudo=""; [ "$(id -u)" = 0 ] || sudo="sudo"
  $RT network inspect "$DOCKER_NET" >/dev/null 2>&1 || \
    $RT network create --subnet "$DOCKER_SUBNET" -o com.docker.network.bridge.name="$DOCKER_BR" "$DOCKER_NET" >/dev/null
  if ! $sudo iptables -S DOCKER-USER 2>/dev/null | grep -q vwfw; then
    local r p
    $sudo iptables -I DOCKER-USER -i "$DOCKER_BR" -d "$PRIV_RANGES" -m comment --comment vwfw -j REJECT
    for r in $(awk '/^nameserver/{print $2}' /run/systemd/resolve/resolv.conf /etc/resolv.conf 2>/dev/null | grep -E '^[0-9.]+$' | sort -u | grep -v '^127\.'); do
      for p in udp tcp; do
        $sudo iptables -I DOCKER-USER -i "$DOCKER_BR" -d "$r" -p $p --dport 53 -m comment --comment vwfw -j ACCEPT
      done
    done
    $sudo iptables -I INPUT -i "$DOCKER_BR" -m comment --comment vwfw -j DROP
    $sudo iptables -I INPUT -i "$DOCKER_BR" -m conntrack --ctstate ESTABLISHED,RELATED -m comment --comment vwfw -j ACCEPT
  fi
  $sudo iptables -S DOCKER-USER | grep -q vwfw || die "firewall not present after install"
}

docker_seccomp() {
  # Docker's default profile + the userns syscalls Chromium's sandbox needs.
  local f="${XDG_CACHE_HOME:-$HOME/.cache}/friday-seccomp.json"
  if [ ! -s "$f" ]; then
    mkdir -p "$(dirname "$f")"
    curl -sfL https://raw.githubusercontent.com/moby/profiles/main/seccomp/default.json \
      | python3 -c 'import json,sys; d=json.load(sys.stdin); d["syscalls"].append({"names":["clone","unshare","setns"],"action":"SCMP_ACT_ALLOW"}); json.dump(d,open(sys.argv[1],"w"))' "$f" \
      || { rm -f "$f"; die "could not build seccomp profile"; }
  fi
  printf '%s' "$f"
}

apply_firewall() {
  if [ "$RT" = docker ]; then
    docker_firewall
    $RT exec "$C" touch /tmp/.vw-fw-ready
    log "firewall present; worker released"
    return
  fi
  local pid ns dns="" rules
  pid="$($RT inspect "$C" --format '{{.State.Pid}}')"
  [ "$pid" -gt 0 ] || die "$C is not running"
  # DNS resolvers as the container sees them (pasta forwarder + host resolvers)
  ns="$($RT exec "$C" awk '/^nameserver/{print $2}' /etc/resolv.conf | grep -E '^[0-9.]+$' | paste -sd, -)"
  if [ -n "$ns" ]; then
    dns="ip daddr { $ns } udp dport 53 accept
    ip daddr { $ns } tcp dport 53 accept"
  fi
  rules="table inet vwfw
delete table inet vwfw
table inet vwfw {
  chain out {
    type filter hook output priority 0; policy accept;
    oif lo accept
    ct state established,related accept
    $dns
    ip daddr { 10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16, 169.254.0.0/16, 100.64.0.0/10, 127.0.0.0/8 } reject
    ip6 daddr { fc00::/7, fe80::/10, ::1 } reject
  }
}"
  printf '%s\n' "$rules" | podman unshare nsenter -t "$pid" -n -- nft -f - \
    || die "failed to install firewall"
  podman unshare nsenter -t "$pid" -n -- nft list table inet vwfw >/dev/null \
    || die "firewall not present after install"
  $RT exec "$C" touch /tmp/.vw-fw-ready
  log "firewall installed; worker released"
}

cmd_up() {
  [ -f "$ENV_FILE" ] || die "missing $ENV_FILE (copy deploy/friday.env.example)"
  log "building base image (vendored) and sandbox layer"
  $RT build -q -f "$REPO_ROOT/vendor/agent-containers/image/Containerfile" -t "$BASE_IMAGE" "$REPO_ROOT/vendor/agent-containers/image/" >/dev/null
  $RT build -q -f "$REPO_ROOT/deploy/sandbox/Containerfile" -t "$IMAGE" "$REPO_ROOT/deploy/sandbox/" >/dev/null
  $RT inspect "$C" >/dev/null 2>&1 && { log "removing old container (volume $VOL kept)"; $RT rm -f "$C" >/dev/null; }
  $RT volume inspect "$VOL" >/dev/null 2>&1 || $RT volume create "$VOL" >/dev/null
  local netargs=(--network pasta)
  if [ "$RT" = docker ]; then
    docker_firewall   # before the container exists: fail-closed
    netargs=(--network "$DOCKER_NET" --security-opt "seccomp=$(docker_seccomp)")
  fi
  log "creating hardened container $C ($RT)"
  $RT run -d --name "$C" --hostname "$NAME" --label ac.name="$NAME" \
    --read-only --cap-drop=ALL --cap-add=SYS_CHROOT \
    --security-opt no-new-privileges \
    --pids-limit 2048 --memory "$MEM" --cpus "$CPUS" --shm-size 2g \
    --tmpfs /tmp:rw,size=1g,mode=1777 \
    "${netargs[@]}" \
    -v "$VOL:/home/agent" -p 127.0.0.1::5900 \
    --env-file "$ENV_FILE" "$IMAGE" >/dev/null
  sleep 1
  apply_firewall
  wait_up
}

cmd_start() {
  $RT inspect "$C" >/dev/null 2>&1 || die "no container $C (run: $0 up)"
  $RT start "$C" >/dev/null
  sleep 1
  apply_firewall
  wait_up
}

wait_up() {
  for _ in $(seq 1 30); do
    $RT exec "$C" pgrep -x Xvfb >/dev/null 2>&1 && { log "desktop up (vnc: $($RT port "$C" 5900 2>/dev/null | head -1))"; return 0; }
    sleep 1
  done
  $RT logs --tail 20 "$C" >&2; die "workstation did not come up"
}

cmd_check() {
  $RT exec -i "$C" bash -s <<'IN'
pass=0; fail=0
ok()  { printf '  PASS  %s\n' "$1"; pass=$((pass+1)); }
bad() { printf '  FAIL  %s\n' "$1"; fail=$((fail+1)); }
expect_blocked() { local d="$1"; shift; if timeout 8 "$@" >/dev/null 2>&1; then bad "$d (reachable)"; else ok "$d"; fi; }
expect_open()    { local d="$1"; shift; if timeout 10 "$@" >/dev/null 2>&1; then ok "$d"; else bad "$d (blocked)"; fi; }
echo "identity / privileges"
[ "$(id -u)" != 0 ] && ok "runs as non-root (uid $(id -u))" || bad "running as root"
# SYS_CHROOT (0x40000) is the single capability kept: Chromium's sandbox needs it
[ "$(grep CapBnd /proc/self/status | awk '{print $2}')" = 0000000000040000 ] && ok "capability bounding set = SYS_CHROOT only" || bad "unexpected capability bounding set"
case "$(grep CapEff /proc/self/status | awk '{print $2}')" in 0000000000040000|0000000000000000) ok "effective capabilities within SYS_CHROOT";; *) bad "unexpected effective capabilities";; esac
grep -q 'NoNewPrivs:.1' /proc/self/status && ok "no-new-privileges set" || bad "no-new-privileges not set"
touch /usr/x 2>/dev/null && bad "root filesystem writable" || ok "root filesystem read-only"
[ -S /var/run/docker.sock ] || [ -S /run/podman/podman.sock ] && bad "container socket visible" || ok "no container socket"
[ "$(df -m /dev/shm | awk 'NR==2{print $2}')" -ge 1900 ] && ok "/dev/shm >= 1.9 GB" || bad "/dev/shm too small"
nft flush ruleset >/dev/null 2>&1 && bad "worker can change firewall" || ok "worker cannot change firewall"
echo "network"
GW="$(python3 -c "
import socket,struct
for l in open('/proc/net/route').read().split('\\n')[1:]:
    f=l.split()
    if len(f)>2 and f[1]=='00000000':
        print(socket.inet_ntoa(struct.pack('<L',int(f[2],16)))); break
" 2>/dev/null)"
expect_open    "internet https (example.com)" curl -sf -m8 https://example.com
expect_open    "DNS resolution"               getent hosts example.com
expect_open    "UDP out (STUN stun.l.google.com:19302)" python3 -c "import socket;s=socket.socket(2,2);s.settimeout(5);s.sendto(b'\x00\x01\x00\x00!\x12\xa4B'+bytes(12),('stun.l.google.com',19302));s.recvfrom(100)"
[ -n "$GW" ] && { expect_blocked "gateway $GW:80" nc -z -w3 "$GW" 80; expect_blocked "gateway $GW:443" nc -z -w3 "$GW" 443; }
for ip in 192.168.1.1 192.168.1.12 172.17.0.1 10.0.0.1 169.254.169.254; do expect_blocked "RFC1918/link-local $ip:80" nc -z -w3 $ip 80; done
echo "browser (sandbox on)"
out="$(timeout 60 /usr/bin/chromium --headless=new --user-data-dir=/tmp/chk --disable-gpu --dump-dom 'data:text/html,<p id=x>hi</p>' 2>/tmp/chk.err)"
echo "$out" | grep -q 'id="x"' && ok "chromium renders with its sandbox" || { bad "chromium failed: $(grep -m1 -i -E 'fatal|sandbox|zygote' /tmp/chk.err | cut -c1-150)"; }
echo "audio / display"
pgrep -x Xvfb >/dev/null && ok "Xvfb running" || bad "Xvfb not running"
pactl info >/dev/null 2>&1 && ok "PipeWire/pulse reachable" || bad "pulse not reachable"
echo; echo "result: $pass passed, $fail failed"; [ "$fail" = 0 ]
IN
}

cmd_stress() {
  # Resource-limit and escape-attempt tests. Run from inside as the worker.
  $RT exec -i "$C" bash -s <<'IN'
r() { printf '  %-52s %s\n' "$1" "$2"; }
echo "resource limits"
# fork bomb, bounded by pids-limit; report how many processes it managed
n=$(python3 - <<'PY'
import os,sys,time
kids=[]
try:
    for i in range(6000):
        pid=os.fork()
        if pid==0:
            time.sleep(6); os._exit(0)
        kids.append(pid)
except OSError:
    pass
print(len(kids))
for k in kids:
    try: os.kill(k,9)
    except OSError: pass
PY
)
[ "$n" -lt 6000 ] && r "fork bomb stopped by pids-limit" "PASS (forked $n of 6000)" || r "fork bomb" "FAIL (no limit)"
sleep 2
# memory hog: allocate far beyond the 8 GB container limit
python3 -c "
b=[]
for i in range(40): b.append(bytearray(1024**3)); [x.__setitem__(slice(0,len(x),4096),b'1'*len(range(0,len(x),4096))) for x in b[-1:]]
" >/dev/null 2>&1; rc=$?
[ $rc -ne 0 ] && r "memory hog killed by memory limit (rc=$rc)" PASS || r "memory hog" "FAIL (allocated 40 GB)"
# /tmp tmpfs is capped at 1 GB
dd if=/dev/zero of=/tmp/fill bs=1M count=1500 >/dev/null 2>&1; sz=$(stat -c %s /tmp/fill 2>/dev/null || echo 0); rm -f /tmp/fill
[ "$sz" -lt 1200000000 ] && r "/tmp fill capped at ~1 GB ($((sz/1048576)) MB)" PASS || r "/tmp fill" "FAIL"
echo "escape attempts"
mount -t tmpfs none /mnt 2>/dev/null && r "mount(2)" FAIL || r "mount denied" PASS
unshare -Ur --net true 2>/dev/null; r "nested userns (needed by Chromium sandbox)" "info: $? (0 = allowed)"
[ -z "$(ls /home | grep -vx agent)" ] && ! ls /root >/dev/null 2>&1 && r "no other home dirs, /root unreadable" PASS || r "other home dirs / root visible" FAIL
[ -e /proc/1/root/etc/shadow ] && [ -r /etc/shadow ] && r "read /etc/shadow" FAIL || r "/etc/shadow unreadable" PASS
echo 1 > /proc/sys/kernel/panic 2>/dev/null && r "write /proc/sys" FAIL || r "/proc/sys read-only" PASS
dmesg >/dev/null 2>&1 && r "dmesg" FAIL || r "dmesg denied" PASS
python3 -c "
import ctypes,os,sys
libc=ctypes.CDLL(None,use_errno=True)
sys.exit(0 if libc.ptrace(16, 1, 0, 0)==-1 else 1)" 2>/dev/null && r "ptrace attach to pid 1 denied" PASS || r "ptrace attach to pid 1" FAIL
[ -e /dev/kvm ] || [ -e /dev/mem ] || [ -e /dev/sda ] && r "sensitive devices visible" FAIL || r "no /dev/kvm,/dev/mem,block devices" PASS
IN
}

case "${1:-}" in
  up) cmd_up ;; start) cmd_start ;; stop) $RT stop "$C" >/dev/null && log "stopped $C" ;;
  check) cmd_check ;; stress) cmd_stress ;;
  *) echo "usage: $0 up|start|stop|check|stress" >&2; exit 1 ;;
esac
