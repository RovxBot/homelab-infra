# Zabbix MCP read-only access

Proposed Wiki destination: Zabbix monitoring / MCP access. Tracking: [#2470](https://github.com/RovxBot/homelab-infra/issues/2470), [#2472](https://github.com/RovxBot/homelab-infra/issues/2472), [#2139](https://github.com/RovxBot/homelab-infra/issues/2139). Status: implementation candidate; production acceptance pending.

The pinned official Zabbix 8.0.0 MCP server uses the explicit first-match tool allowlist in `zabbix_mcp_server.conf`. Keep the final `DenyTool=*`. Do not broaden this owner-only bootstrap to other identities until tier isolation is qualified. The API role independently limits methods and host group access; an MCP allowlist is not a replacement for API authorization.

| MCP tool | Zabbix API method |
| --- | --- |
| hostgroup_get | hostgroup.get |
| host_get | host.get |
| problem_get | problem.get |
| template_get | template.get |
| item_get | item.get |
| lld_get | discoveryrule.get |
| history_get | history.get |
| trigger_get | trigger.get |

Official [8.0 tool catalog](https://www.zabbix.com/documentation/8.0/en/manual/concepts/mcp_server/tools) and [security guidance](https://www.zabbix.com/documentation/8.0/en/manual/concepts/mcp_server). Native MCP does not expose dashboard or trend methods; keep them denied and qualify any future narrowly scoped adapter separately. Do not enable macro, interface, maintenance or problem mutation tools in this change.

## Qualification and rollback

- Require the Private Zabbix MCP CI job against the pinned vendor binary and disposable API to pass, including exact catalog, successful bounded reads, rejected writes and excluded reads, authentication, private routing and TLS tests. Do not merge on a documentation-only tool catalog.
- Before merge, confirm the existing owner-only host group scope and API role are appropriate for item definitions, discovery rules and history. Vendor guidance warns these can expose credentials or sensitive log/text values. Keep secrets out of item keys and ordinary macros; use secret macros where supported. Limit queries to relevant hosts/items, request numeric history only for monitoring verification, never disclose sensitive returned data. These are operational restrictions, not server-enforced numeric-only filtering. If host groups include sensitive logs or credentials not suitable for this access, narrow the API identity or withhold the affected tools.
- After reviewed manual merge, confirm Flux reconciliation and the Zabbix MCP Deployment Ready. Refresh portal/client tool discovery. Verify eight reads with small limits and a recent numeric item history window (up to seven days supported; use correct value type). Treat empty, truncated or stale results as incomplete evidence, not healthy. Confirm denied operations and unauthorized host groups using safe fixtures; no production writes.
- Keep bearer credentials private. No changes to TLS, Cilium, service routing, token storage, resource budgets or identity tiers are part of this change. No dashboard write permission.
- Roll back through reviewed Git revert of the allowlist and tests, reconcile, refresh tool discovery and verify the original three reads. If access needs urgent containment, revoke the affected API methods/token using the owner-approved process; do not wait for GitOps or assume cached client tool discovery is authorization.

Security monitoring remains under #2139; this expansion is a read-only prerequisite, not dashboard deployment or incident lifecycle acceptance.
