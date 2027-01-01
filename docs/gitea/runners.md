# Actions runners

Wiki destination [Gitea Runners](https://github.com/RovxBot/homelab-infra/wiki/Gitea-Runners)

Upgrade reference [#2382](https://github.com/RovxBot/homelab-infra/pull/2382)

Status **Draft** for the task-fetch change and latency investigation.

The Linux controllers use Gitea Runner **6.2.1** with its native Kubernetes
backend. The previous qualified version was 5.4.1. This deployment uses job
pods without a host Docker daemon, Docker socket, privileged container or
Docker-in-Docker service.

The core controller runs in `gitea-runners`, creates/executes/removes job pods
and temporary Secrets only in `gitea-jobs`, and is registered to the
`github-dr` organization (originally `ci` for the recovery harness). It cannot read existing Secrets or mutate deployments, nodes or
other namespaces. Ordinary jobs have no Kubernetes token, run as uid 1000 with
dropped capabilities and RuntimeDefault seccomp. Talos currently has
`user.max_user_namespaces=0`; requesting private user namespaces prevented pod
sandbox creation. Jobs use normal Kubernetes user namespaces without changing
that platform setting. The runner registration file and recent logs persist on
a retained PVC. Concurrency is four, with a 45-minute ceiling, per-job
CPU/memory/ephemeral-storage limits, namespace quotas and orphan cleanup.

## On-demand Linux capacity

`apps/gitea-runners` is the Flux source for both Linux pools, including the
previously hand-applied full-client controller. Each controller remains at one
replica with its own registration PVC; `runner.capacity: 4` allows it to launch
up to four independent job pods. Do not increase controller replicas against a
shared registration file. Gitea may still display one registered runner per
pool; job capacity is the useful concurrency measure. This follows the native
[Gitea job-pod backend](https://docs.gitea.com/runner/installation/kubernetes/).

| Pool / workflow labels | Job namespace | Concurrent jobs | Per-job request | Per-job limit |
| --- | --- | --- | --- | --- |
| `cooked-linux`: `ubuntu-24.04`, `dr-offline`, `dr-sanitizer` | `gitea-jobs` | 4 | 1 CPU, 1 GiB RAM, 2 GiB ephemeral | 2 CPU, 4 GiB RAM, 8 GiB ephemeral |
| `wowdecomp-linux` | `wowdecomp-ci-jobs` | 4 | 2 CPU, 2 GiB RAM, 4 GiB ephemeral | 3 CPU, 8 GiB RAM, 32 GiB ephemeral |

Both pools can schedule on any eligible Linux amd64 node and prefer spreading
jobs across node hostnames. Quotas allow four copies of each job template and
reserve no resources while the namespaces are empty. Extra jobs wait in Gitea
until a slot is free. Available node resources still govern scheduling.

Build pods and their `emptyDir` workspaces/caches are created when needed and
deleted after jobs finish. Idle build CPU/RAM reservations are zero. The two
small polling controllers remain running: each requests 100m CPU/128 MiB RAM,
and inspection on 11 November 2026 measured about 1m CPU and 9–13 MiB RAM each
while idle. Registration, recent logs and action caches retain storage. Literal
zero resource use for the entire system would require another running trigger
service; this design needs no additional autoscaling controller.

Full-client jobs now have a private 8 GiB `emptyDir` mounted at `/cache`. This
removes the former `metal4` pin and shared `ReadWriteOnce` build-cache mount.
ccache is cold for each new job; the immutable full-client image already
contains the build and packaging dependencies. The original `wowdecomp-ci-jobs/linux-build-cache` PVC remains detached
and outside Flux ownership for rollback; do not delete it during rollout.
Infrastructure changes belong here; the older `Tools/CI/runner` manifests in
the application repository describe the earlier manual deployment. Full-client
jobs use the private digest-pinned toolchain and retain the existing bounded
capabilities for LSan/coordinated rollback; core jobs retain their separate stricter policy.

For rollout, merge the reviewed infrastructure change and let
`apps-gitea-runners` reconcile. Apply quotas and policies before restarting
controllers, and wait until existing jobs finish before a config rollout: the
current 30-second shutdown timeout cancels jobs still running after that grace.
The generated ConfigMap names trigger the controller restarts. Verify
`gitea_runner_capacity 4`, four simultaneous real Actions jobs and subsequent
zero pods/zero quota usage in each job namespace. Validate policy admission with:

```bash
python3 ops/gitea/check-job-policy.py --server
python3 ops/gitea/check-job-policy.py --pool wowdecomp --server
```

Rollback through Git after draining jobs. Restore the previous controller
config and quota together; for the full-client pool, restore its `metal4` pin,
named PVC mount and the previous policy's cache-volume allowance together.
Preserve both runner-state PVCs and the detached cache throughout rollback.

## Task pickup and step latency

Core Linux sets `runner.fetch_timeout` to 20 seconds. Gitea 29.0.0 may
claim a job before assembling its payload. The runner's default five-second
deadline can expire before Gitea delivers the task. An empty response or a
timeout backs off before another poll. A lost registration, a disk guard or
four occupied job slots can also stop new picks. Check the daemon log,
`/readyz` body, and `gitea_runner_job_running` on `/metrics` before
recreating the controller. A timeout is recorded as an empty fetch in 6.2.1,
so correlate the counter with the daemon's fetch-timeout warning.

On 2027-01-02 a loopback Connect test delayed `FetchTask` by 5.5 seconds.
Runner 6.2.1 returned no task at the five-second deadline and received the
task in 5.5 seconds with the proposed configuration. This covers a slow
assignment RPC. The cause of intermittent production stalls is still open.
[Gitea task assignment](https://github.com/go-gitea/gitea/blob/v29.0.0/services/actions/task.go)
· [Runner polling](https://gitea.com/gitea/runner/src/tag/v6.2.1/internal/app/poll/poller.go)

Each native runner step can open separate `pods/exec` sessions to copy
scripts, run the command, and collect file commands and summaries. The
runner uses WebSocket v5 and closes the connection immediately after it
receives an exit status. API-mode transfers use this same path for archives.
6.2.1 can also stage a pinned Node.js runtime for JavaScript actions.
A loopback TLS test completed eight execs in approximately 12 ms on 5.4.1
and 11 ms on 6.2.1. The peer sent the exit status and kept all eight sockets
open. With 150 ms added before each status frame, both runs took about
1.22 seconds. This exercise did not reproduce the cluster delay.
[Runner exec client](https://gitea.com/gitea/runner/src/tag/v6.2.1/act/container/kubernetes_client.go)
· [Runner file transfer](https://gitea.com/gitea/runner/src/tag/v6.2.1/act/container/kubernetes.go)

After an approved Flux rollout, record queue-to-task-start time for an idle
runner, verify that four jobs run concurrently, and verify that a queued
fifth job starts after a slot opens. Retain the fetch-timeout warnings and
runner readiness reason if assignment stalls again. If step gaps recur,
run the same short shell-only workflow and a pinned checkout workflow on
each candidate. Measure the WebSocket upgrade, stdin EOF, first output,
exit-status frame and close separately from the controller's network path.
A host-side `kubectl exec` is a useful control. Use the same API endpoint
and stdin mode for transport comparisons. Keep job details and traces in
private operational records. Roll back the fetch change by reverting the core
ConfigMap edit in Git after draining jobs.

## Full-client toolchain image

The authoritative recipe and complete version locks are in the private
`github-dr/wowdecomp` repository at `Tools/CI/linux-toolchain/`. The image extends
the previous Ubuntu 26.04 amd64 runner manifest using signed Ubuntu snapshot
20261030T000000Z. Exact Debian versions include transitive dependencies; a second
lock records inherited Git/LFS/Node and local compiler/library versions. APT runs
only while assembling an intentionally updated image. Ordinary jobs verify
packages/versions offline before the unchanged four-profile builds and AppImage
packaging. There is no automatic rebuild for client source commits or schedules.

Publication uses an operator-only rootless BuildKit builder, a private Unix
socket, process sandboxing and a separate `write:package` credential. Ordinary CI
gets no builder, Docker socket, privileged execution or publication token. The
private Gitea image is promoted by digest in both `wowdecomp/config.yaml` and all
`wowdecomp/job-security.yaml` pins. The package is linked to the private client
repository. This is a pinned binary-package environment; no signed image
attestation or vulnerability-free claim is implied.

`secrets/wowdecomp-toolchain-pull.enc.yaml` holds the SOPS-encrypted
`read:package` credential in `wowdecomp-ci-jobs`. The job template names it in
`imagePullSecrets`. Kubelet can pull the image; the runner still cannot read
existing Secrets, and admission rejects mounting this registry credential as a
volume. No credential enters the image or client artifact. Rotate by promoting
an encrypted replacement, testing a pull, then revoking the old token.

Promotion sequence: publish and verify registry digest/amd64/private visibility;
review the client lock/provenance change and the matching infrastructure PR;
merge infrastructure after its required checks; drain jobs and let Flux update
the generated ConfigMap/controller; verify admission and a cold pull; then run
all four Linux profiles from the client PR. Pending CI is a handoff to the user,
not permission to bypass required checks. Keep the source revision, package-lock
hash, image digest, builder metadata and actual Actions checkout/run identities.

Rollback through Git after draining: restore the previous image and every
admission pin together, with matching client locks/provenance. Rolling back to
the original bare runner image also requires restoring the matching APT installer
and workflow from Git. Preserve registration/PVCs and the detached cache. Do not
add a runtime package-download fallback or weaken sanitizer/admission checks.

## Core job isolation

Talos also sets `kernel.yama.ptrace_scope=2`. LeakSanitizer cannot inspect its
threads under that restriction without SYS_PTRACE. Non-root containerd exec
drops effective capabilities; sanitizer job pods therefore use UID/GID 0 with
**only SYS_PTRACE**, no privilege escalation, RuntimeDefault seccomp and normal
private pod PID/network namespaces. Their emptyDirs use group 0 so tar can
extract runner inputs without granting CHOWN. No privileged container, host
PID/network, hostPath, API token or other added capability is allowed.

The new `gitea-jobs` namespace delegates these controls to the fail-closed
namespaced `gitea-job-security` Kyverno Policy. Its PSA admission label is
`privileged` because PSA cannot express the narrow exception; audit/warn remain
restricted. The policy still enforces the other restricted controls, one pinned
job image/container, resource declarations and only ephemeral/runner-Secret
volumes. Normal jobs must stay UID 1000. The explicit `dr-sanitizer` label selects
the bounded exception. `check-job-policy.py` verifies allowed normal/sanitizer
pods and rejects privileged mode, root in a normal job, host PID/path, tokens,
extra capabilities, unlabelled ptrace, missing drop-ALL, unconfined seccomp,
sidecars and unapproved images. Run it with `--server` to test actual admission.

Network isolation is limited by the existing Cilium `never` setting. Only run
trusted local code. A credential-free pod can still reach the trusted LAN and
cluster network; this is not an untrusted public pull-request build service.
Network policy enforcement is a separate platform change, outside this plan.

`ops/gitea/images/Dockerfile` builds Ubuntu 24.04 with Python 3.12, Clang 18,
sanitizer runtimes, CMake, Ninja, Git/LFS, Node 24.21.0 and X11/Wayland/SDL/Mesa/
Xvfb/xauth dependencies. Package inputs use a dated Ubuntu snapshot and the
image base is digest-pinned. The exact SDL Git archive requested by the project
is checksum-verified and unpacked into the image. `CMAKE_TOOLCHAIN_FILE`
copies SDL to each preset's expected `build/_deps/sdl3-src` location and sets
disconnected mode. Using `/opt` directly failed the source graph audit; its
permitted roots were preserved. The project's
compile, graph and sanitizer assertions are preserved. The `SDL_URL` build
argument can point to an off-host copy of that archive during recovery.

The image publishing workflow bootstraps through GitHub during normal
operation. Preserve the final image, base images, Node tarball, SDL archive,
APT package inputs and Dockerfiles independently; GHCR availability is not an
offline image distribution guarantee. An OCI export was also built locally
using a rootless builder without a host Docker daemon. Do not leave a builder
with process sandboxing disabled available for other users or untrusted jobs.

The adaptation generator reads all fourteen GitHub workflows, CMake presets
and every Porting script. It generates thirteen Linux job definitions, retaining
their Linux matrices and test commands. It removes package installation steps
because the immutable image provides the dependencies. It never changes the
GitHub repositories or runs Windows/macOS jobs in Linux containers. Source
checkouts and pinned action downloads use internal Gitea URLs. Gitea scans only
`.gitea/workflows`; original `.github/workflows` remain historical input.

Runner 5.2.4 compatibility patches support the upstream artifact v4 actions
used here. Keep `patch_actions: true`, cache v2 enabled, and the runner's cache
Service reachable from job pods. Actual upload/download tests remain acceptance
checks; see `operations.md` for the actual execution results.

## Native Windows

No available Windows host was verified. Provision a dedicated Windows Server
2022 x64 host with Visual Studio 2022 Build Tools, Desktop C++ workload, Windows
SDK, MSVC v143, CMake, Ninja, Python 3, Git/LFS, PowerShell 7 and Node.js. Use
the pinned Windows amd64 runner binary from the 5.2.4 release and verify its
published checksum. Register to `ci` with the **only** label
`windows-2022:host`. Install it as a service under an unprivileged build account
that has no administrator or cluster credentials. Restrict access to trusted
repositories because host jobs share that account's environment. Run
`Tools/Porting/Build-WindowsBaseline.ps1` without modifying its x64 generator,
tracked-library, signature or crash-logger assertions. Restore artifacts locally
and record an actual successful run before declaring coverage.

Create an unprivileged local account `giteaci` and `C:\GiteaRunner`, granting
only that account access to its `.runner` file. Download
`https://gitea.com/gitea/runner/releases/download/v5.2.4/gitea-runner-5.2.4-windows-amd64.exe`.
Verify `Get-FileHash -Algorithm SHA256` equals
`ec4df88c593289e24e7f93dea244f5867ebe9fabe8e542edc8b5e78c7d0b4166`.
Copy `ops/gitea/native/windows.yaml` and register as that account:

```powershell
cd C:\GiteaRunner
# Populate this environment variable securely from the ci organization runner
# registration token, then remove it after registration. Do not echo its value.
.\gitea-runner.exe --config windows.yaml register --no-interactive `
  --instance https://git.cooked.beer --name cooked-windows `
  --labels windows-2022:host
Remove-Item Env:GITEA_RUNNER_REGISTRATION_TOKEN
.\gitea-runner.exe --config windows.yaml daemon
```

For startup, create a Task Scheduler task for the `giteaci` account, running
whether logged in or not, with **highest privileges unchecked**, working
directory `C:\GiteaRunner`, executable `gitea-runner.exe` and arguments
`--config windows.yaml daemon`. Grant log-on-as-batch only as required. Do not
register a console binary directly as an unsupported Windows Service.

## Native Apple Silicon

No Apple Silicon host was verified. Provision real Apple hardware running
macOS 14, Xcode/Command Line Tools and its SDK, CMake, Ninja, Python 3, Git/LFS
and Node. Verify `uname -m` reports `arm64`. Install the checksum-verified Darwin
arm64 runner 5.2.4 and register **only** `macos-14:host` to `ci`. Run through a
dedicated launchd user account with no cloud or Kubernetes credentials. Match
`RUNNER_ARCH=ARM64`; the project's scripts verify both the host and each Mach-O
binary using `lipo`. Run the actual macos-arm64 presets. Cross compilation and
emulation do not satisfy this acceptance gate.

Download `gitea-runner-5.2.4-darwin-arm64` from the same release and verify
`shasum -a 256` equals
`d3b6375c1a38e7c56348f9d6e59afc7ed048bd749b3d050c37129bda8fea7467`.
As `giteaci`, place the executable and `ops/gitea/native/macos.yaml` in
`/Users/giteaci/runner`, with directory mode 0700. Register using
`GITEA_RUNNER_REGISTRATION_TOKEN` and:

```bash
./gitea-runner --config macos.yaml register --no-interactive \
  --instance https://git.cooked.beer --name cooked-apple-silicon \
  --labels macos-14:host
unset GITEA_RUNNER_REGISTRATION_TOKEN
./gitea-runner --config macos.yaml daemon
```

After the foreground test passes, install the supplied launchd plist under
`/Library/LaunchDaemons` as root:wheel mode 0644 and bootstrap it with
`sudo launchctl bootstrap system /Library/LaunchDaemons/beer.cooked.giteaci.plist`.
The daemon's `UserName` keeps execution under `giteaci`. Confirm its PATH sees
the required native compilers, SDK and Python before accepting work.

For either platform, copy only the original native matrix entries into a
reviewed `.gitea/workflows` adaptation in the writable harness. Use the local
pinned checkout/upload actions, source-read token and a Gitea URL reachable by
that host (cluster DNS is not a workstation DNS name). Keep the original native
test scripts, SDK/architecture/signature checks and artifact paths. Pre-stage
the checksum-verified SDL source archive from recovery inputs and supply its
native path through a local toolchain file while retaining the expected
`build/_deps/sdl3-src` audit path. Run every native matrix entry and restore its
artifact before changing the acceptance ledger from unavailable to verified.
