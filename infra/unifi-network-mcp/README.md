# UniFi Network MCP

- Intended Wiki page — UniFi Network MCP
- Tracking — [UniFi Network management #2833](https://github.com/RovxBot/homelab-infra/issues/2833), [MCP identity and access #2388](https://github.com/RovxBot/homelab-infra/issues/2388) and [PR #2860](https://github.com/RovxBot/homelab-infra/pull/2860)
- Status — staging merged in PR #2860, with activation and live authorization qualification pending

The shared Cloudflare MCP Portal will use `https://unifi-network-mcp.internal.cooked.beer/mcp` through the existing private `cloudflared-mcp` connector. That connector's CoreDNS rewrites the name to the ClusterIP Service, which forwards TCP 443 to nginx on TCP 8443. nginx terminates TLS and proxies to the bearer-authenticated MCP listener on loopback. The pod reaches the controller at `192.168.1.1:443` using a separate pinned certificate. It has no DNS egress. Both UniFi Flux owners are suspended.

The initial workload exposes only `unifi_list_devices`. Use a dedicated local UniFi Network account with read-only rights on the intended site. The MCP allowlist, disabled meta-tools and read-only controller account apply even if the Portal is misconfigured. Confirm mode and mandatory preview tokens are configured for any later review of write access. A preview token confirms parameters. Human authorization is a separate requirement for every write, disruptive or erase operation.

## Controller authentication in 0.64.2

The tool manifest inside the pinned image specifies these credential requirements. Check the account permissions and firmware separately during live qualification.

| Network operation | Authentication |
| --- | --- |
| List firewall policies and zones, or read policy details | Either an API key or a local UniFi Network session, subject to controller support |
| Create, update, toggle or delete a firewall policy, or read and set V2 policy order | Dedicated local username and password |
| Create, update or delete a zone, or read and change Integration API policy ordering | Both the Integration API key and a dedicated local username and password |

For read-only onboarding use a dedicated local account scoped to the intended site, with a password-based login supported by the controller. Any later management role must also grant the intended site permissions and requires a separately approved change. The read-only workload receives the local session credentials. The API key stays in SOPS ciphertext at rest and has no container binding in this stage. Preserve independent controller management access.

## Credential enrollment

Enrollment is complete. The committed `secrets/unifi-network-mcp.enc.yaml` contains the enrolled credentials and the original 256-bit Portal bearer. Use that file for activation. The commands below document the enrollment procedure for reference. Run them only when enrollment is separately authorized, from the repo root on a trusted machine with the repo age key.

```sh
python3 infra/unifi-network-mcp/complete-secret.py
sops decrypt secrets/unifi-network-mcp.enc.yaml >/dev/null
```

Obtain the controller fingerprint from an independently trusted source, such as a previously verified console certificate. For a trusted certificate file, run `openssl x509 -in /path/to/trusted-console.pem -noout -fingerprint -sha256`. The enrollment command verifies the expected fingerprint against the certificate presented at `192.168.1.1:443` before asking for credentials. The LAN connection on 31 December 2026 returned a self-signed `unifi.local` leaf with SHA-256 fingerprint `AA:64:0C:91:8B:AE:6C:8F:25:28:2C:E2:BB:84:1C:95:BC:EA:7B:74:C2:D8:61:72:21:36:50:6B:BF:7C:AE:2C`. This is the observed value. Use the independently trusted source for the comparison.

The terminal prompts hide input. The script keeps plaintext in process memory and on the stdin pipe to SOPS. It preserves the existing bearer and replaces the file with ciphertext only after a successful encryption. Reuse the enrolled ciphertext from PR #2860 for activation. Use the approved secret workflow to transfer the bearer to Cloudflare after approval.

## Activate the private origin after owner approval

1. Have the Cloudflare DNS administrator create only the DNS-only ACME challenge CNAME `_acme-challenge.unifi-network-mcp.internal.cooked.beer` pointing to `unifi-network-mcp.samflix.win` in the existing validation zone. Verify the target is covered by the existing validation token. The issuer uses a namespace-local copy of that SOPS-managed token. Preserve private address resolution and leave public address records and public tunnel applications absent. The exact certificate SAN appears in Certificate Transparency.
2. Use a reviewed activation PR that sets both UniFi Flux owners to `suspend: false` and uses the existing encrypted input. Before merge, render the workload, certificates, shared connector and production composition from the reviewed checkout.

   ```sh
   (
     set -e
     for path in infra/unifi-network-mcp infra/unifi-network-mcp/certificates infra/cloudflared-mcp clusters/home; do
       kustomize build --load-restrictor LoadRestrictionsNone "$path" >/dev/null
     done
   )
   ```

3. After the approved activation commit reaches `main`, set `activation_sha` in your shell to its full commit SHA. Use the sequence below to reconcile the Git source and each Flux owner, waiting for the exact revision and Ready condition before continuing. If `main` has advanced, use a reviewed descendant SHA that retains the activation. [Flux GitRepository reconciliation](https://fluxcd.io/flux/components/source/gitrepositories/#triggering-a-reconcile) · [Flux Kustomization reconciliation](https://fluxcd.io/flux/components/kustomize/kustomizations/#triggering-a-reconcile)

   ```sh
   (
     set -e
     revision="main@sha1:${activation_sha:?Set activation_sha to the reviewed main commit SHA}"

     request_reconcile() {
       request="$(date +%s)"
       kubectl -n flux-system annotate "$1" --overwrite \
         reconcile.fluxcd.io/requestedAt="$request"
       kubectl -n flux-system wait "$1" \
         --for="jsonpath={.status.lastHandledReconcileAt}=$request" --timeout="$2"
     }

     reconcile_owner() {
       owner="kustomization.kustomize.toolkit.fluxcd.io/$1"
       request_reconcile "$owner" 15m
       kubectl -n flux-system wait "$owner" \
         --for="jsonpath={.status.lastAppliedRevision}=$revision" --timeout=15m
       kubectl -n flux-system wait "$owner" --for=condition=Ready --timeout=15m
       kubectl -n flux-system get "$owner"
     }

     source=gitrepository/flux-system
     request_reconcile "$source" 2m
     kubectl -n flux-system wait "$source" \
       --for="jsonpath={.status.artifact.revision}=$revision" --timeout=2m
     kubectl -n flux-system wait "$source" --for=condition=Ready --timeout=2m
     kubectl -n flux-system get "$source"

     reconcile_owner flux-system
     reconcile_owner cloudflared-mcp
     reconcile_owner unifi-network-mcp-certificates
     kubectl -n unifi-network-mcp wait --for=condition=Ready \
       issuer/unifi-network-mcp-acme certificate/unifi-network-mcp-origin-tls --timeout=10m
     reconcile_owner unifi-network-mcp
     kubectl -n cloudflared-mcp rollout status deployment/cloudflared-mcp --timeout=10m
     kubectl -n unifi-network-mcp rollout status deployment/unifi-network-mcp --timeout=5m
   )
   ```

4. Verify on both existing connector replicas that the rewritten name resolves to the UniFi ClusterIP and the origin's trusted HTTPS certificate matches the hostname. Use the approved diagnostic path and observed Cilium flow identities. Through the permitted connector path, a credential-free `GET /mcp` must return 401. With the stored upstream bearer supplied through a protected MCP client, initialize and verify the single allowed tool. Check the legitimate controller read at TCP 443, and verify that unrelated workload ingress, other controller ports and other egress destinations are denied. Confirm the existing private MCP routes still work. Preserve the independent controller management path.
5. After the origin checks pass, add an exact Tunnel Hostname route in Cloudflare **Networking → Routes** for `unifi-network-mcp.internal.cooked.beer` on the existing private MCP connector. Use `https://unifi-network-mcp.internal.cooked.beer/mcp` on port 443 with TLS verification and server-level Gateway routing. Review Gateway rules and demonstrate that direct public, LAN and ordinary WARP clients cannot reach the service before relying on the Portal's server policy. If the account cannot restrict the direct path to the approved Portal flow, leave UniFi unregistered and remove the route. A server-level MCP Access policy only governs the Portal path. [Cloudflare private hostname routing](https://developers.cloudflare.com/cloudflare-one/networks/routes/add-routes/#add-a-hostname-route) · [Private MCP servers](https://developers.cloudflare.com/cloudflare-one/access-controls/ai-controls/mcp-portals/#connect-a-private-mcp-server)

## Qualify effective owner-only Portal access

The 31 December 2026 read-only Cloudflare inventory found one Entra identity provider, one MCP Portal and no UniFi Access app, upstream or hostname route. This is baseline evidence. The following tests require an administrator, the owner and a separate non-owner test identity.

1. In **Zero Trust → Access controls → MCP Portals → MCP servers**, prepare the read-only UniFi server with the HTTPS URL, server-level Gateway routing and bearer authentication. Import the encrypted Secret's bearer via the approved credential workflow. Create the explicit server Access Allow for the owner's Entra identity before attaching the server to the shared Portal. Read back the exact policy, Entra tenant, immutable owner identity or owner-only group membership, effective Portal mapping and policy ordering. Check for broader Includes, bypass, Service Auth, alternative IdPs and overlap with existing Portal users. Require Entra MFA/Conditional Access through the approved login flow and verify it in Entra sign-in logs. Cloudflare server-level independent MFA is unavailable through the Portal.
2. Attach only the read-only upstream after the owner approves the test and the admin verifies the policy and the private path. Configure the Portal mapping with a default-disabled capability allowlist containing the single reviewed tool. Verify the discovery and authenticated read in both ChatGPT and Codex. Correlate Access, Portal and Gateway audit events with the Entra owner login.
3. With a different Entra user who can still use an existing Portal server, prove UniFi is absent from selection, discovery and warmup. In the same authenticated Portal session, try to select UniFi and invoke the known read through a direct MCP tool call and generic Code Mode search/execute. Require denial or inaccessible tool in each path, with audit evidence and no successful UniFi call. Verify any broader existing Portal Service Auth session also lacks UniFi access.
4. Have the administrator revoke the test owner's Access session and Portal OAuth grants. Replay the same already-authorized client's read without signing in again, then test its grant refresh. Require denial on both paths. Check any existing MCP session ID and repeat via generic Code Mode. Verify that a fresh owner login restores only the approved read. Record times, affected configuration revision, sanitized outcomes and relevant audit correlation IDs in #2388. Keep credentials and session tokens out of evidence. [Cloudflare session management](https://developers.cloudflare.com/cloudflare-one/access-controls/ai-controls/mcp-portals/#manage-portal-sessions)
5. Leave the read-only controls in place. Any future full-control registration requires explicit owner approval, a separate reviewed change and independent human authorization for each write. This qualification uses no UniFi mutations or management firewall changes.

## Local evidence

On 31 December 2026, all four Kustomize paths rendered. Focused assertions checked Flux suspension, the private hostname and certificate, the connector identity and the controller port restriction. The staged Secret and a disposable enrollment fixture passed SOPS encryption and decryption with the repository rule. The 0.64.2 Python package rejected unauthenticated HTTP, completed authenticated initialization and listed only `unifi_list_devices` with controller startup deferred for the fixture. The pinned nginx binary passed the TLS proxy readiness test with a local certificate and the probe rejected an untrusted certificate. The controller and Portal acceptance checks require the approved live activation above.

## Diagnose or contain failures

- Missing Secrets or keys appear in pod events as container configuration or mount errors. A rejected fingerprint or empty bearer produces a startup message with the field name or format. The MCP local HTTP probes require a 401. The readiness probe validates the certificate chain and SNI through nginx before requiring the same 401. TCP probes cover the nginx listener. A Ready origin still needs the authenticated controller read and both access-denial tests.
- For certificate failures, inspect Issuer, Certificate, Order and Challenge conditions and verify the delegated CNAME. For origin 502/526 or Cloudflare capability sync errors, inspect certificate/SNI, the connector's DNS and tunnel state, translated Cilium flows and filtered gateway status. An origin 401 with a Portal credential often indicates a mismatched bearer. A controller authentication or pin error requires rechecking the account/site or independently verified certificate. Use warning-level connector/proxy diagnostics and review any extracts for sensitive material before retaining them.
- On a failed authorization gate, detach the UniFi server, remove the exact private route and revoke the upstream bearer and dedicated account credential as appropriate. Revert workload activation through Git. Suspension alone pauses reconciliation and leaves already deployed resources in place. Use a reviewed Git change that scales down or removes the workload while its owner can reconcile. Verify independent controller management access afterward.
