# AWS + Docker: Teams guest-join test (18 December)

Throwaway test of the hardened worker container on an AWS EC2 host under Docker,
joining a real Microsoft Teams meeting as a guest (no login) and talking to a
person. Everything was destroyed afterwards. Companion to
[`container-worker-notes.md`](container-worker-notes.md), which covers the local
Podman sandbox.

## Setup

| Item | Value |
|---|---|
| Host | EC2 `t3a.medium` for the isolation test, `t3a.large` for the call; Ubuntu 24.04, ap-south-1, 30-40 GB encrypted gp3 |
| Runtime | Docker 29 (rootful daemon) running the same sandbox image as the local Podman setup |
| Exposure | SSH from the tester's IP only; VNC on host loopback; instance metadata hop limit 1; auto-terminate guard |
| Secrets | Filtered env file (no Google credentials) written to memory-backed `/dev/shm` mode 600, passed with `--env-file`, deleted once the container was up. The OpenRouter key stays in the container's environment for the life of the container. |
| Run | `FRIDAY_RUNTIME=docker FRIDAY_ENV=<env file> deploy/friday-container-up.sh` |

## Isolation results (Docker on EC2)

| Check | Result |
|---|---|
| `friday-sandbox.sh check` | 21/21 pass (privileges, read-only root, firewall untouchable by the worker, internet/DNS/STUN open, gateway/VPC/host/Docker bridge/metadata address blocked, Chromium sandbox on, Xvfb + PipeWire) |
| `friday-sandbox.sh stress` | Fork bomb stopped at the pid limit (~2,000); memory hog killed at the limit; `/tmp` capped; `mount`, `/proc/sys`, `dmesg`, `ptrace`, host paths, `/dev/kvm` denied |
| `vw selftest` | 8/8 pass inside the container |
| Fail-closed start | Firewall rules are installed on the host before the container exists; the container refuses to start without the release marker |

What differs from Podman:

- **Chromium's sandbox needs a custom seccomp profile.** Ubuntu 24.04 restricts unprivileged user namespaces (`kernel.apparmor_restrict_unprivileged_userns=1`) and Docker's default seccomp blocks them. The fix is Docker's default profile plus `clone`, `unshare` and `setns`; the script builds it on first run.
- **Egress block is host `iptables`** (`DOCKER-USER` and `INPUT`, keyed on a dedicated bridge) instead of in-namespace `nft`. The VPC DNS resolver is the only private address allowed.
- A Docker exec shell has no effective capabilities (stricter than Podman); the check accepts either.

## IP reputation

From the AWS address, in a real Chromium: Google sign-in, the Meet landing page, YouTube (video plays) and Teams all loaded normally with no bot challenge. This contradicts the earlier bot flagging seen on the XFCE/xRDP server. **Not tested:** an actual Google login (it needs the worker's Google account and may trigger a security challenge on a new IP) and a Meet join.

## Live Teams call (guest, no login)

- The vision-driven join worked unchanged: it clicked through Teams' pre-join screen, entered the name, left mic and camera off, waited in the lobby and was admitted. Joining took roughly 25-60 s plus the wait for admission.
- Audio worked both ways: the operator was heard and Friday's spoken answers were heard in the meeting.
- Correct answers to factual questions ("Who is the Prime Minister of India?"), through the fast answer path.
- One logged turn: ~3.5 s to the model's first token, ~2.0 s to the first TTS audio. This is a single sample, not comparable to the five-trial figures in [`latency-findings.md`](latency-findings.md).
- The operator's perception: slow, plus random phrases at first.

### Problems found and fixed the same day

| Problem | Cause | Fix |
|---|---|---|
| Spoken filler ("One moment", "Sure") and "I did my best on that, but I am not certain I fully finished" after a plain greeting | Anything not starting with a known verb (e.g. "Hello Friday.") went to the slow agentic brain, which speaks a canned acknowledgement and then reports failure when it runs out of steps | Only real commands go to the agent loop; questions, greetings and chit-chat use the fast answer path. Politeness prefixes ("please", "can you", "hey,") no longer hide the verb. More action verbs recognised. |
| `brain failed: 'NoneType' object has no attribute 'strip'` | The model returned `content: null` | Null/list content handled in one helper; the agent loop retries once on an empty reply, then says so |
| `transcript.append failed: no active meeting` | The meeting was registered after the join finished, so lobby/early speech was dropped | Register the meeting before joining |
| Slow, laggy responses | One OCR pass on a 1080p frame costs 17-28 CPU-seconds (measured). A live call changes the screen constantly, so OCR ran back-to-back and starved speech recognition on 2 vCPUs. The OCR model was also rebuilt per call. | Shared OCR engine, at most one OCR per 30 s (`VW_OCR_MIN_INTERVAL`), run at lowered thread priority |
| No signal that the worker is ready | Not implemented | Greeting spoken once after joining (`VW_GREETING`, `{name}` placeholder, empty disables) |

After the fixes, the next session showed 0 `transcript.append` failures, 0 brain failures and 3 OCR runs. Regression tests are in `tests/test_meeting_fixes.py` (78 pass in total).

## Still open

- **CPU spikes.** Steady state ~35-50% of 2 vCPUs, but bursts to ~200% while recognising speech and speaking. A 2-vCPU burstable instance is too small; use a 4-vCPU non-burstable type (e.g. `c6a.xlarge`) for real use.
- **Speech recognition accuracy.** `base.en` mishears words ("introduce" heard as "admit"). `small.en` is more accurate but slower; a longer `VW_STT_SILENCE` reduces questions split into fragments but adds delay to every turn. Needs a decision.
- **Teams "unsupported command-line flag" banner** from `--disable-blink-features=AutomationControlled` (added for Meet). Cosmetic; changing it needs a Meet bot-detection retest.
- **OCR still runs at full resolution** when it does run. Downscaling or skipping it unless a screen share is active would remove most of the remaining cost.
- **Google login and Meet** not tested from AWS.
- **Secrets.** The container's environment holds the OpenRouter key and the worker can read it. Scope it: a dedicated key with a spend cap. A secrets-manager flow is not built; the test IAM user cannot read SSM parameters.
- **`/shared/env`** (the credentials file the AWS tooling loads) is mode 777 and holds AWS and Microsoft Graph credentials. It must be tightened and never mounted into a container.
- **No disk quota** on the data volume; VNC has no password (host loopback only).

## Cost and cleanup

About 45 minutes of instance time in total (roughly $0.1). All instances, security groups, volumes and key pairs were deleted and verified gone.
