# Virtual Worker — Next Plan and Latency

Source: meeting 2 transcript (virtual-worker discussion).

## Next plan

Make the virtual worker run inside a virtual machine or container. Meeting 2 chose no technology; the decision is recorded in [Sandbox decision](#sandbox-decision-18-december) below.

## Latency

- Current latency is about 7–8 seconds.
- It is unlikely to go below about 4 seconds, so latency cannot be reduced much further.
- The focus therefore moves to the conversation layer, to reduce perceived latency.

## Conversation layer

- As soon as the user stops talking, Friday acknowledges the request with a fixed response and starts working on it immediately, instead of waiting for the request to finish.
- Use a fixed response for every step, so the user always knows what Friday is doing.

## Sandbox decision (18 December)

The worker writes and runs code, so it must be isolated from the host. Scope is
this machine only; cloud (e.g. AWS) is a later step, and the OCI image carries over.

**Decision: hardened rootless Podman, one container per worker.** A local VM
(Lima/QEMU) is the fallback if a containment test ever fails. Docker was rejected:
the user is in the `docker` group (root-equivalent) and its default seccomp profile
blocks the nested user namespaces Chromium's sandbox needs.

Run it with `deploy/friday-container-up.sh` (builds, hardens, bootstraps, starts).
`deploy/friday-sandbox.sh up|start|stop|check|stress` manages only the sandbox.

| Control | Setting |
|---|---|
| Privileges | rootless Podman; worker is uid 1000; all capabilities dropped except `SYS_CHROOT` (Chromium sandbox); `no-new-privileges` |
| Filesystem | read-only root; 1 GB tmpfs `/tmp`; one data volume (`ac-friday-data`) for home, projects, browser profile; no host mounts, no container socket |
| Limits | 2048 pids, 8 GB memory, 4 CPUs, 2 GB `/dev/shm` |
| Network | `pasta`; internet, DNS and UDP allowed; RFC1918, link-local, CGNAT and loopback ranges blocked (DNS resolvers excepted) |
| Firewall install | by the host into the container's network namespace, so the worker never holds `NET_ADMIN` |
| Start gate | the container refuses to start (exit after 60 s) until the host has installed the firewall, so a plain `podman start` cannot run it open |
| Desktop | VNC published on host loopback only, no password |

### What was verified (18 December, this machine)

- `deploy/friday-sandbox.sh check`: 21/21 pass (privileges, read-only root, no firewall changes by the worker, internet/DNS/STUN allowed, gateway/LAN/host/docker0/metadata addresses blocked, Chromium renders with its sandbox on, Xvfb and PipeWire up).
- `deploy/friday-sandbox.sh stress`: fork bomb stopped at the pid limit; memory hog killed at the memory limit; `/tmp` capped at 1 GB; `mount`, `/proc/sys`, `dmesg` and host paths denied; no `/dev/kvm`, `/dev/mem` or block devices.
- Inside the sandbox: `vw selftest` passes 8/8, and the worker's own Playwright launch of `/usr/bin/chromium` loads a page with the sandbox on. `npm install`, `uv add`, `git clone` over HTTPS and a dev server on loopback all work.
- Openbox crash recovery: a crashed window manager is restarted and the container stays up.

### Earlier container (11 December) and the crash

The first container (vendored `agent-containers`, created with `ac create`) ran with default capabilities, a writable root filesystem, `slirp4netns` and no firewall. It could reach the LAN and the host. It is replaced by the sandbox above.

It exited on 14 December (exit 135) when Openbox received signal 7 (SIGBUS); the entrypoint stops the container when any core service dies. **Root cause not confirmed.** The old 62 MB `/dev/shm` is a suspect, but that is a guess. Mitigations now in place: a 2 GB `/dev/shm` and an Openbox restart loop. If it recurs, check the logs first.

### Known gaps

- **Not tested:** a real Meet or Teams join from the sandbox (audio both ways, latency against [`latency-findings.md`](latency-findings.md)). Needs an authorized test meeting and account.
- **Not tested:** snapshot or reset of a worker beyond destroy and recreate (the volume survives both).
- **No disk quota** on the data volume; a runaway worker could fill the host disk.
- **LAN and host are blocked by address range.** Reaching other private-range networks is blocked too; if the worker ever needs an internal company site, that needs an explicit allow rule.
- **`ac exec` and `ac shell`** run as the worker inside the sandbox; the `ac create` path is no longer used.
- **Dev servers** are reachable inside the container only; showing one to a human needs a published port (not set up).
- **Nested containers** are not possible in this sandbox.
- **VNC** has no password; any local process on the host can connect to the published loopback port.
- **Escape attempts** were basic. This is a sandbox for a trusted-but-fallible worker, not a proof against a determined kernel exploit.

## AWS + Docker test (18 December)

The same sandbox ran under Docker on a throwaway EC2 host and joined a live Teams meeting as a guest. Findings, fixes and open items: [`aws-docker-teams-test.md`](aws-docker-teams-test.md) (one-page summary for managers: [`aws-docker-teams-test-summary.pdf`](aws-docker-teams-test-summary.pdf)).
