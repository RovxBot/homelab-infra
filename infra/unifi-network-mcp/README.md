# UniFi Network MCP

- Intended Wiki page — UniFi Network MCP
- Tracking — [MCP identity and access #2388](https://github.com/RovxBot/homelab-infra/issues/2388) and [homelab acceptance #2828](https://github.com/RovxBot/homelab-infra/issues/2828)
- Status — draft, with local HTTP transport evidence

This base prepares UniFi Network MCP as a private upstream for the existing Cloudflare MCP Portal. Owner-only access covers reads, configuration changes, disruptive operations and the upstream's gated data-erasing capabilities. The supported operations still depend on the controller firmware and the dedicated UniFi Network account's permissions. Confirm mode requires a preview token for writes. Configure human approval in the MCP client for changes. A preview token alone does not establish consent.

## Prepare the origin

1. Create a dedicated local UniFi Network identity scoped to the intended console and site with the Network role required for writes. Use a console integration key for operations that require it. Verify the console certificate fingerprint from a trusted LAN client.
2. Prepare the SOPS-managed Secret named `unifi-network-mcp` in the workload namespace. Its required keys are `controller-host`, `controller-username`, `controller-password`, `controller-tls-fingerprint` and `portal-bearer-token`. Add `controller-api-key` when the intended operation requires it. Generate a separate high-entropy Portal token of at least 32 characters. Keep all values in the approved secret workflow.
3. Use the existing private MCP DNS-01 pattern to provision `unifi-network-mcp-origin-tls` for the private origin hostname. Set up the private hostname route and resolver entry through the existing MCP tunnel.
4. Add reviewed policy rules for the dedicated tunnel identity to reach the service at TCP 8443 and for this workload to reach only the console at TCP 443. Validate actual gateway routing, source translation and TLS on both legs. The base currently denies all ingress and egress and is outside the production Flux graph.
5. Qualify the owner policy under #2388 before production onboarding. Register one bearer-authenticated MCP server with Gateway routing and the private HTTPS `/mcp` URL, assigning an explicit owner-only Entra Access policy to the server before attaching it to the shared Portal. Use the Portal token from the secret workflow. Follow the [Cloudflare private server setup](https://developers.cloudflare.com/cloudflare-one/access-controls/ai-controls/mcp-portals/#connect-a-private-mcp-server).

## Acceptance and recovery

- Render with `kustomize build infra/unifi-network-mcp`. On 31 December 2026, a local Python package smoke for version 0.64.2 rejected unauthenticated HTTP with 401 and accepted a bearer-authenticated MCP initialize in setup mode. Live controller authentication, image runtime, Cloudflare routing and authorization are pending.
- Verify direct access from LAN/WARP and unrelated pods is denied. Verify a request without the upstream bearer gets HTTP 401 on the allowed origin path.
- From ChatGPT and Codex, verify that the owner can list devices and sites. Test non-owner users, generic Code Mode, server toggles, and revocation of an active session. Record the effective policy and audit events before accepting write access.
- For the write smoke, use an owner-approved reversible fixture and a current recovery point. Verify that direct confirmation is rejected, approve the preview through the client, read back the result, then remove the fixture and verify removal.
- To contain the integration, detach the UniFi upstream from the Portal, block its private route and revoke its Portal token and UniFi credential. Revert the Flux activation through Git. This does not roll back UniFi configuration already applied. Use the controller's reviewed recovery procedure for those changes.
