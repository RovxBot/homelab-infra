# UniFi Network MCP

- Intended Wiki page — UniFi Network MCP
- Tracking — [MCP identity and access #2388](https://github.com/RovxBot/homelab-infra/issues/2388) and [draft PR #2860](https://github.com/RovxBot/homelab-infra/pull/2860)
- Status — implemented for review, with activation and live authorization qualification pending

The shared Cloudflare MCP Portal will use `https://unifi-network-mcp.internal.cooked.beer/mcp` through the existing private `cloudflared-mcp` connector. That connector's CoreDNS rewrites the name to the ClusterIP Service, which forwards TCP 443 to nginx on TCP 8443. nginx terminates TLS and proxies to the bearer-authenticated MCP listener on loopback. The pod reaches the controller at `192.168.1.1:443` using a separate pinned certificate. It has no DNS egress. Both UniFi Flux owners are suspended.

The initial workload exposes only `unifi_list_devices`. Use a dedicated local UniFi Network account with read-only rights on the intended site. The MCP allowlist, disabled meta-tools and read-only controller account apply even if the Portal is misconfigured. Confirm mode and mandatory preview tokens are configured for any later review of write access. A preview token confirms parameters. Human authorization is a separate requirement for every write, disruptive or erase operation.

## Prepare the encrypted input

1. Verify independent controller management access from a trusted LAN client. Obtain the controller certificate fingerprint through an independently trusted console or certificate source. Compare it with the certificate presented over the intended LAN path. Stop on a mismatch.

   ```sh
   openssl s_client -connect 192.168.1.1:443 </dev/null 2>/dev/null |
     openssl x509 -noout -fingerprint -sha256
   ```

2. From the repo root on the operator's trusted machine, produce `secrets/unifi-network-mcp.enc.yaml` with the repo SOPS age recipient. Enter the independently verified fingerprint and read-only account credentials at the prompts. The snippet generates an independent 256-bit MCP bearer and sends plaintext to SOPS via stdin. Start with a new output path for initial onboarding. Keep the bearer in the approved secret workflow for Portal registration and disable shell tracing for all credential operations.

   ```sh
   umask 077
   python3 - <<'PY'
   import getpass
   import json
   import pathlib
   import re
   import secrets
   import subprocess

   target = pathlib.Path("secrets/unifi-network-mcp.enc.yaml")
   if target.exists():
       raise SystemExit("Encrypted Secret already exists")
   username = getpass.getpass("Read-only UniFi username: ")
   password = getpass.getpass("UniFi password: ")
   fingerprint = getpass.getpass("Verified SHA-256 fingerprint (hex): ").replace(":", "")
   if not username.strip() or not password.strip() or not re.fullmatch(r"[0-9a-fA-F]{64}", fingerprint):
       raise SystemExit("Missing credentials or invalid SHA-256 fingerprint format")
   document = {
       "apiVersion": "v1",
       "kind": "Secret",
       "metadata": {"name": "unifi-network-mcp", "namespace": "unifi-network-mcp"},
       "type": "Opaque",
       "stringData": {
           "controller-username": username,
           "controller-password": password,
           "controller-tls-fingerprint": fingerprint.lower(),
           "portal-bearer-token": secrets.token_hex(32),
       },
   }
   encrypted = subprocess.run(
       ["sops", "encrypt", "--filename-override", str(target),
        "--input-type", "json", "--output-type", "yaml"],
       input=json.dumps(document).encode(), stdout=subprocess.PIPE, check=True,
   )
   with target.open("xb") as output:
       output.write(encrypted.stdout)
   PY
   sops decrypt secrets/unifi-network-mcp.enc.yaml >/dev/null
   ```

   Add `../../secrets/unifi-network-mcp.enc.yaml` to `infra/unifi-network-mcp/kustomization.yaml` under `resources` in the activation PR. Use the operator's age key to verify the file decrypts and commit only the encrypted YAML. The app fails at startup if the pin or bearer format is invalid and Kubernetes blocks startup if a required Secret key is absent. Optional `controller-api-key` is unnecessary for this read-only smoke.

## Activate the private origin after owner approval

1. Have the Cloudflare DNS administrator create only the DNS-only ACME challenge CNAME `_acme-challenge.unifi-network-mcp.internal.cooked.beer` pointing to `unifi-network-mcp.samflix.win` in the existing validation zone. Verify the target is covered by the existing validation token. The issuer uses a namespace-local copy of that SOPS-managed token. Preserve private address resolution and leave public address records and public tunnel applications absent. The exact certificate SAN appears in Certificate Transparency.
2. Use a reviewed activation PR with the encrypted input and both UniFi Flux owners changed to `suspend: false`. Before merge, render the workload, certificates, shared connector and production composition from the reviewed checkout.

   ```sh
   (
     set -e
     for path in infra/unifi-network-mcp infra/unifi-network-mcp/certificates infra/cloudflared-mcp clusters/home; do
       kustomize build --load-restrictor LoadRestrictionsNone "$path" >/dev/null
     done
   )
   ```

3. After the approved activation commit reaches `main`, reconcile and check the exact revision and conditions. Both workloads need the intended conditions before Portal onboarding.

   ```sh
   flux reconcile kustomization flux-system -n flux-system --with-source
   flux reconcile kustomization cloudflared-mcp -n flux-system
   flux reconcile kustomization unifi-network-mcp-certificates -n flux-system
   kubectl -n unifi-network-mcp wait --for=condition=Ready \
     issuer/unifi-network-mcp-acme certificate/unifi-network-mcp-origin-tls --timeout=10m
   flux reconcile kustomization unifi-network-mcp -n flux-system
   kubectl -n cloudflared-mcp rollout status deployment/cloudflared-mcp --timeout=10m
   kubectl -n unifi-network-mcp rollout status deployment/unifi-network-mcp --timeout=5m
   ```

4. Verify on both existing connector replicas that the rewritten name resolves to the UniFi ClusterIP and the origin's trusted HTTPS certificate matches the hostname. Use the approved diagnostic path and observed Cilium flow identities. Through the permitted connector path, a credential-free `GET /mcp` must return 401. With the stored upstream bearer supplied through a protected MCP client, initialize and verify the single allowed tool. Check the legitimate controller read at TCP 443, and verify that unrelated workload ingress, other controller ports and other egress destinations are denied. Confirm the existing private MCP routes still work. Preserve the independent controller management path.
5. In Cloudflare **Networking → Routes**, add an exact Tunnel Hostname route for `unifi-network-mcp.internal.cooked.beer` on the existing private MCP connector. Use the private HTTPS URL on port 443 with TLS verification. Review Gateway rules and demonstrate that direct public, LAN and ordinary WARP clients cannot reach the service before relying on the Portal's server policy. If the account cannot restrict the direct path to the approved Portal flow, leave UniFi unregistered and remove the route. A server-level MCP Access policy only governs the Portal path. [Cloudflare private hostname routing](https://developers.cloudflare.com/cloudflare-one/networks/routes/add-routes/#add-a-hostname-route) · [Private MCP servers](https://developers.cloudflare.com/cloudflare-one/access-controls/ai-controls/mcp-portals/#connect-a-private-mcp-server)

## Qualify effective owner-only Portal access

The 31 December 2026 read-only Cloudflare inventory found one Entra identity provider, one MCP Portal and no UniFi Access app, upstream or hostname route. This is baseline evidence. The following tests require an administrator, the owner and a separate non-owner test identity.

1. In **Zero Trust → Access controls → MCP Portals → MCP servers**, prepare the read-only UniFi server with the HTTPS URL, server-level Gateway routing and bearer authentication. Import the encrypted Secret's bearer via the approved credential workflow. Create the explicit server Access Allow for the owner's Entra identity before attaching the server to the shared Portal. Read back the exact policy, Entra tenant, immutable owner identity or owner-only group membership, effective Portal mapping and policy ordering. Check for broader Includes, bypass, Service Auth, alternative IdPs and overlap with existing Portal users. Require Entra MFA/Conditional Access through the approved login flow and verify it in Entra sign-in logs. Cloudflare server-level independent MFA is unavailable through the Portal.
2. Attach only the read-only upstream after the owner approves the test and the admin verifies the policy and the private path. Configure the Portal mapping with a default-disabled capability allowlist containing the single reviewed tool. Verify the discovery and authenticated read in both ChatGPT and Codex. Correlate Access, Portal and Gateway audit events with the Entra owner login.
3. With a different Entra user who can still use an existing Portal server, prove UniFi is absent from selection, discovery and warmup. In the same authenticated Portal session, try to select UniFi and invoke the known read through a direct MCP tool call and generic Code Mode search/execute. Require denial or inaccessible tool in each path, with audit evidence and no successful UniFi call. Verify any broader existing Portal Service Auth session also lacks UniFi access.
4. Have the administrator revoke the test owner's Access session and Portal OAuth grants. Replay the same already-authorized client's read without signing in again, then test its grant refresh. Require denial on both paths. Check any existing MCP session ID and repeat via generic Code Mode. Verify that a fresh owner login restores only the approved read. Record times, affected configuration revision, sanitized outcomes and relevant audit correlation IDs in #2388. Keep credentials and session tokens out of evidence. [Cloudflare session management](https://developers.cloudflare.com/cloudflare-one/access-controls/ai-controls/mcp-portals/#manage-portal-sessions)
5. Leave the read-only controls in place. Any future full-control registration requires explicit owner approval, a separate reviewed change and independent human authorization for each write. This qualification uses no UniFi mutations or management firewall changes.

## Local evidence

On 31 December 2026, all four Kustomize paths rendered. Focused assertions checked Flux suspension, the private hostname and certificate, the connector identity and the controller port restriction. A disposable Secret passed SOPS encryption and decryption with the repository rule. The 0.64.2 Python package rejected unauthenticated HTTP, completed authenticated initialization and listed only `unifi_list_devices` with controller startup deferred for the fixture. The pinned nginx binary passed the TLS proxy readiness test with a local certificate and the probe rejected an untrusted certificate. The controller and Portal acceptance checks require the approved live activation above.

## Diagnose or contain failures

- Missing Secrets or keys appear in pod events as container configuration or mount errors. A rejected fingerprint or empty bearer produces a startup message with the field name or format. The MCP local HTTP probes require a 401. The readiness probe validates the certificate chain and SNI through nginx before requiring the same 401. TCP probes cover the nginx listener. A Ready origin still needs the authenticated controller read and both access-denial tests.
- For certificate failures, inspect Issuer, Certificate, Order and Challenge conditions and verify the delegated CNAME. For origin 502/526 or Cloudflare capability sync errors, inspect certificate/SNI, the connector's DNS and tunnel state, translated Cilium flows and filtered gateway status. An origin 401 with a Portal credential often indicates a mismatched bearer. A controller authentication or pin error requires rechecking the account/site or independently verified certificate. Use warning-level connector/proxy diagnostics and review any extracts for sensitive material before retaining them.
- On a failed authorization gate, detach the UniFi server, remove the exact private route and revoke the upstream bearer and dedicated account credential as appropriate. Revert workload activation through Git. Suspension alone pauses reconciliation and leaves already deployed resources in place. Use a reviewed Git change that scales down or removes the workload while its owner can reconcile. Verify independent controller management access afterward.
