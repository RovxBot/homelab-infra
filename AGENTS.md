# Codex guide — RovxBot/homelab-infra

This is a **short route map**, not a checklist of files to read. The repository is a personal Talos/Flux GitOps homelab, not a generic Kubernetes template. Read **only** the files relevant to the current task. A user-supplied issue, PR, path or failure is the starting point.

## Find the relevant code without rereading the repository

- Start with `git status --short` and `git diff --stat` to avoid overwriting work. Identify the requested paths from the task/issue first.
- Narrow searches: `rg --files infra/kyverno`, `rg -n 'symbol' scripts/ci infra/kyverno`. Read specific files or line ranges, not every manifest, README or historical report.
- Do not run a full repository tree dump, recursive `cat`, blanket `find` over all content, or a complete source/history audit unless the task requires it.
- During active projects, the repository owns working documentation and acceptance evidence; the Wiki is the published reference for previously qualified operation. Check changed configuration or live state only when relevant. Never rediscover a validated design decision without a concrete inconsistency.
- Keep research bounded: a short hypothesis and the smallest confirming test beat repeated speculative explorations.

## Documentation: repository first, Wiki publication at project completion

- During active projects, keep human-facing designs, runbooks, decisions, recovery procedures and qualification evidence in this repository, reviewed alongside code. Prefer updating an existing relevant document under `docs/`, `docs/runbooks/`, `docs/decisions/` or the owning component. Do not create a new progress file for every minor change.
- Use GitHub issues for concise checkpoints, decisions, blockers and next actions; link to the repository documents and exact PR/commit. Do not duplicate the entire issue history in a runbook.
- Write Wiki-ready Markdown: descriptive headings, self-contained procedures, portable links (prefer full GitHub URLs for code/evidence outside the page), ordinary fenced code blocks and no assumptions about local checkout paths. At the top of each active-project document record the intended existing Wiki page URL (or proposed page title), tracking issue, and status (draft, implemented, qualified, or published). Clearly separate proposed, implemented and independently accepted behaviour, and link dated evidence. Keep one evolving repository document per topic rather than separate competing drafts.
- The Wiki (https://github.com/RovxBot/homelab-infra/wiki; separate Git repo `https://github.com/RovxBot/homelab-infra.wiki.git`) remains the published operational reference, not the working draft location. Consult only relevant pages when needed; prefer source and current issue evidence when a published page is stale. Never bulk-copy the Wiki or add it as a submodule.
- **Definition of done for qualification:** inventory and remove temporary pods, jobs, PVCs/PVs/volumes, temporary policies and identities, one-use scripts/manifests and superseded working docs after acceptance. Retain reusable regression tests, maintained runbooks and concise evidence; preserve any data or failed-test evidence needed for recovery. Document deliberate exceptions and verify cleanup. Do not introduce a second environment or permanent worker where a supported native feature suffices.
- **Definition of done for implementation:** update affected repository documentation in the same focused PR (or linked follow-up if evidence comes later). Include executable procedures, acceptance gates and rollback limitations as appropriate. Unverified work must not be presented as deployed or accepted.
- **Project completion / publication:** when the owner accepts project completion, consolidate qualified repository changes into the intended existing Wiki pages, resolve obsolete statements, check links/navigation and prepare one reviewable Wiki diff. Obtain explicit publication approval, then update the separate Wiki repository and record the page URL and published commit in the repository document and tracking issue. Keep repository evidence and automation contracts; mark published human-facing drafts as superseded by the Wiki for ongoing operational reference. Do not maintain two independently evolving copies.
- If Wiki access is unavailable, retain the complete reviewable repository document and report the exact publication blocker; do not delay implementation or create inaccessible local-only drafts. Never publish private Gitea findings, credentials, sensitive logs or other confidential material to either public repository or Wiki.

## Repository map (open only the relevant destination)

| Task | Start here |
| --- | --- |
| GitOps composition/reconciliation | `clusters/home/`, `README.md#gitops-topology` |
| Applications | `apps/<app>/`, associated `kustomization.yaml` |
| Infrastructure | `infra/<component>/` |
| Retired Kubescape | #2347 and historical Git revisions; no live implementation. Regression guard: `scripts/ci/tests/test_kubescape_retirement.py` |
| Kyverno/PSA | `infra/kyverno-policies/`, `infra/kyverno/`, `scripts/ci/kyverno/`, `docs/kyverno/` |
| Cilium | `infra/cilium/`, composed workload policies, #2350, relevant repository runbooks; Wiki for accepted context |
| Longhorn / recovery | `infra/longhorn/`, `infra/longhorn-node-disks/`, relevant repository runbooks; #2432/#2498/#2499/#2341 for active gates |
| Gatus/health | `infra/observability/` |
| Gitea and runners | Matching Wiki page; source: `ops/gitea/` and existing Gitea runbooks as needed |
| WotLK images and workloads | `apps/wotlk/`, `ops/wotlk/`, `WOTLK.md` |
| Renovate | Matching Wiki page; source: `renovate.json` |
| CI selection | `scripts/ci/detect_changes.py`, `.github/workflows/ci.yml` |
| Terraform edge | Only the affected root under `terraform/`; do not mix OCI environments |
| MCP / access tiers | #2387/#2388/#2389/#2390/#2470 and the owning GitOps manifests; relevant repository runbooks |
| Accepted decisions | `docs/decisions/`, current issue evidence and relevant Wiki architecture page |

## Non-negotiable operating boundaries

- Flux owns deployed Kubernetes desired state. Make changes through focused PRs against `main`; do not `kubectl apply/patch/delete` Flux-owned production resources as a shortcut.
- **Preserve Cilium `policyEnforcementMode: default` and `l7Proxy: true`** (current desired state in `infra/cilium/helmrelease.yaml`). Keep Geneve, kube-proxy, existing host routing and accepted LAN/WireGuard exposure unchanged. Do not revert to `never`, switch to `always`, enable host firewall or activate unrelated candidate policies without a separate reviewed change and explicit approval. Scope policy changes per workload and prove required allowed and denied paths, including translated identities and rollback. Default mode is not proof of whole-cluster isolation; #2350 remains the qualification record.
- Preserve Kyverno CEL/PSA enforcement and explicit exceptions. No silent policy weakening, broad privileged permissions or automatic security remediation.
- Protect Longhorn data: three healthy replicas on distinct nodes, default B2 backup coverage, no degraded provisioning, 25% free-space floor, 100% overprovisioning and rebuild concurrency 1. Bounded automatic local snapshot cleanup is the approved direction (#2499), not yet qualified everywhere; keep remote retention separate. Require exact completed recovery points and a verified restore before destructive retirement. No PVC deletion, forced rebuild, bulk snapshot removal, node draining, threshold weakening or destructive restore without explicit approval and a proven recovery path. Never resume a suspended maintenance schedule merely because its manifest exists; follow the active issue's recovery gates.
- Never commit plaintext secrets, kubeconfigs, Talos configs, Terraform state or decrypted SOPS material. Do not print credentials or private findings in logs, PRs or public issues.
- No unrequested observability stack or duplicate infrastructure. Use existing Gatus, Zabbix, Metrics Server, focused logs/events and approved read-only diagnostics; inspect the relevant manifests before assuming a component is deployed.
- Keep security vulnerability findings from **private Gitea** private. Use the approved Homelab MCP Diagnostics/Toolbox paths, not legacy Kubernetes MCP for new diagnostics. Preserve the shared Portal, private origins, Entra tier boundaries and least-privilege upstream tools; owner-only positive reads do not prove tier isolation or Codex parity (#2387). Full Access does not imply unrestricted shell, secret access or GitOps bypass. Do not accidentally link unrelated upstream GitHub issues/PRs to this project's work.
- Renovate normally batches routine patches/digests for Monday; higher-risk changes are reviewed separately. No automatic merging or unrelated version churn.
- Never claim a check passed, a release is Ready or an assessment is fresh without evidence. Distinguish simulation, CI, manual canary and unattended production behaviour.

## Division of labour — conserve Codex usage

**Codex is the implementation agent, not the default investigation agent.** Tasks are normally scoped by ChatGPT after independent review. Start from the supplied issue, PR, paths and acceptance criteria; do not repeat completed research without a specific contradiction, missing prerequisite or safety concern.

| Work | Default owner |
| --- | --- |
| Kubernetes diagnostics, logs, GitHub issue triage and evidence collection | ChatGPT |
| Vulnerability/advisory research, architecture options, implementation planning | ChatGPT |
| Independent PR review and production acceptance evidence | ChatGPT |
| Code, manifests, tests and approved GitOps implementation/deployment | Codex |
| Focused implementation tests | Codex |
| Broader repository CI validation | GitHub Actions |
| Human-facing operational documentation | Repository-first during active projects; the delivering agent updates the relevant document; reviewed Wiki publication at project completion |

- Treat supplied findings as **scoping inputs, not unverified proof**. Inspect the smallest relevant source/code and check safety-critical assumptions before making changes. If the task conflicts with live code or requires new evidence, report the exact discrepancy and smallest next action rather than launching broad discovery.
- Don't duplicate ChatGPT's issue investigation, cluster log review, architecture comparison or advisory triage simply to fill a response. Investigate further when **explicitly assigned** or when needed to implement safely.
- Prefer producing one focused PR and a concise handoff. Leave general diagnostics, CI waiting, cross-project research and acceptance review to their respective owners unless the task explicitly delegates them to Codex.
- This role split does **not** override security gates, required validation, necessary implementation debugging, or the user’s explicit task instructions. It also does not automatically grant ChatGPT write access to the cluster or Wiki.

## Efficient implementation and tests

1. Scope the edit to the specified issue and smallest owning component. Prefer one coherent PR; do not opportunistically refactor other systems.
2. For a small change, make the change directly; no mandatory broad plan, exhaustive dependency audit, extra documentation or speculative compatibility matrix.
3. First run syntax, a focused unit test and the affected component's render/validator **when appropriate**. For retirement changes, run `python3 -m unittest discover -s scripts/ci/tests -p 'test_kubescape_retirement.py'` and the affected production graph checks.
4. Run only the checks affected by the change. The PR's `Repo Checks` already performs change-based selection and a weekly full audit. Do not rerun full-repo renders, every unit test, exhaustive Longhorn checks or unrelated build pipelines locally by default.
5. Run expensive image builds, live acceptance, destructive tests or multi-hour integration suites only when the task explicitly needs them. Reuse CI artifacts and previously verified immutable pins.
6. If a test fails, inspect the **first relevant failure** and its exact inputs; avoid repeatedly running the same unchanged failing job.
7. Push the completed, focused PR. If CI is pending, provide the PR/check links and **stop rather than repeatedly polling**. Only continue to merge/deploy/production validation when the current task expressly authorizes it and the necessary gates are already verified.

## Handoff format (keep short)

Report only: changed paths and PR/commit, relevant repository documentation and intended Wiki destination (published commit if applicable), focused checks and their outcomes, any production evidence, the **specific remaining blocker** and the next smallest action. Link to retained evidence rather than pasting entire logs, long manifests, giant JSON or repeated summaries into the conversation.

For prolonged work, leave a short issue comment with decisions, validated commit/digest, observed state and next action. Update relevant repository documentation when the task changes operation or architecture; consolidate and publish to the Wiki only at accepted project completion as described above. Do not create a new progress file for every minor edit.

**Stop rule:** When the task is implemented and focused validation is complete, or the next gate requires external CI/live evidence/human decision, hand off immediately. Do not consume a session waiting for unchanged external state.
