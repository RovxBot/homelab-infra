# UniFi Network MCP

- Intended Wiki page — UniFi Network MCP
- Tracking — [UniFi Network management #2833](https://github.com/RovxBot/homelab-infra/issues/2833), [MCP identity and access #2388](https://github.com/RovxBot/homelab-infra/issues/2388) and [homelab completion epic #2828](https://github.com/RovxBot/homelab-infra/issues/2828)
- Status — Initial device inventory live. Management expansion implemented in Git for review. Owner-only authorization and management activation are pending.

## Live connectivity evidence

On 31 December 2026, ChatGPT retrieved all seven adopted devices with `unifi_list_devices` through the shared Cloudflare MCP Portal following deployment of [PR #2860](https://github.com/RovxBot/homelab-infra/pull/2860) and [PR #2861](https://github.com/RovxBot/homelab-infra/pull/2861). The successful read followed a Geo Block policy correction scoped to MCP Portal traffic for `unifi-network-mcp.internal.cooked.beer` and the exact `/mcp` path. This records the reported positive owner path. Effective authorization evidence belongs in [#2388](https://github.com/RovxBot/homelab-infra/issues/2388).

The Portal reaches `https://unifi-network-mcp.internal.cooked.beer/mcp` through the existing private `cloudflared-mcp` connector. Connector CoreDNS rewrites the name to the ClusterIP Service. nginx terminates TLS and forwards to the bearer-authenticated loopback listener. The pod reaches the controller at the Management VLAN99 gateway, `10.70.99.1:443` with a separate pinned certificate and has no DNS egress.

## Management tool scope and controller permissions

The [workload](workload.yaml) is the source of truth for the 39 explicit capabilities. The 30 reads cover network and VLAN configuration, zones, firewall policies and groups, ordering, clients, devices, switch ports, and connectivity evidence from health, routes, mDNS and traffic flows. The nine writes cover policy creation, updates, toggling, deletion, both ordering APIs, and zone creation, updates and deletion. Network-to-zone assignments use the controller UI under their own reviewed change because the image implements them through a general network update that can also change DHCP, WAN, VLAN and IPv6 configuration.

The allowlist was checked against the 224 entries in `unifi_network_mcp/tools_manifest.json` extracted from the pinned 0.64.2 image. The Linux amd64 manifest is `sha256:1a7fd12e8f98a837eb29dbf8d9562af9290bbf0656674e02d39317a0540df2f6`. Meta-tools, device resets and removal, firmware upgrades, network writes and other unrelated mutations are excluded. The data-erasure gate stays off. The pinned release classifies firewall policy and zone deletion as ordinary delete actions.

The 31 December 2026 local checks rendered the UniFi workload and certificate roots, the shared connector and the home composition. A loopback 0.64.2 fixture with controller startup deferred listed exactly the 39 configured tools and advertised `confirm` and `preview_token` on all nine writes.

| Network operation | Authentication in 0.64.2 |
| --- | --- |
| Network, device and firewall inventory | Per-tool. Some reads accept either credential. Switch-port, firewall group and health diagnostics require a local session. |
| Create, update, toggle or delete V2 firewall policies, or read and set V2 policy order | Dedicated local username and password |
| Create, update or delete firewall zones, or read and change Integration API policy ordering | Integration API key and dedicated local username and password |

Bind the existing encrypted `controller-api-key` from Secret `unifi-network-mcp` as `UNIFI_NETWORK_API_KEY`. Use the local Network Integration API key from **UniFi Network → Integrations**. Keep the existing dedicated password-based local account and scope it to the intended site and the Network application. For management, grant the narrowest site role that can manage firewall policies, zones and order. If the console offers only Network View Only and Full Management for these actions, use site-scoped Network Full Management. Confirm the effective role and Integration API permissions on the installed firmware before activation. Keep the account read-only until the authorization gate passes. Preserve a separate controller management login and recovery path. [UniFi administrator roles](https://help.ui.com/hc/en-us/articles/28692158912279-Adding-Admins-in-UniFi) · [UniFi local Integration API](https://help.ui.com/hc/en-us/articles/30076656117655-Getting-Started-with-the-Official-UniFi-API)

Use the matching read and write pair for ordering. `unifi_get_firewall_policy_order` and `unifi_set_firewall_policy_order` use V2 IDs from the controller. `unifi_get_firewall_policy_ordering` and `unifi_reorder_firewall_policies` use Integration API UUIDs. Keep the complete current order for the exact zone pair, including the split around system rules. Capture read-back and the pre-change order for any separately approved policy batch in #2833.

Use `confirm=false` to obtain a preview. A confirmed call requires the preview token and the same arguments. Obtain explicit human approval of the exact change before submitting `confirm=true`. Confirm mode and tokens bind the call to a preview. The Portal Access policy governs identity and the operator authorizes the change.

## Gate the rollout and Portal write enablement

1. **Before merging the workload expansion**, have the Cloudflare administrator read back the existing UniFi server Access application and the shared Portal's UniFi mapping. Require an explicit Allow for the owner's Entra identity or verified owner-only group. Check tenant, policy ordering, group membership, broader Includes, bypass, Service Auth and alternate IdPs. Verify Entra MFA and Conditional Access in the owner sign-in evidence. Keep the existing private route, verified TLS, server-level Gateway routing and bearer. Verify policy coverage of the direct path from existing evidence or test any outstanding direct-origin denial cases.
2. Set `default_disabled: true` on the UniFi server-to-Portal mapping and explicitly enable only the existing `unifi_list_devices` capability at this stage. If updating the Portal API's `servers` array, preserve every other server and its mapping fields because the update replaces the array. Keep the Geo Block exception scoped to the existing Portal flow, hostname and path. [Cloudflare capability allowlists](https://developers.cloudflare.com/cloudflare-one/access-controls/ai-controls/mcp-portals/#use-an-allowlist-pattern)
3. With writes still disabled in the Portal, use a separate non-owner Entra identity that can use another shared Portal server. Verify UniFi is denied in server selection, toggle, discovery and warmup, direct MCP invocation of the known read, and generic Code Mode search and execute. Check any existing Portal Service Auth grant for the same denial. Verify the owner read in Codex where parity is still outstanding. Revoke a tested owner Access session and Portal OAuth grant, then verify the existing MCP session and grant refresh cannot read, including via Code Mode. Verify a fresh owner login restores the approved read. Record sanitized outcomes and audit correlation IDs in #2388. The reported ChatGPT read covers the positive connectivity baseline. [Cloudflare session management](https://developers.cloudflare.com/cloudflare-one/access-controls/ai-controls/mcp-portals/#manage-portal-sessions)
4. After the reviewed revision rolls out, select **MCP servers → UniFi → Sync capabilities**. Read back the default-disabled mapping and match the discovered names to the workload allowlist. Enable the reviewed reads on that mapping. With writes still disabled, verify they are inaccessible to the owner through standard discovery and Code Mode, including attempted invocation with `confirm=false`, and repeat the non-owner denial checks against the expanded read scope. [Cloudflare capability sync](https://developers.cloudflare.com/cloudflare-one/access-controls/ai-controls/mcp-portals/#synchronize-the-mcp-server)
5. Require the #2388 owner-only evidence and explicit owner approval before granting the account its management role or enabling the nine write capabilities. Apply those capabilities only to the reviewed UniFi mapping. With the owner, verify write tool discovery and preview schema through the approved client paths. Any actual firewall or zone mutation belongs to the separately authorized #2833 change procedure. If any gate fails, keep writes disabled or detach the UniFi mapping.

## Reconcile the reviewed workload revision

Run after the rollout gate and merge. Set `management_sha` to the full reviewed commit SHA on `main`, or the SHA of a reviewed descendant that retains the change. The workload owner consumes this revision directly from the existing Git source.

```sh
(
  set -e
  revision="main@sha1:${management_sha:?Set management_sha to the reviewed main commit SHA}"

  request_reconcile() {
    request="$(date +%s)"
    kubectl -n flux-system annotate "$1" --overwrite \
      reconcile.fluxcd.io/requestedAt="$request"
    kubectl -n flux-system wait "$1" \
      --for="jsonpath={.status.lastHandledReconcileAt}=$request" --timeout="$2"
  }

  source=gitrepository/flux-system
  request_reconcile "$source" 2m
  kubectl -n flux-system wait "$source" \
    --for="jsonpath={.status.artifact.revision}=$revision" --timeout=2m
  kubectl -n flux-system wait "$source" --for=condition=Ready --timeout=2m

  owner=kustomization.kustomize.toolkit.fluxcd.io/unifi-network-mcp
  request_reconcile "$owner" 15m
  kubectl -n flux-system wait "$owner" \
    --for="jsonpath={.status.lastAppliedRevision}=$revision" --timeout=15m
  kubectl -n flux-system wait "$owner" --for=condition=Ready --timeout=15m
  kubectl -n unifi-network-mcp rollout status deployment/unifi-network-mcp --timeout=5m
)
```

## Accept the VLAN99 controller endpoint

The gateway serves the [local UniFi Network API](https://help.ui.com/hc/en-us/articles/30076656117655-Getting-Started-with-the-Official-UniFi-API) over HTTPS on Management VLAN99. From Admin VLAN, the enrolled TLS pin matched before credentials were sent. The Integration sites endpoint returned HTTP 401 without a key and HTTP 200 with the enrolled key. The dedicated local account logged in and read its sites over the same pinned endpoint. A read-only request from the node hosting the MCP pod also reached the endpoint and returned HTTP 401 without credentials.

After the reviewed merge, reconcile the UniFi owner using the procedure above. Confirm the Deployment is Ready at the reviewed revision and that the owner can list devices through the existing private Portal. Confirm a read that uses the Integration API as well if exposed under the approved Portal mapping. The workstation and node checks do not cover pod policy or the Portal route.

If rollout or either API path fails, revert the endpoint change through GitOps and reconcile. The existing VLAN1 gateway and TCP 443 egress are available for rollback until the owner accepts the VLAN99 endpoint in [#2834](https://github.com/RovxBot/homelab-infra/issues/2834). Retire the VLAN1 egress allowance separately after acceptance.

## Credential enrollment

Enrollment is complete. The committed `secrets/unifi-network-mcp.enc.yaml` contains the enrolled credentials and the original 256-bit Portal bearer. The commands below document the enrollment procedure for reference. Run them only when enrollment is separately authorized, from the repo root on a trusted machine with the repo age key.

```sh
python3 infra/unifi-network-mcp/complete-secret.py
sops decrypt secrets/unifi-network-mcp.enc.yaml >/dev/null
```

Obtain the controller fingerprint from an independently trusted source, such as a previously verified console certificate. For a trusted certificate file, run `openssl x509 -in /path/to/trusted-console.pem -noout -fingerprint -sha256`. The enrollment command verifies the expected fingerprint against the certificate presented at `10.70.99.1:443` before asking for credentials. The VLAN99 and legacy gateway connections returned a self-signed `unifi.local` leaf with SHA-256 fingerprint `AA:64:0C:91:8B:AE:6C:8F:25:28:2C:E2:BB:84:1C:95:BC:EA:7B:74:C2:D8:61:72:21:36:50:6B:BF:7C:AE:2C`. This is the observed value. Use the independently trusted source for the comparison.

The terminal prompts hide input. The script keeps plaintext in process memory and on the stdin pipe to SOPS. It preserves the existing bearer and replaces the file with ciphertext only after a successful encryption. Use the approved secret workflow for any future bearer transfer to Cloudflare.

## Contain or roll back management access

- Disable the UniFi write capabilities on the shared Portal mapping and verify the denial in existing sessions. Detach UniFi and revoke the affected Portal grants and upstream bearer if capability controls fail. Restore the controller account's read-only role and revoke the Integration API key if required by the incident.
- Revert the management workload through a reviewed Git change and reconcile the revert with the commands above. Suspending reconciliation leaves the running workload in place. Verify owner access with the baseline read and maintain independent controller management access.
- Reverting the workload affects tool exposure. Use the separately captured UniFi configuration and rule order from #2833 to recover any previously approved controller change.
