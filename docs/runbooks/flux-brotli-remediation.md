# Flux kustomize-controller Brotli remediation

- Proposed Wiki destination **Flux bootstrap maintenance**
- Tracking [#2636](https://github.com/RovxBot/homelab-infra/issues/2636)
- Status **blocked** pending an upstream image in the compatible generation

On 20 December 2026 read-only workload diagnostics confirmed that the running
kustomize-controller uses
`ghcr.io/fluxcd/kustomize-controller:v1.9.1@sha256:ae1a90c0c76d518618c5e2a64b82b6476c8213aa7a2b17ec8b94828f0230a6b8`.
The index selects linux/amd64 manifest
`sha256:379a890324df6345cc04c93496f99a7e89ae25c36f697e01ed86317c9a94888d`.
The manifest's config digest matches the live container status image.
The registry filesystem APK database confirms Alpine 3.23 and
`brotli-libs 1.2.0-r0`. The fixed package is `1.2.1-r0`.
[CISA KEV](https://www.cisa.gov/known-exploited-vulnerabilities-catalog) ·
[Alpine security tracker](https://security.alpinelinux.org/vuln/CVE-2026-111497)

## Compatible release gate

The linux/amd64 filesystems for upstream controller tags v1.9.1 through v1.9.6
all contain `brotli-libs 1.2.0-r0`. The v1.9.6 index is
`sha256:2ebeaa341da77d52b6abbbba5efcee0450d47f8b42f0e6f33b08f9020262d606`.
The first published Flux 2.10 bundle uses a patched controller,
`ghcr.io/fluxcd/kustomize-controller:v1.10.1@sha256:37db29b25dae35b881a5e064acedb0cc954442da453a39eaa0eab7a90dbecc4e`.
Its linux/amd64 manifest
`sha256:641ce1625e648f883d44765affbe44bcef8ed7e0c334f03761bcf5c36561eedb`
contains `brotli-libs 1.2.1-r0`. Flux 2.10 requires Kubernetes 1.35.2 or
newer on its oldest supported minor. The observed kubelets run 1.34.1.
Keep the current matched Flux bundle and request a supported 2.9 rebuild
from upstream. A separately approved Kubernetes and Flux upgrade remains a
fallback. [Flux 2.9.6](https://github.com/fluxcd/flux2/releases/tag/v2.9.6) ·
[Flux 2.10.0 compatibility](https://github.com/fluxcd/flux2/releases/tag/v2.10.0)

## Scan comparison

Trivy 0.77.0 scanned the old and first patched Flux bundle's controller
platform digests against the database updated 20 December 2026 at 01:19 UTC.
The deployed image has seven critical package matches across
CVE-2026-111497, CVE-2026-60002 and CVE-2026-123158. The incompatible v1.10.1
candidate clears the first two and retains three OpenSSH client package matches
for CVE-2026-123158. It also has 36 high, 37 medium, 14 low and one unknown
package match. The candidate findings are independent of StackRox. The
deployed controller retains its current findings until a compatible rollout.

## Exposure while waiting

The deployed controller binary is statically linked. Its normal reconciliation
path fetches a digest-checked artifact published by source-controller. The image
also contains Git's HTTP helper and libcurl, so the OS package remains relevant
if an ancillary HTTPS client handles an untrusted compressed response. The
current Flux overlay disallows remote bases and cross-namespace references.
The checked path establishes no direct untrusted Brotli decode path into the
controller. Keep those restrictions in place, limit write access to approved
repository and Flux source owners, and defer onboarding new untrusted sources.
[Controller source](https://github.com/fluxcd/kustomize-controller/blob/v1.9.1/internal/controller/kustomization_controller.go) ·
[Flux overlay](https://github.com/RovxBot/homelab-infra/blob/main/clusters/home/flux-system/kustomization.yaml)

## Promotion and rollback

When upstream publishes a compatible candidate, use the matching generated Flux
bundle or its supported refresh and pin all controller references. Check the
linux/amd64 APK inventory, scan the exact platform digest and compare the
baseline critical findings. Validate the digest guard and Flux render before
review. After owner-approved reconciliation, confirm Flux readiness, the live
controller digest and a fresh StackRox scan before marking remediation complete.

For a compatible refresh that fails rollout, review a Git revert restoring the
previous generated bundle and image pins. Verify Flux can apply the revert and
the controller becomes Ready on the prior digest. If the controller cannot
self-reconcile, escalate to the owner for the Flux bootstrap recovery procedure.
Restoring the old image restores the CVE exposure.
