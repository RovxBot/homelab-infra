# Homepage Assets image recovery and promotion

- Intended Wiki destination [Homepage](https://github.com/RovxBot/homelab-infra/wiki/Homepage)
- Tracking [#2636](https://github.com/RovxBot/homelab-infra/issues/2636)
- Status **implemented in PR, production verification pending**

## Build and verify

The [Homepage Assets image workflow](https://github.com/RovxBot/homelab-infra/blob/main/.github/workflows/homepage-assets-image.yml)
builds the checked-in JPEG and NGINX configuration against the digest-pinned
upstream base. For a same-repository PR it checks the decoded JPEG bytes,
content type and missing root path with a read-only container, then publishes
the tested image and uploads the exact pull reference as `homepage-assets-image`.
Promote the tested reference from that artifact after a digest-specific scan.
Future builds can repeat the same inputs. The deployment uses the verified
digest from the selected build.

The [20 December 2026 build](https://github.com/RovxBot/homelab-infra/actions/runs/50588036278)
used source revision `0737752a204b377eb2d5352f680447ca62b76ddc` and
`nginx/nginx-unprivileged:1.31-alpine@sha256:49e1d0154e09907c0042c8ac6c48b760c3f1a36d0859bbe29be7738134d794b8`.
The upstream publisher moved to the `nginx` Docker Hub namespace.
[NGINX Unprivileged image documentation](https://github.com/nginx/docker-nginx-unprivileged)

| linux/amd64 image | Installed Alpine Brotli | Trivy critical matches |
| --- | --- | --- |
| `ghcr.io/rovxbot/homepage-assets@sha256:74a4f0561a401ba16de6804adbc51a05298615ce14679b6d4bbdc4d9927edcbb` | `1.2.0-r1` | CVE-2026-111497 |
| `ghcr.io/rovxbot/homepage-assets@sha256:dc1fccf1b163a9ed54ceb438a0402ef38b56905b01df31066730d8779022cb28` | `1.2.1-r0` | Zero |

The old image reference and config digest were confirmed through read-only
workload diagnostics. APK versions came from the exported registry filesystems.
Trivy 0.77.0 scanned both registry digests with the same database updated
20 December 2026 at 01:19 UTC. The candidate has nine high package matches
covering three BusyBox CVEs (CVE-2026-124747, CVE-2026-140044 and
CVE-2026-38754), plus seven medium and three low matches. The supplied
StackRox excerpt lists the Brotli CVE. Full StackRox comparison is pending.

## Exposure

An existing Cloudflare tunnel forwards the Homepage assets route to the service.
The NGINX origin serves one baked JPEG and returns 404 for other paths. Its
configuration has no request decompression, upload or proxy handler. Inspection
of the deployed image found no Brotli module or direct Brotli dependency in
the NGINX executable. The installed decoder is a transitive OS dependency.
This review found no path from an untrusted request to that decoder in the
configured static route.

## Production acceptance and rollback

After approval and normal Flux reconciliation, verify the new running image
digest, Deployment readiness, an exact JPEG byte match through the Service and
the existing tunnel route, and a fresh StackRox scan for the deployed digest.
Keep the remediation issue open through acceptance.

If rollout fails, review a Git revert that restores the previous image pin.
Allow Flux to reconcile, then verify readiness and the JPEG through the same
paths. The old digest restores exposure to CVE-2026-111497.
