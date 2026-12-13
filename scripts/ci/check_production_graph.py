#!/usr/bin/env python3
"""Render retained roots and validate combined production references/ownership."""
import argparse
from collections import defaultdict
import copy
import json
from pathlib import Path
import re
import subprocess
import sys

from check_secret_refs import bootstrap_reference, production_refs_from_doc
from kustomize_inputs import InputError, production_entries, render_roots

# Kubernetes API scope contracts, keyed by group/kind, never inferred from a
# document's namespace. Rendered CRDs extend these and must agree on scope.
SCOPE_GROUPS = {
    ('', 'Cluster'): 'Namespace Node PersistentVolume',
    ('', 'Namespaced'): 'ConfigMap Secret Service ServiceAccount Pod PersistentVolumeClaim LimitRange ResourceQuota ReplicationController Endpoints',
    ('apps', 'Namespaced'): 'Deployment StatefulSet DaemonSet ReplicaSet ControllerRevision',
    ('batch', 'Namespaced'): 'Job CronJob',
    ('coordination.k8s.io', 'Namespaced'): 'Lease',
    ('rbac.authorization.k8s.io', 'Cluster'): 'ClusterRole ClusterRoleBinding',
    ('rbac.authorization.k8s.io', 'Namespaced'): 'Role RoleBinding',
    ('networking.k8s.io', 'Namespaced'): 'Ingress NetworkPolicy',
    ('networking.k8s.io', 'Cluster'): 'IngressClass',
    ('storage.k8s.io', 'Cluster'): 'StorageClass CSIDriver CSINode VolumeAttachment',
    ('node.k8s.io', 'Cluster'): 'RuntimeClass',
    ('scheduling.k8s.io', 'Cluster'): 'PriorityClass',
    ('policy', 'Namespaced'): 'PodDisruptionBudget',
    ('autoscaling', 'Namespaced'): 'HorizontalPodAutoscaler',
    ('apiextensions.k8s.io', 'Cluster'): 'CustomResourceDefinition',
    ('apiregistration.k8s.io', 'Cluster'): 'APIService',
    ('admissionregistration.k8s.io', 'Cluster'): 'ValidatingAdmissionPolicy ValidatingAdmissionPolicyBinding MutatingWebhookConfiguration ValidatingWebhookConfiguration',
    # Helm-installed CRDs absent from Flux source renders. Verified against:
    # longhorn/longhorn v1.13.0 chart/templates/crds.yaml
    ('longhorn.io', 'Namespaced'): 'BackupTarget Node RecurringJob Setting',
    # cert-manager v1.20.5 chart/templates/crds.yaml
    ('cert-manager.io', 'Namespaced'): 'Issuer Certificate',
    # kubescape-operator 1.42.0 charts/kubescape-alert-crd/crds/runtime-rule-binding.crd.yaml
    ('kubescape.io', 'Cluster'): 'RuntimeRuleAlertBinding',
    # kyverno/kyverno v1.20.0 config/crds/policies.kyverno.io/*.yaml
    ('policies.kyverno.io', 'Cluster'): 'ValidatingPolicy MutatingPolicy',
    ('policies.kyverno.io', 'Namespaced'): 'NamespacedValidatingPolicy PolicyException',
    # Cilium v1.19.6 chart CRDs, installed by its HelmRelease.
    ('cilium.io', 'Namespaced'): 'CiliumNetworkPolicy',
}
WOTLK = ('', 'Namespace', '', 'wotlk')
WOTLK_OWNERS = {('flux-system', 'infrastructure'), ('flux-system', 'apps-wotlk')}
RETIRED_MCP_ROOT = 'ops/kubernetes-mcp/isolated'
RETIRED_MCP_POLICIES = {
    ('cilium.io', 'CiliumNetworkPolicy', 'diagnostics-pilot', 'kubernetes-mcp-isolated-origin'),
    ('cilium.io', 'CiliumNetworkPolicy', 'cloudflared-mcp', 'cloudflared-mcp-isolated-dns-and-probes'),
}
ISOLATED_ROOTS = {
    'clusters/home/apps/dashboard-security/policies',
    'clusters/home/apps/home-automation/policies',
    'clusters/home/apps/media/policies',
    'clusters/home/apps/wotlk/policies',
    'clusters/home/flux-system/policies',
    'infra/backups/connectivity',
    'infra/cert-manager/connectivity',
    'infra/cert-manager/connectivity/staging',
    'infra/coredns/connectivity',
    'infra/gitea-mcp/base',
    'infra/gitea-mcp/development',
    'infra/gitea-mcp/foundation',
    'infra/kubernetes-mcp/pilot',
    'infra/kyverno/connectivity',
    'infra/longhorn/connectivity',
    'infra/observability/policies',
    'infra/zabbix/policies',
    'ops/kubelet-serving-trust/canary',
    'ops/network-policy/api-connectivity',
    'ops/network-policy/storage-qualification',
}
CILIUM = ('flux-system', 'cilium')
MCP_PORTAL_ROOT = 'infra/kubernetes-mcp/portal'
MCP_PORTAL_OWNER = ('flux-system', 'kubernetes-mcp-portal')
MCP_PORTAL_DEPLOYMENT = ('apps', 'Deployment', 'diagnostics-pilot', 'kubernetes-mcp-portal')
GITEA_MCP_NAMESPACE = 'gitea-mcp-private'
GITEA_MCP_ROOT = 'infra/gitea-mcp'
GITEA_MCP_CERT_ROOT = f'{GITEA_MCP_ROOT}/certificates'
GITEA_MCP_READONLY = f'{GITEA_MCP_NAMESPACE}-readonly'
GITEA_MCP_CERT_RESOURCES = {
    'namespace': ('', 'Namespace', '', GITEA_MCP_NAMESPACE),
    'credentials': ('', 'Secret', GITEA_MCP_NAMESPACE, 'gitea-mcp-private-dns01'),
    'issuer': ('cert-manager.io', 'Issuer', GITEA_MCP_NAMESPACE, 'gitea-mcp-private-acme'),
    'certificate': ('cert-manager.io', 'Certificate', GITEA_MCP_NAMESPACE, 'gitea-mcp-private-tls-readonly'),
}
GITEA_MCP_READONLY_RESOURCES = {
    'readonly-policies': {
        ('cilium.io', 'CiliumNetworkPolicy', GITEA_MCP_NAMESPACE, f'{GITEA_MCP_READONLY}-origin'),
        ('cilium.io', 'CiliumNetworkPolicy', 'cloudflared-mcp', 'cloudflared-mcp-gitea-private-readonly-egress'),
    },
    'readonly': {
        ('apps', 'Deployment', GITEA_MCP_NAMESPACE, GITEA_MCP_READONLY),
        ('', 'Service', GITEA_MCP_NAMESPACE, GITEA_MCP_READONLY),
        ('', 'ServiceAccount', GITEA_MCP_NAMESPACE, GITEA_MCP_READONLY),
        ('', 'ConfigMap', GITEA_MCP_NAMESPACE, 'gitea-mcp-profile-readonly-<hash>'),
        ('', 'ConfigMap', GITEA_MCP_NAMESPACE, 'gitea-mcp-proxy-readonly-<hash>'),
    },
}
GITEA_MCP_READONLY_DEPENDENCIES = {
    'readonly-policies': {'cilium', 'cloudflared-mcp', f'{GITEA_MCP_NAMESPACE}-namespace'},
    'readonly': {f'{GITEA_MCP_NAMESPACE}-certificate', f'{GITEA_MCP_READONLY}-policies'},
}
GITEA_MCP_POLICY_HEALTH = [{
    'apiVersion': 'cilium.io/v2', 'kind': 'CiliumNetworkPolicy',
    'current': "status.conditions.exists(c, c.type == 'Valid' && c.status == 'True')",
}]


def flux_prerequisites(owner, dependencies):
    visited = set()
    pending = list(dependencies.get(owner, ()))
    while pending:
        dependency = pending.pop()
        if dependency not in visited:
            visited.add(dependency)
            pending.extend(dependencies.get(dependency, ()))
    return visited


def validate_cilium_policy_order(entries):
    """Ensure Cilium can install its CRDs before Flux applies any CNP."""
    dependencies = {}
    policy_owners = defaultdict(list)
    for ks, docs in entries:
        meta = ks['metadata']
        namespace = meta.get('namespace', 'default')
        owner = (namespace, meta['name'])
        dependencies[owner] = [(dep.get('namespace', namespace), dep['name'])
                               for dep in ks['spec'].get('dependsOn', [])]
        policy_owners[owner].extend(doc['metadata']['name'] for doc in docs
                                    if doc['apiVersion'].startswith('cilium.io/')
                                    and doc['kind'] == 'CiliumNetworkPolicy')

    cilium_prerequisites = flux_prerequisites(CILIUM, dependencies)
    errors = []
    for owner, policies in policy_owners.items():
        if not policies:
            continue
        context = f'{"/".join(owner)} owns CiliumNetworkPolicy {", ".join(sorted(policies))}'
        if owner == CILIUM or owner in cilium_prerequisites:
            errors.append(f'{context} before Cilium can install its CRD')
        elif CILIUM not in flux_prerequisites(owner, dependencies):
            errors.append(f'{context} without a dependency on flux-system/cilium')
    return errors


def validate_portal_single_writer(rendered, entries, scopes):
    """Permit the reviewed portal owner and at most one OAuth state writer."""
    docs = rendered.get(MCP_PORTAL_ROOT, [])
    expected = {normalized_resource({'spec': {}}, doc, scopes)[0] for doc in docs}
    errors = []
    if MCP_PORTAL_DEPLOYMENT not in expected:
        errors.append('Missing MCP portal preparation render')
    count = 0
    for ks, owned_docs in entries:
        meta = ks['metadata']
        owner = (meta.get('namespace', 'default'), meta['name'])
        path = Path(ks['spec']['path']).as_posix()
        actual = {normalized_resource(ks, doc, scopes)[0] for doc in owned_docs}
        if owner == MCP_PORTAL_OWNER and path == MCP_PORTAL_ROOT:
            count += 1
            if actual != expected or ks['spec'].get('suspend') is not False:
                errors.append('MCP portal preparation requires exact active Flux owner and rendered identities')
            for doc in owned_docs:
                if normalized_resource(ks, doc, scopes)[0] == MCP_PORTAL_DEPLOYMENT:
                    replicas = doc.get('spec', {}).get('replicas')
                    if type(replicas) is not int or replicas not in (0, 1):
                        errors.append('MCP portal requires zero or one replica')
        elif owner == MCP_PORTAL_OWNER or path == MCP_PORTAL_ROOT or actual & expected:
            errors.append('MCP portal resources outside reviewed Flux owner')
    if count != 1:
        errors.append('MCP portal preparation requires exactly one reviewed Flux owner')
    return errors


def validate_gitea_mcp_ownership(entries, scopes):
    """Allow only the reviewed certificate, read-only policy and workload owners."""
    errors = []
    counts = defaultdict(int)
    phases = {phase: (f'{GITEA_MCP_CERT_ROOT}/{phase}', {identity})
              for phase, identity in GITEA_MCP_CERT_RESOURCES.items()}
    phases.update({phase: (f'{GITEA_MCP_ROOT}/{phase}', identities)
                   for phase, identities in GITEA_MCP_READONLY_RESOURCES.items()})
    for ks, docs in entries:
        meta, spec = ks['metadata'], ks['spec']
        path = Path(spec['path'])
        identities = []
        for doc in docs:
            group, kind, namespace, name = normalized_resource(ks, doc, scopes)[0]
            if (group, kind, namespace) == ('', 'ConfigMap', GITEA_MCP_NAMESPACE):
                name = re.sub(r'^(gitea-mcp-(?:profile|proxy)-readonly)-[a-z0-9]{10}$', r'\1-<hash>', name)
            identities.append((group, kind, namespace, name))
        phase = path.name
        if (phase in phases and path == Path(phases[phase][0])
                and meta['name'] == f'{GITEA_MCP_NAMESPACE}-{phase}' and meta.get('namespace') == 'flux-system'):
            counts[phase] += 1
            expected = phases[phase][1]
            if len(identities) != len(expected) or set(identities) != expected:
                errors.append(f'Gitea MCP {phase} phase must own exactly its reviewed resources')
            if phase in GITEA_MCP_READONLY_DEPENDENCIES:
                dependencies = [(dep.get('namespace', 'flux-system'), dep['name'])
                                for dep in spec.get('dependsOn', []) if 'readyExpr' not in dep]
                expected_deps = {('flux-system', name) for name in GITEA_MCP_READONLY_DEPENDENCIES[phase]}
                if (len(spec.get('dependsOn', [])) != len(expected_deps) or set(dependencies) != expected_deps
                        or spec.get('wait') is not True or spec.get('prune') is not True
                        or spec.get('suspend', False) is not False or spec.get('deletionPolicy', 'MirrorPrune') != 'MirrorPrune'):
                    errors.append(f'Gitea MCP {phase} phase requires active, pruning Flux ownership and exact readiness dependencies')
            if phase == 'readonly-policies' and spec.get('healthCheckExprs') != GITEA_MCP_POLICY_HEALTH:
                errors.append('Gitea MCP policy owner must wait for Cilium validation')
            if phase == 'readonly':
                for identity, doc in zip(identities, docs):
                    if identity == ('apps', 'Deployment', GITEA_MCP_NAMESPACE, GITEA_MCP_READONLY):
                        replicas = doc.get('spec', {}).get('replicas')
                        if type(replicas) is not int or replicas not in (0, 1):
                            errors.append('Gitea MCP read-only requires zero or one replica')
        elif (path.is_relative_to(GITEA_MCP_ROOT) or meta['name'].startswith(f'{GITEA_MCP_NAMESPACE}-')
              or any(namespace == GITEA_MCP_NAMESPACE
                     or (group != 'kustomize.toolkit.fluxcd.io' and (name == GITEA_MCP_NAMESPACE
                         or name.startswith((f'{GITEA_MCP_NAMESPACE}-', 'cloudflared-mcp-gitea-private-'))))
                     for group, _, namespace, name in identities)):
            errors.append(f'Gitea MCP resources outside reviewed ownership: {meta["name"]}')
    for phase in phases:
        if counts[phase] != 1:
            errors.append(f'Gitea MCP requires exactly one reviewed {phase} owner')
    return errors


def validate_isolation(rendered, entries):
    """Keep review fixtures isolated and enforce the approved MCP ownership."""
    errors = []
    scopes = scopes_for([doc for _, docs in entries for doc in docs] +
                        [doc for root in ISOLATED_ROOTS | {MCP_PORTAL_ROOT} for doc in rendered.get(root, [])])
    errors.extend(validate_portal_single_writer(rendered, entries, scopes))
    errors.extend(validate_gitea_mcp_ownership(entries, scopes))
    production = set()
    owners = set()
    for ks, docs in entries:
        path = Path(ks['spec']['path']).as_posix()
        owners.add(path)
        identities = {normalized_resource(ks, doc, scopes)[0] for doc in docs}
        production.update(identities)
    # The standalone VM fixture is permanently retired. Its historical policies
    # must not be copied into production, even with modified specs.
    if RETIRED_MCP_ROOT in rendered or RETIRED_MCP_ROOT in owners or production & RETIRED_MCP_POLICIES:
        errors.append(f'Retired MCP fixture present: {RETIRED_MCP_ROOT}')
    for root in ISOLATED_ROOTS:
        if not rendered.get(root):
            errors.append(f'Missing isolated render: {root}')
        elif root in owners or any(normalized_resource({'spec': {}}, doc, scopes)[0]
                                   in production for doc in rendered[root]):
            errors.append(f'Isolated fixture included in production: {root}')
    return errors


def scopes_for(documents):
    scopes = {(group, kind): scope for (group, scope), kinds in SCOPE_GROUPS.items() for kind in kinds.split()}
    for doc in documents:
        if doc['apiVersion'].startswith('apiextensions.k8s.io/') and doc['kind'] == 'CustomResourceDefinition':
            spec = doc['spec']
            key = (spec['group'], spec['names']['kind'])
            scope = spec['scope']
            if scope not in {'Namespaced', 'Cluster'} or (key in scopes and scopes[key] != scope):
                raise InputError(f'Invalid or conflicting resource scope: {key}')
            scopes[key] = scope
    return scopes


def normalized_resource(owner, doc, scopes):
    meta = doc['metadata']
    api = doc['apiVersion']
    group = api.split('/', 1)[0] if '/' in api else ''
    kind = doc['kind']
    scope = scopes.get((group, kind))
    if scope is None:
        raise InputError(f'Unknown resource scope: {group}/{kind}; qualify its CRD contract')
    ns = '' if scope == 'Cluster' else owner['spec'].get('targetNamespace') or meta.get('namespace') or 'default'
    desired = copy.deepcopy(doc)
    if ns:
        desired['metadata']['namespace'] = ns
    return (group, kind, ns, meta['name']), desired


def validate(entries):
    scopes = scopes_for(doc for _, docs in entries for doc in docs)
    occurrences = defaultdict(list)
    refs = []
    declared = set()
    certificate_outputs = defaultdict(list)
    owner_specs = {}
    owners = set()
    errors = validate_cilium_policy_order(entries)
    for ks, docs in entries:
        owner = (ks['metadata'].get('namespace', 'default'), ks['metadata']['name'])
        if owner in owners:
            errors.append(f'Duplicate Flux owner entry: {owner}')
        owners.add(owner)
        owner_specs[owner] = ks['spec']
        for doc in docs:
            identity, desired = normalized_resource(ks, doc, scopes)
            occurrences[identity].append((owner, desired))
            group, kind, ns, name = identity
            if group == '' and kind == 'Secret':
                declared.add((ns, name))
            elif group == 'cert-manager.io' and kind == 'Certificate':
                output = desired.get('spec', {}).get('secretName')
                if isinstance(output, str) and output:
                    certificate_outputs[(ns, output)].append((owner, identity))
            for ref in production_refs_from_doc(desired, ns or None):
                refs.append((owner, identity, ref))
    for identity, copies in sorted(occurrences.items()):
        membership = [owner for owner, _ in copies]
        if len(membership) != len(set(membership)):
            errors.append(f'Duplicate resource occurrence: {identity}; owners={membership}')
        if any(doc != copies[0][1] for _, doc in copies[1:]):
            errors.append(f'Conflicting desired documents: {identity}; owners={membership}')
        if identity == WOTLK:
            if len(copies) != 2 or set(membership) != WOTLK_OWNERS:
                errors.append(f'Namespace/wotlk requires exact reviewed owners; owners={membership}')
        elif len(set(membership)) > 1:
            errors.append(f'Unexpected multiple ownership: {identity}; owners={membership}')
    if WOTLK not in occurrences:
        errors.append('Missing Namespace/wotlk and its reviewed owners')
    # Certificate.spec.secretName is controller-generated, not a rendered Secret.
    # Require a unique same-namespace producer, an active distinct Flux owner
    # waiting for readiness, and an explicit consumer dependency. Do not add a
    # name-only exception or treat an Issuer account key as a workload output.
    for ref, producers in sorted(certificate_outputs.items()):
        if len(producers) != 1 or ref in declared:
            errors.append(f'Conflicting Certificate Secret producers: {ref}')
    generated_references = []
    for owner, identity, (ns, name) in refs:
        if bootstrap_reference(ns, name) or (ns, name) in declared:
            continue
        producers = certificate_outputs.get((ns, name), [])
        if len(producers) == 1:
            producer, certificate = producers[0]
            spec = owner_specs[producer]
            direct_dependencies = {
                (dep.get('namespace', owner[0]), dep['name'])
                for dep in owner_specs[owner].get('dependsOn', [])
            }
            if (producer != owner and producer in direct_dependencies
                    and spec.get('suspend') in (None, False) and spec.get('wait') is True):
                generated_references.append({'owner': owner, 'resource': identity, 'namespace': ns,
                                             'name': name, 'producer': producer, 'certificate': certificate})
                continue
        errors.append(f'Unresolved Secret {ns or "<no-namespace>"}/{name}; owner={owner}; resource={identity}')
    receipt = {
        'owners': [{'namespace': ks['metadata'].get('namespace', 'default'), 'name': ks['metadata']['name'],
                    'path': ks['spec']['path'], 'resources': len(docs), 'dependsOn': ks['spec'].get('dependsOn', [])}
                   for ks, docs in entries],
        'ownerCount': len(owners),
        'dependencyEdges': sum(len(ks['spec'].get('dependsOn', [])) for ks, _ in entries),
        'ownerResourceEntries': sum(len(docs) for _, docs in entries),
        'distinctResourceIdentities': len(occurrences),
        'duplicateIdentities': [{'identity': identity, 'owners': [owner for owner, _ in copies]}
                                for identity, copies in sorted(occurrences.items()) if len(copies) > 1],
        'secretReferenceCount': len(refs),
        'certificateGeneratedReferences': generated_references,
        'allowlistedReferences': [{'owner': owner, 'resource': identity, 'namespace': ns, 'name': name}
                                 for owner, identity, (ns, name) in refs if bootstrap_reference(ns, name)],
    }
    return sorted(set(errors)), receipt


def longhorn_errors(entries):
    """Check all Flux-owned classes, including future application roots."""
    errors = []
    required = {
        'storage-minimal-available-percentage': '25',
        'storage-over-provisioning-percentage': '100',
        'concurrent-replica-rebuild-per-node-limit': '1',
        'allow-volume-creation-with-degraded-availability': 'false',
        'replica-soft-anti-affinity': 'false',
    }
    for _, documents in entries:
        for doc in documents:
            kind, name = doc['kind'], doc['metadata']['name']
            if kind == 'Setting' and doc['apiVersion'].startswith('longhorn.io/'):
                if required.get(name) == doc.get('value') and name in required:
                    del required[name]
            if kind == 'StorageClass' and doc.get('provisioner') == 'driver.longhorn.io':
                params = doc.get('parameters', {})
                if (params.get('numberOfReplicas') != '3'
                        or params.get('backupTargetName', 'default') != 'default'
                        or params.get('replicaSoftAntiAffinity', 'ignored') not in ('disabled', 'ignored')
                        or params.get('unmapMarkSnapChainRemoved', 'ignored') not in ('disabled', 'ignored')
                        or params.get('dataEngine', 'v1') != 'v1'
                        or params.get('dataLocality') == 'strict-local'):
                    errors.append(f'Unsafe Longhorn StorageClass {name}')
            if kind == 'HelmRelease' and name == 'longhorn':
                params = doc['spec']['values']['persistence']
                if (params.get('defaultClass') is not True or params.get('defaultClassReplicaCount') != 3
                        or params.get('backupTargetName') != 'default' or params.get('dataEngine') != 'v1'
                        or params.get('defaultDataLocality') != 'disabled'
                        or params.get('unmapMarkSnapChainRemoved') != 'ignored'):
                    errors.append('Unsafe Longhorn chart persistence defaults')
            if kind == 'Volume' and doc['apiVersion'].startswith('longhorn.io/'):
                spec = doc['spec']
                if (spec.get('numberOfReplicas') != 3 or spec.get('backupTargetName', 'default') != 'default'
                        or spec.get('replicaSoftAntiAffinity', 'ignored') not in ('disabled', 'ignored')
                        or spec.get('unmapMarkSnapChainRemoved', 'ignored') not in ('disabled', 'ignored')
                        or spec.get('dataEngine', 'v1') != 'v1'):
                    errors.append(f'Unsafe Longhorn Volume {name}')
    return errors + [f'Missing or unsafe Longhorn setting {key}' for key in required]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repo-root', type=Path, default=Path(__file__).resolve().parents[2])
    args = parser.parse_args()
    try:
        rendered = render_roots(args.repo_root.resolve())
        entries = production_entries(args.repo_root.resolve(), rendered)
        errors, receipt = validate(entries)
        errors.extend(validate_isolation(rendered, entries))
        errors.extend(longhorn_errors(entries))
        receipt['roots'] = list(rendered)
        receipt['rootCount'] = len(rendered)
        print(json.dumps(receipt, indent=2))  # identities/counts only; no resource payloads
        for error in errors:
            print(error, file=sys.stderr)
        return int(bool(errors))
    except InputError as error:
        print(str(error), file=sys.stderr)
        return 1
    except (OSError, ValueError, RuntimeError, KeyError, TypeError, AttributeError, subprocess.SubprocessError):
        # YAML/renderer exceptions can embed Secret contents. Keep failures safe
        # even for malformed inputs; unit tests inspect specific safe exceptions.
        print('Production graph collection failed; check source paths, resource documents and scope contracts (payload suppressed).', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
