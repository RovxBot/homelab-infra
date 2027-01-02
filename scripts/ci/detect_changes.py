#!/usr/bin/env python3
"""Select PR checks from the diff; scheduled and manual runs check everything."""

from __future__ import annotations

import argparse
from collections.abc import Collection
import json
import os
from pathlib import Path
import subprocess


TERRAFORM_STACKS = ("oci-free-tier", "oci-matrix-free-tier")
# Kept equal to kustomize_inputs.FILENAMES by a regression test. Selection runs
# before PyYAML installation, so it cannot import the rendering helper.
KUSTOMIZE_FILENAMES = {"kustomization.yaml", "kustomization.yml", "Kustomization"}
FULL_CHECK_PATHS = {
    "scripts/ci/kustomize_inputs.py",
    "scripts/ci/check_production_graph.py",
    "scripts/ci/check_kubescape_retirement.py",
    "scripts/ci/tests/test_kubescape_retirement.py",
    "scripts/ci/tests/test_kustomize_inputs.py",
    "scripts/ci/tests/test_production_graph.py",
    "scripts/ci/tests/test_secret_refs.py",
    ".github/workflows/ci.yml",
    "scripts/ci/detect_changes.py",
    "scripts/ci/tests/test_detect_changes.py",
    "scripts/ci/run_selected_tests.py",
    "scripts/ci/require_checks.py",
    "scripts/ci/tests/test_run_selected_tests.py",
    "scripts/ci/tests/test_require_checks.py",
}
MANIFEST_CHECK_PATHS = {
    ".github/kyverno-baseline.yaml",
    "scripts/ci/check_flux_bootstrap_digests.py",
    "scripts/ci/check_immich_versions.py",
    "scripts/ci/tests/test_immich_versions.py",
    "scripts/ci/check_secret_refs.py",
    "scripts/ci/check_python_helpers.py",
    "scripts/ci/check_namespace_defaults.py",
    "scripts/ci/tests/test_namespace_defaults.py",
    "scripts/ci/kyverno_gate.py",
    "scripts/longhorn-retire-backup-history.py",
    "scripts/longhorn-upgrade-engines.py",
    "scripts/tests/test_longhorn_retire_backup_history.py",
    "scripts/tests/test_longhorn_upgrade_engines.py",
    "ops/longhorn/reviewed-backup-retention-job.yaml",
}
EDGE_ROOT = "terraform/oci-free-tier/ops/wireguard/"
# Keep the retired prefix for PR diffs that delete or rename old source files.
KYVERNO_PATHS = ('infra/kyverno/', 'infra/kyverno-policies/',
                 'scripts/ci/kyverno/', 'migration/kyverno/')
# Reviewed sources, tests and helpers only. Prefix-based script ownership would
# silently narrow new inputs before their reverse consumers have been reviewed.
# Keep whole suites: Longhorn's engine, retention and snapshot guards have
# transitive consumers within the family; its retention test helper is shared.
COMPONENT_SCRIPT_PATHS = {
    'test_zabbix*.py': {
        'scripts/zabbix/build_kubernetes_profile.py',
        'scripts/zabbix/kubernetes_utilisation.js',
        'scripts/tests/test_zabbix_utilisation.py',
        'scripts/zabbix/build_infrastructure_profile.py',
        'scripts/zabbix/build_kyverno_profile.py',
        'scripts/zabbix/build_private_dns_profile.py',
        'scripts/zabbix/private_dns_discovery.js',
        'scripts/zabbix/private_dns_snapshot.js',
        'scripts/tests/test_zabbix_private_dns.py',
        'scripts/tests/fixtures/zabbix/qualify_private_dns.py',
        'scripts/zabbix/kyverno_discovery.js',
        'scripts/zabbix/kyverno_snapshot.js',
        'scripts/tests/test_zabbix_kyverno.py',
        'scripts/tests/fixtures/zabbix/qualify_kyverno.py',
        'scripts/zabbix/build_kyverno_assurance_profile.py',
        'scripts/zabbix/kyverno_assurance_snapshot.js',
        'scripts/tests/test_zabbix_kyverno_assurance.py',
        'scripts/tests/fixtures/zabbix/qualify_kyverno_assurance.py',
        'scripts/tests/fixtures/zabbix/qualify_kyverno_assurance_cilium.sh',
        'scripts/tests/test_zabbix_infrastructure.py',
        'scripts/tests/fixtures/zabbix/infrastructure_sources.py',
        'scripts/tests/fixtures/zabbix/qualify_infrastructure.py',
        'scripts/zabbix/build_stackrox_profile.py',
        'scripts/zabbix/stackrox_security.py',
        'scripts/zabbix/build_security_operations_dashboard.py',
        'scripts/tests/test_zabbix_security_operations.py',
        'scripts/tests/fixtures/zabbix/qualify_stackrox.py',
        'scripts/tests/test_zabbix_stackrox.py',
        'scripts/zabbix/build_access_bundle.py',
        'scripts/zabbix/qualify_usage_sources.py',
        'scripts/tests/fixtures/zabbix/build_usage_template.py',
        'scripts/tests/fixtures/zabbix/normalise_usage.js',
        'scripts/tests/fixtures/zabbix/usage-snapshot.sh',
        'scripts/tests/test_zabbix_kubernetes.py',
        'scripts/tests/test_zabbix_access.py',
        'scripts/tests/test_zabbix_kubelet_resource.py',
        'scripts/tests/test_zabbix_usage.py',
        'ops/kubelet-serving-trust/canary/access.yaml',
        'ops/kubelet-serving-trust/canary/job.yaml',
        'ops/kubelet-serving-trust/canary/kustomization.yaml',
        'ops/kubelet-serving-trust/canary/probe.py',
        'ops/kubelet-serving-trust/canary/talos-bootstrap.patch.yaml',
        'scripts/tests/fixtures/zabbix/template_kubernetes_cluster-8.0.0.yaml.gz',
        'scripts/tests/fixtures/zabbix/SOURCE.json',
        'scripts/tests/fixtures/zabbix/COPYING',
        'scripts/tests/fixtures/zabbix/daemonsets-no-labels.prom',
        'scripts/tests/fixtures/zabbix/role-permissions-8.0.0.json',
        'scripts/tests/fixtures/zabbix/modules-8.0.0.json',
        'scripts/tests/fixtures/zabbix/run_native.py',
        'scripts/tests/fixtures/zabbix/qualify_api_auth.py',
        'scripts/tests/fixtures/zabbix/qualify_usage.py',
        'scripts/tests/fixtures/zabbix/usage_cases.py',
    },
    'test_koito*.py': {
        'scripts/koito-audit-lastfm.py',
        'scripts/koito-export-lastfm.py',
        'scripts/koito-prepare-lastfm-import.py',
        'scripts/tests/test_koito_audit_lastfm.py',
        'scripts/tests/test_koito_retirement_manifest.py',
        'scripts/tests/test_koito_export_lastfm.py',
        'scripts/tests/test_koito_prepare_lastfm_import.py',
    },
    'test_wotlk_maintenance.py': {
        'apps/grimguzzler-registration/deployment.yaml',
        'apps/wotlk/authserver-deployment.yaml',
        'apps/wotlk/worldserver-deployment.yaml',
        'apps/wotlk/kustomization.yaml',
        'apps/wotlk/restart-cronjob.yaml',
        'apps/wotlk/restart-rbac.yaml',
        'apps/wotlk/scripts/weekly_restart.py',
        'scripts/tests/test_wotlk_maintenance.py',
    },
    'test_longhorn*.py': {
        'scripts/longhorn-b2-object-lifecycle.py',
        'scripts/longhorn-prune-snapshots.py',
        'scripts/longhorn-refresh-share-manager.py',
        'scripts/longhorn-remove-stale-attachment.py',
        'scripts/longhorn-repair-empty-disk.py',
        'scripts/longhorn-resume-idle-snapshot-purge.py',
        'scripts/longhorn-retire-backup-history.py',
        'scripts/longhorn-retire-retired-volumes.py',
        'scripts/longhorn-upgrade-engines.py',
        'scripts/tests/test_longhorn_b2_object_lifecycle.py',
        'scripts/tests/test_longhorn_prune_snapshots.py',
        'scripts/tests/test_longhorn_refresh_share_manager.py',
        'scripts/tests/test_longhorn_remove_stale_attachment.py',
        'scripts/tests/test_longhorn_repair_empty_disk.py',
        'scripts/tests/test_longhorn_resume_idle_snapshot_purge.py',
        'scripts/tests/test_longhorn_retire_backup_history.py',
        'scripts/tests/test_longhorn_retire_retired_volumes.py',
        'scripts/tests/test_longhorn_upgrade_engines.py',
        'scripts/tests/test_longhorn_wotlk_mysql_staging.py',
        'scripts/tests/helpers/longhorn_retention.py',
    },
}


def script_test_patterns(paths: list[str], *, full: bool,
                         statuses: dict[str, str] | None = None) -> list[str]:
    reviewed_paths = set().union(*COMPONENT_SCRIPT_PATHS.values())
    reviewed_change = not reviewed_paths.isdisjoint(paths)
    added = {path for path in paths if (statuses or {}).get(path) == 'A'}
    deleted = {path for path in paths if (statuses or {}).get(path) == 'D'}
    # With --no-renames, opposite A/D sides may be a move even when their
    # content and suffix differ. Conservatively broaden if either side is
    # reviewed and the other is unfamiliar; M paths cannot be rename sides.
    unknown_rename = (bool(added & reviewed_paths) and bool(deleted - reviewed_paths)
                      or bool(deleted & reviewed_paths) and bool(added - reviewed_paths))
    # Also fail broad for an unfamiliar side alongside a reviewed script,
    # including scripts moved outside scripts/ or renamed to another suffix.
    # The no-renames diff supplies both sides; a familiar old path is not proof
    # of ownership of its new destination (or vice versa).
    if full or unknown_rename or any(path not in reviewed_paths and (
        path.startswith('scripts/') and (reviewed_change or path.endswith(('.py', '.json', '.go')))
        or reviewed_change and path.endswith(('.py', '.go', '.sh'))
    ) for path in paths):
        return ['test_*.py']
    owners = {
        ('infra/zabbix/', 'infra/zabbix-access/', 'secrets/zabbix-access.enc.yaml',
         'secrets/zabbix-kubernetes-tls.enc.yaml',
         'ops/kubelet-serving-trust/canary/'): ['test_zabbix*.py'],
        ('infra/cilium/helmrelease.yaml', 'infra/kyverno/helmrelease.yaml',
         'infra/kyverno/automation/policy-assurance.yaml'): ['test_zabbix_kyverno.py'],
        ('infra/internal-dns/', 'infra/cilium/helmrelease.yaml'): ['test_zabbix_private_dns.py'],
        ('infra/stackrox/monitoring/zabbix/', 'infra/stackrox/foundation/network.yaml'):
            ['test_zabbix_stackrox.py'],
        ('infra/kyverno/assurance-zabbix/', 'infra/kyverno/automation/'):
            ['test_zabbix_kyverno_assurance.py'],
        ('apps/koito/',): ['test_koito*.py'],
        ('apps/immich/', 'apps/invoiceninja/', 'apps/koito/', 'apps/memos/', 'apps/stirling-pdf/', 'apps/wger/',
         'apps/jellyfin/', 'apps/jellyseerr/', 'apps/prowlarr/', 'apps/radarr/', 'apps/sabnzbd/', 'apps/sonarr/',
         'apps/home-assistant/', 'infra/mosquitto/', 'apps/birdnet-go/',
         'apps/wotlk/', 'apps/grimguzzler-registration/', 'infra/wireguard/',
         'terraform/oci-free-tier/ops/wireguard/',
         'apps/homepage/', 'apps/vaultwarden/', 'clusters/home/apps/dashboard-security/',
         'clusters/home/flux-system/gotk-components.yaml',
         'infra/cloudflared/config.yaml', 'infra/cloudflared/networkpolicies.yaml',
         'infra/cloudflared/policies/home-assistant.yaml',
         'infra/backups/', 'infra/cilium/helmrelease.yaml',
         'infra/observability/gatus-helmrelease.yaml', 'clusters/home/kustomization.yaml',
         'clusters/home/apps/apps-kustomization.yaml', 'clusters/home/apps/immich-policies-kustomization.yaml',
         'clusters/home/apps/media-frontend-ingress-kustomization.yaml',
         'clusters/home/apps/backend-ingress/', 'clusters/home/apps/backend-ingress-kustomization.yaml',
         'clusters/home/apps/workload-policies/', 'clusters/home/apps/workload-policies-kustomization.yaml',
         'clusters/home/apps/home-automation/', 'clusters/home/apps/wotlk/',
         'clusters/home/apps/wotlk-kustomization.yaml',
         'clusters/home/apps/media/', 'clusters/home/apps/arr/', 'clusters/home/apps/arr-kustomization.yaml'):
            ['test_application_network_policy.py'],
        ('infra/observability/', 'infra/pod-report/'):
            ['test_gatus*.py', 'test_cluster_health.py', 'test_kubescape_health.py', 'test_security_policy_publisher.py', 'test_security_shared_publisher.py', 'test_security_admission_observer.py'],
        ('apps/gitea/', 'apps/homepage/', 'apps/koito/', 'clusters/home/'):
            ['test_gatus_alert_config.py'],
        ('infra/cloudflared/config.yaml', 'infra/cloudflared/networkpolicies.yaml', 'infra/cloudflared/policies/',
         'infra/cloudflared-mcp/Corefile', 'infra/cloudflared-mcp/networkpolicy.yaml',
         'infra/kubernetes-mcp/pilot/cloudflared-ingress.example.yaml'):
            ['test_cloudflared_policy.py'],
        ('infra/kubescape/', 'ops/kubescape/'): ['test_kubescape*.py', 'test_gatus_alert_config.py'],
        ('infra/longhorn/', 'infra/longhorn-node-disks/', 'ops/longhorn/'):
            ['test_longhorn*.py'],
        ('apps/wotlk/mysql-staging/', 'apps/wotlk/mariadb-pvc.yaml',
         'apps/wotlk/mariadb-statefulset.yaml', 'clusters/home/apps/wotlk-mysql-staging-kustomization.yaml',
         'clusters/home/kustomization.yaml'):
            ['test_longhorn*.py'],
        KYVERNO_PATHS:
            ['test_kyverno*.py', 'test_kubescape_status_guardrail.py'],
    }
    return sorted(
        {pattern for pattern, sources in COMPONENT_SCRIPT_PATHS.items() if sources.intersection(paths)}
        | {pattern for prefixes, patterns in owners.items()
           if any(path.startswith(prefixes) for path in paths) for pattern in patterns}
    )


def classify_changes(paths: list[str], *, full: bool = False,
                     statuses: dict[str, str] | None = None,
                     kustomize_roots: Collection[str] = ()) -> dict[str, str]:
    full = full or any(path in FULL_CHECK_PATHS for path in paths)
    patterns = script_test_patterns(paths, full=full, statuses=statuses)
    ci_tests = full or any(path.startswith(('scripts/ci/', *KYVERNO_PATHS)) for path in paths)
    gitea_tests = full or any(path.startswith(('ops/gitea/', 'apps/gitea/', 'apps/gitea-runners/')) for path in paths)
    internal_dns = full or any(
        path.startswith(('infra/internal-dns/', 'scripts/ci/internal-dns/'))
        or path in {'infra/cloudflared-mcp/deployment.yaml', 'infra/cilium/ocirepository.yaml',
                    'clusters/home/kustomization.yaml', 'clusters/home/infrastructure/kustomization.yaml'}
        for path in paths
    )
    flags = {
        "unit_tests": bool(patterns) or ci_tests or gitea_tests,
        "ci_tests": ci_tests,
        "gitea_tests": gitea_tests,
        "internal_dns": internal_dns,
        "manifests": internal_dns or any(
            path.startswith(("apps/", "infra/", "clusters/", "secrets/", "ops/gitea/", "ops/kubelet-serving-trust/canary/"))
            or path.startswith(("scripts/ci/kyverno/fixtures/", "migration/kyverno/"))
            or path in MANIFEST_CHECK_PATHS
            or Path(path).name in KUSTOMIZE_FILENAMES
            or any(Path(root) in Path(path).parents for root in kustomize_roots)
            for path in paths
        ),
        "public_edge": full or f"{EDGE_ROOT}Caddyfile" in paths,
        "shell": full or any(
            path.endswith(".sh") and path.startswith(("scripts/", "ops/gitea/", "migration/kyverno/", EDGE_ROOT))
            for path in paths
        ),
        "workflows": full or any(
            path.startswith((".github/workflows/", ".github/tests/"))
            or path in {".yamllint.yml", ".github/actionlint.yaml", ".github/actionlint.yml"}
            for path in paths
        ),
        "renovate": full or any(
            path == "renovate.json" or path.startswith((
                ".github/tests/renovate-", ".github/tests/fixtures/renovate-", "infra/cert-manager/",
            ))
            for path in paths
        ),
    }
    stacks = [
        stack for stack in TERRAFORM_STACKS
        if full or any(
            path.startswith(f"terraform/{stack}/")
            and path.endswith((".tf", ".tf.json", ".hcl", ".tftpl"))
            for path in paths
        )
    ]
    return {
        **{name: str(value).lower() for name, value in flags.items()},
        "script_tests": json.dumps(patterns, separators=(",", ":")),
        "terraform_matrix": json.dumps({"stack": stacks}, separators=(",", ":")),
        "terraform": str(bool(stacks)).lower(),
    }


def changed_statuses(base: str, head: str) -> dict[str, str]:
    # Compare the actual PR commits, not the synthetic merge commit checked out
    # by Actions. Base-only changes must not wake unrelated checks. Disable
    # rename detection so both the removed and added paths select their checks.
    result = subprocess.run(
        ["git", "diff", "--name-status", "--no-renames", "-z", f"{base}...{head}", "--"],
        check=True,
        capture_output=True,
    )
    fields = result.stdout.split(b"\0")[:-1]
    return {os.fsdecode(fields[i + 1]): os.fsdecode(fields[i])
            for i in range(0, len(fields), 2)}


def changed_paths(base: str, head: str) -> list[str]:
    return list(changed_statuses(base, head))


def pr_kustomize_roots(base: str, head: str) -> set[str]:
    """Ancestor directories in the PR's before/after trees, not the checkout.

    Retain removed roots for deletions/renames and ignore roots added only on
    the target branch. Any changed input under these roots selects manifests;
    no dependency parsing or full-check fallback for unrelated paths.
    """
    merge_base = subprocess.run(
        ["git", "merge-base", base, head], check=True, capture_output=True, text=True,
    ).stdout.strip()
    if not merge_base:
        raise ValueError("Missing PR merge-base for Kustomize root selection")
    roots = set()
    for revision in (merge_base, head):
        result = subprocess.run(
            ["git", "ls-tree", "-r", "--name-only", "-z", revision, "--"],
            check=True, capture_output=True,
        )
        for raw in result.stdout.split(b"\0"):
            path = Path(os.fsdecode(raw))
            if path.name in KUSTOMIZE_FILENAMES:
                roots.add(path.parent.as_posix())
    return roots


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--event", required=True)
    parser.add_argument("--base", default="")
    parser.add_argument("--head", default="")
    args = parser.parse_args()
    statuses = {}
    roots = set()
    if args.event == "pull_request":
        if not args.base or not args.head:
            parser.error("pull_request requires --base and --head")
        statuses = changed_statuses(args.base, args.head)
        roots = pr_kustomize_roots(args.base, args.head)
        paths = list(statuses)
        full = False
    elif args.event in {"schedule", "workflow_dispatch"}:
        paths = []
        full = True
    else:
        parser.error(f"unsupported event: {args.event}")

    outputs = classify_changes(paths, full=full, statuses=statuses, kustomize_roots=roots)
    print(json.dumps({"changed_paths": paths, "checks": outputs}, indent=2))
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as handle:
        for name, value in outputs.items():
            handle.write(f"{name}={value}\n")


if __name__ == "__main__":
    main()
