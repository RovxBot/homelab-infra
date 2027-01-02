"""Combined graph checks must not lose ownership or namespace boundaries."""
import contextlib
import copy
import io
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import check_production_graph as graph
from check_secret_refs import ALLOWLIST_NAMES, BOOTSTRAP_REFS, bootstrap_reference


def resource(kind='Secret', name='example', namespace='app', api='v1', **extra):
    meta = {'name': name}
    if namespace is not None:
        meta['namespace'] = namespace
    return {'apiVersion': api, 'kind': kind, 'metadata': meta, **extra}


def owner(name, docs, **spec):
    return ({'apiVersion': 'kustomize.toolkit.fluxcd.io/v1', 'kind': 'Kustomization',
             'metadata': {'name': name, 'namespace': 'flux-system'},
             'spec': {'path': './apps/example', **spec}}, docs)


def wotlk():
    ns = resource('Namespace', 'wotlk', None)
    return [owner('infrastructure', [copy.deepcopy(ns)]), owner('apps-wotlk', [ns])]


def isolated_mcp_policies():
    return [
        resource('CiliumNetworkPolicy', 'kubernetes-mcp-isolated-origin',
                 'diagnostics-pilot', 'cilium.io/v2'),
        resource('CiliumNetworkPolicy', 'cloudflared-mcp-isolated-dns-and-probes',
                 'cloudflared-mcp', 'cilium.io/v2'),
    ]


def gitea_mcp_certificate_owners():
    entries = []
    for phase, (group, kind, namespace, name) in graph.GITEA_MCP_CERT_RESOURCES.items():
        docs = [resource(kind, name, namespace or None, f'{group}/v1' if group else 'v1')]
        entries.append(owner(f'gitea-mcp-private-{phase}', docs,
                             path=f'./{graph.GITEA_MCP_CERT_ROOT}/{phase}'))
    return entries


def gitea_mcp_readonly_owners():
    entries = []
    for phase, identities in graph.GITEA_MCP_READONLY_RESOURCES.items():
        docs = [resource(kind, name.replace('<hash>', 'b2cg84mk65'), namespace,
                         'cilium.io/v2' if group == 'cilium.io' else f'{group}/v1' if group else 'v1')
                for group, kind, namespace, name in sorted(identities)]
        spec = {}
        if phase == 'readonly':
            next(doc for doc in docs if doc['kind'] == 'Deployment')['spec'] = {'replicas': 1}
        else:
            spec['healthCheckExprs'] = copy.deepcopy(graph.GITEA_MCP_POLICY_HEALTH)
        entries.append(owner(f'gitea-mcp-private-{phase}', docs, path=f'./{graph.GITEA_MCP_ROOT}/{phase}',
                             dependsOn=[{'name': name} for name in sorted(graph.GITEA_MCP_READONLY_DEPENDENCIES[phase])],
                             wait=True, prune=True, **spec))
    return entries


def consumer(name='example', namespace='app'):
    return resource('Deployment', name, namespace, 'apps/v1',
                    spec={'template': {'spec': {'containers': [{'env': [{'valueFrom': {
                        'secretKeyRef': {'name': 'credentials', 'key': 'password'}}}]}]}}})


class CombinedGraphTests(unittest.TestCase):
    def errors(self, entries):
        return graph.validate(wotlk() + entries)[0]

    def test_shared_tunnel_policy_cannot_block_cilium_bootstrap(self):
        policy = resource('CiliumNetworkPolicy', 'cloudflared-home-assistant',
                          'cloudflared', 'cilium.io/v2')
        cilium = owner('cilium', [], dependsOn=[{'name': 'infrastructure'}])
        entries = wotlk()
        entries[0][1].append(policy)
        self.assertEqual(graph.validate(entries + [cilium])[0], [
            'flux-system/infrastructure owns CiliumNetworkPolicy cloudflared-home-assistant'
            ' before Cilium can install its CRD',
        ])

        # A separate root still deadlocks if infrastructure waits for it.
        entries = wotlk() + [cilium, owner('cloudflared-policies', [policy], dependsOn=[
            {'name': 'infrastructure'}, {'name': 'cilium'},
        ])]
        self.assertEqual(graph.validate(entries)[0], [])
        entries[0][0]['spec']['dependsOn'] = [{'name': 'cloudflared-policies'}]
        self.assertEqual(graph.validate(entries)[0], [
            'flux-system/cloudflared-policies owns CiliumNetworkPolicy cloudflared-home-assistant'
            ' before Cilium can install its CRD',
        ])

    def test_cilium_policy_owners_wait_for_crd_installation(self):
        cilium = owner('cilium', [], dependsOn=[{'name': 'infrastructure'}])
        for name, policy, namespace in (
            ('apps-gitea', 'gitea-nodeport-forwarding', 'gitea'),
            ('kubernetes-mcp', 'kubernetes-mcp-apiserver', 'diagnostics'),
        ):
            with self.subTest(owner=name):
                docs = [resource('CiliumNetworkPolicy', policy, namespace, 'cilium.io/v2')]
                self.assertEqual(self.errors([cilium, owner(name, docs, dependsOn=[
                    {'name': 'infrastructure'},
                ])]), [
                    f'flux-system/{name} owns CiliumNetworkPolicy {policy}'
                    ' without a dependency on flux-system/cilium',
                ])
                self.assertEqual(self.errors([cilium, owner(name, docs, dependsOn=[
                    {'name': 'infrastructure'}, {'name': 'cilium'},
                ])]), [])

    def test_runner_policy_waits_for_cilium_through_gitea(self):
        cilium = owner('cilium', [], dependsOn=[{'name': 'infrastructure'}])
        gitea = owner('apps-gitea', [], dependsOn=[{'name': 'cilium'}])
        runners = owner('apps-gitea-runners', [resource(
            'CiliumNetworkPolicy', 'gitea-runner-apiserver', 'gitea-runners', 'cilium.io/v2',
        )], dependsOn=[{'name': 'apps-gitea'}, {'name': 'kyverno-policies'}])
        self.assertEqual(self.errors([cilium, gitea, runners]), [])
        gitea[0]['spec']['dependsOn'] = [{'name': 'infrastructure'}]
        self.assertEqual(self.errors([cilium, gitea, runners]), [
            'flux-system/apps-gitea-runners owns CiliumNetworkPolicy gitea-runner-apiserver'
            ' without a dependency on flux-system/cilium',
        ])

    def test_canary_must_be_rendered_and_excluded_from_production(self):
        root = 'ops/kubelet-serving-trust/canary'
        canary = resource('Job', 'kubelet-resource-canary', 'zabbix', 'batch/v1')
        pilot_root = 'infra/kubernetes-mcp/pilot'
        pilot = resource('Deployment', 'kubernetes-mcp-pilot', 'diagnostics-pilot', 'apps/v1')
        pilot_policy = resource('CiliumNetworkPolicy', 'kubernetes-mcp-pilot-apiserver',
                                'diagnostics-pilot', 'cilium.io/v2')
        home_root = 'clusters/home/apps/home-automation/policies'
        home_policy = resource('CiliumNetworkPolicy', 'mosquitto-ingress-candidate', 'mqtt', 'cilium.io/v2')
        wotlk_root = 'clusters/home/apps/wotlk/policies'
        wotlk_policy = resource('NetworkPolicy', 'wotlk-worldserver-candidate', 'wotlk', 'networking.k8s.io/v1')
        dashboard_root = 'clusters/home/apps/dashboard-security/policies'
        dashboard_policy = resource('NetworkPolicy', 'homepage-candidate', 'homepage', 'networking.k8s.io/v1')
        zabbix_root = 'infra/zabbix/policies'
        zabbix_policy = resource('NetworkPolicy', 'zabbix-postgres-ingress-candidate',
                                 'zabbix', 'networking.k8s.io/v1')
        kyverno_root = 'infra/kyverno/connectivity'
        kyverno_policy = resource('CiliumNetworkPolicy', 'kyverno-admission-controller-connectivity-candidate',
                                  'kyverno', 'cilium.io/v2')
        gatus_root = 'infra/observability/policies'
        gatus_policy = resource('CiliumNetworkPolicy', 'gatus-connectivity-candidate',
                                'monitoring', 'cilium.io/v2')
        flux_root = 'clusters/home/flux-system/policies'
        flux_policy = resource('CiliumNetworkPolicy', 'flux-source-controller-connectivity-candidate',
                               'flux-system', 'cilium.io/v2')
        coredns_root = 'infra/coredns/connectivity'
        coredns_policy = resource('CiliumNetworkPolicy', 'coredns-connectivity-candidate',
                                  'kube-system', 'cilium.io/v2')
        cert_manager_root = 'infra/cert-manager/connectivity'
        cert_manager_policy = resource('CiliumNetworkPolicy', 'cert-manager-controller-connectivity-candidate',
                                       'cert-manager', 'cilium.io/v2')
        cert_manager_fixture_root = cert_manager_root + '/staging'
        cert_manager_fixture = resource('Certificate', 'connectivity-staging', 'cert-manager-connectivity-fixture',
                                        'cert-manager.io/v1')
        backup_root = 'infra/backups/connectivity'
        backup_policy = resource('CiliumNetworkPolicy', 'longhorn-backup-egress-candidate',
                                 'longhorn-system', 'cilium.io/v2')
        rendered = {backup_root: [backup_policy], root: [canary], pilot_root: [pilot, pilot_policy], flux_root: [flux_policy],
                    home_root: [home_policy],
                    wotlk_root: [wotlk_policy], dashboard_root: [dashboard_policy],
                    zabbix_root: [zabbix_policy], gatus_root: [gatus_policy],
                    kyverno_root: [kyverno_policy], coredns_root: [coredns_policy],
                    cert_manager_root: [cert_manager_policy],
                    cert_manager_fixture_root: [cert_manager_fixture]}
        api_root = 'ops/network-policy/api-connectivity'
        api_policy = resource('CiliumNetworkPolicy', 'api-remote-identity', 'api-connectivity-fixture',
                              'cilium.io/v2')
        rendered[api_root] = [api_policy]
        storage_root = 'ops/network-policy/storage-qualification'
        storage_class = resource('StorageClass', 'storage-qualification', None, 'storage.k8s.io/v1')
        rendered[storage_root] = [storage_class]
        longhorn_root = 'infra/longhorn/connectivity'
        longhorn_policy = resource('CiliumNetworkPolicy', 'longhorn-manager-connectivity-candidate',
                                   'longhorn-system', 'cilium.io/v2')
        rendered[longhorn_root] = [longhorn_policy]
        gitea_root = 'infra/gitea-mcp'
        gitea_policy = resource('CiliumNetworkPolicy', 'cloudflared-mcp-gitea-private-egress',
                                'cloudflared-mcp', 'cilium.io/v2')
        rendered[gitea_root + '/foundation'] = [gitea_policy]
        for profile in ('base', 'development'):
            rendered[gitea_root + '/' + profile] = [
                resource('Deployment', 'gitea-mcp-private-' + profile, 'gitea-mcp-private', 'apps/v1'),
            ]
        portal_root = graph.MCP_PORTAL_ROOT
        portal = resource('Deployment', 'kubernetes-mcp-portal', 'diagnostics-pilot', 'apps/v1', spec={'replicas': 0})
        rendered[portal_root] = [portal]
        portal_owner = owner('kubernetes-mcp-portal', [portal], path='./' + portal_root, suspend=False)
        readonly_owners = gitea_mcp_readonly_owners()
        approved = wotlk() + gitea_mcp_certificate_owners() + readonly_owners + [portal_owner]
        self.assertEqual(graph.validate_isolation(rendered, approved), [])
        self.assertTrue(graph.validate_isolation({}, wotlk()))
        self.assertTrue(graph.validate_isolation({root: []}, wotlk()))
        # Reject direct ownership, transitive composition, and a copied resource
        # with changed desired state, rather than only equal YAML documents.
        for entry in (owner('canary', [], path='./' + root),
                      owner('other', [canary]),
                      owner('other', [{**canary, 'spec': {'suspend': False}}]),
                      owner('flux-policies', [], path='./' + flux_root),
                      owner('flux-system', [flux_policy]),
                      owner('coredns-connectivity', [], path='./' + coredns_root),
                      owner('infrastructure', [coredns_policy]),
                      owner('private-gitea-mcp', [], path='./' + gitea_root + '/readonly'),
                      owner('private-gitea-mcp', [], path='./' + gitea_root + '/development'),
                      owner('infrastructure', readonly_owners[1][1]),
                      owner('infrastructure', rendered[gitea_root + '/development']),
                      owner('cloudflared-mcp', [gitea_policy]),
                      owner('infrastructure', [backup_policy]),
                      owner('backup-connectivity', [], path='./' + backup_root),
                      owner('cert-manager-connectivity', [], path='./' + cert_manager_root),
                      owner('infrastructure', [cert_manager_policy]),
                      owner('cert-manager-fixture', [], path='./' + cert_manager_fixture_root),
                      owner('infrastructure', [cert_manager_fixture]),
                      owner('pilot', [], path='./' + pilot_root),
                      owner('other', [pilot]),
                      owner('other', [pilot_policy]),
                      owner('kubernetes-mcp-portal', [], path='./' + portal_root),
                      owner('infrastructure', [portal]),
                      owner('home-automation-policies', [], path='./' + home_root),
                      owner('infrastructure-mosquitto', [home_policy]),
                      owner('wotlk-policies', [], path='./' + wotlk_root),
                      owner('apps-wotlk', [wotlk_policy]),
                      owner('dashboard-policies', [], path='./' + dashboard_root),
                      owner('apps-homepage', [dashboard_policy]),
                      owner('zabbix-policies', [], path='./' + zabbix_root),
                      owner('zabbix', [zabbix_policy]),
                      owner('kyverno-connectivity', [], path='./' + kyverno_root),
                      owner('infrastructure', [kyverno_policy]),
                      owner('gatus-policies', [], path='./' + gatus_root),
                      owner('monitoring', [gatus_policy]),
                      owner('api-connectivity', [], path='./' + api_root),
                      owner('infrastructure', [api_policy]),
                      owner('infrastructure', [storage_class]),
                      owner('storage-qualification', [], path='./' + storage_root),
                      owner('infrastructure', [longhorn_policy]),
                      owner('longhorn-connectivity', [], path='./' + longhorn_root)):
            with self.subTest(entry=entry):
                self.assertTrue(graph.validate_isolation(rendered, approved + [entry]))

    def test_gitea_certificate_ownership_requires_exact_owners_and_resources(self):
        readonly = gitea_mcp_readonly_owners()
        reviewed = gitea_mcp_certificate_owners()
        scopes = graph.scopes_for(doc for _, docs in reviewed + readonly for doc in docs)

        def errors(entries):
            return graph.validate_gitea_mcp_ownership(entries + readonly, scopes)

        self.assertEqual(errors(reviewed), [])
        for index, (ks, docs) in enumerate(reviewed):
            with self.subTest(phase=ks['metadata']['name']):
                others = reviewed[:index] + reviewed[index + 1:]
                for entries in (
                    others,
                    reviewed + [(ks, docs)],
                    others + [(ks, [])],
                    others + [(ks, docs + docs)],
                    others + [(ks, docs + [resource('Service', namespace=graph.GITEA_MCP_NAMESPACE)])],
                    others + [owner('unreviewed', docs, **ks['spec'])],
                    others + [owner(ks['metadata']['name'], docs,
                                    **(ks['spec'] | {'path': './' + Path(ks['spec']['path']).name}))],
                    reviewed + [owner('unexpected-copy', docs)],
                ):
                    self.assertTrue(errors(entries))
                suspended = copy.deepcopy(ks)
                suspended['spec']['suspend'] = True
                self.assertEqual(errors(others + [(suspended, docs)]), [])

        for kind, api in [('Deployment', 'apps/v1'), ('Service', 'v1'), ('CiliumNetworkPolicy', 'cilium.io/v2')]:
            with self.subTest(extra_kind=kind):
                extra = resource(kind, 'renamed-profile', graph.GITEA_MCP_NAMESPACE, api, spec={'replicas': 0})
                self.assertTrue(errors(reviewed + [owner('unrelated', [extra])]))

    def test_gitea_readonly_requires_separate_owners_and_exact_resources(self):
        certificates = gitea_mcp_certificate_owners()
        reviewed = gitea_mcp_readonly_owners()
        scopes = graph.scopes_for(doc for _, docs in certificates + reviewed for doc in docs)

        def errors(entries):
            return graph.validate_gitea_mcp_ownership(certificates + entries, scopes)

        self.assertEqual(errors(reviewed), [])
        for index, (ks, docs) in enumerate(reviewed):
            with self.subTest(phase=ks['metadata']['name']):
                others = [reviewed[1 - index]]
                wrong_owner = {**ks, 'metadata': {**ks['metadata'], 'namespace': 'default'}}
                for entries in (others, reviewed + [(ks, docs)], others + [(wrong_owner, docs)],
                                others + [(ks, docs[1:])], others + [(ks, docs + docs)],
                                reviewed + [owner('unexpected-copy', docs)]):
                    self.assertTrue(errors(entries))

        policies, (ks, docs) = reviewed
        service = next(doc for doc in docs if doc['kind'] == 'Service')
        for extra in (
            resource('Ingress', 'public', graph.GITEA_MCP_NAMESPACE, 'networking.k8s.io/v1'),
            resource('Deployment', 'gitea-mcp-private-development', 'other', 'apps/v1'),
            resource('CiliumNetworkPolicy', 'cloudflared-mcp-gitea-private-egress', 'cloudflared-mcp', 'cilium.io/v2'),
        ):
            with self.subTest(extra=extra['metadata']['name']):
                self.assertTrue(errors([policies, (ks, docs + [extra])]))
                self.assertTrue(errors(reviewed + [owner('unexpected', [extra])]))
        self.assertTrue(errors([policies, (ks, [doc for doc in docs if doc is not service]),
                                owner('other-service-owner', [service])]))

    def test_gitea_readonly_requires_ready_policy_and_certificate_dependencies(self):
        certificates = gitea_mcp_certificate_owners()
        reviewed = gitea_mcp_readonly_owners()
        scopes = graph.scopes_for(doc for _, docs in certificates + reviewed for doc in docs)
        for index, (ks, docs) in enumerate(reviewed):
            dependencies = ks['spec']['dependsOn']
            mutations = [
                {'wait': False}, {'prune': False}, {'suspend': True}, {'deletionPolicy': 'Orphan'},
                {'dependsOn': dependencies[1:]},
                {'dependsOn': dependencies + dependencies[:1]},
                {'dependsOn': [{**dependencies[0], 'namespace': 'default'}, *dependencies[1:]]},
                {'dependsOn': [{**dependencies[0], 'readyExpr': 'true'}, *dependencies[1:]]},
            ]
            if index == 0:
                mutations.append({'healthCheckExprs': []})
            for extra in mutations:
                with self.subTest(phase=ks['metadata']['name'], mutation=extra):
                    changed = {**ks, 'spec': ks['spec'] | extra}
                    self.assertTrue(graph.validate_gitea_mcp_ownership(
                        certificates + [reviewed[1 - index], (changed, docs)], scopes,
                    ))

    def test_gitea_readonly_allows_scale_to_zero_and_rejects_extra_replicas(self):
        policies, (ks, docs) = gitea_mcp_readonly_owners()
        certificates = gitea_mcp_certificate_owners()
        scopes = graph.scopes_for(doc for _, owned in certificates + [policies, (ks, docs)] for doc in owned)
        deployment = next(doc for doc in docs if doc['kind'] == 'Deployment')
        for replicas in (0, 1, 2, -1, True, None, '1'):
            with self.subTest(replicas=replicas):
                deployment['spec']['replicas'] = replicas
                errors = graph.validate_gitea_mcp_ownership(certificates + [policies, (ks, docs)], scopes)
                self.assertEqual(errors, [] if type(replicas) is int and replicas in (0, 1)
                                 else ['Gitea MCP read-only requires zero or one replica'])

    def test_portal_requires_reviewed_owner_and_at_most_one_replica(self):
        root = graph.MCP_PORTAL_ROOT
        portal = resource('Deployment', 'kubernetes-mcp-portal', 'diagnostics-pilot', 'apps/v1', spec={'replicas': 0})
        credential = resource('Secret', 'kubernetes-mcp-portal-oauth', 'diagnostics-pilot')
        docs = [portal, credential]
        rendered = {root: docs}
        scopes = graph.scopes_for(docs)
        def check(entries):
            return graph.validate_portal_single_writer(rendered, entries, scopes)
        def reviewed(resources=docs, **kwargs):
            return owner('kubernetes-mcp-portal', resources, **({'path': './' + root, 'suspend': False} | kwargs))
        good = reviewed()
        self.assertEqual(check([good]), [])
        for entry in ([], [reviewed(suspend=True)], [reviewed([portal])],
                      [reviewed(path='./apps/example')], [good, good],
                      [good, owner('other', [credential])], [owner('other', docs, path='./' + root)]):
            with self.subTest(entry=entry):
                self.assertTrue(check(entry))
        active = {**portal, 'spec': {'replicas': 1}}
        self.assertEqual(check([reviewed([active, credential])]), [])
        for value in (2, -1, None, False, True, '0', '1'):
            with self.subTest(replicas=value):
                changed = {**portal, 'spec': {'replicas': value}}
                self.assertIn('MCP portal requires zero or one replica', check([reviewed([changed, credential])]))
        self.assertTrue(check([reviewed([{**portal, 'spec': {}}, credential])]))

    def test_retired_mcp_fixture_cannot_return_and_connector_can_activate(self):
        root = 'ops/kubernetes-mcp/isolated'
        connector_path = './infra/cloudflared-mcp'
        shared = [
            resource('Namespace', 'cloudflared-mcp', None),
            resource('Deployment', 'cloudflared-mcp', 'cloudflared-mcp', 'apps/v1'),
            resource('NetworkPolicy', 'cloudflared-mcp', 'cloudflared-mcp', 'networking.k8s.io/v1'),
        ]
        connector = owner('cloudflared-mcp', shared, path=connector_path, suspend=False)
        rendered = {}
        baseline = graph.validate_isolation(rendered, [])
        self.assertNotIn(f'Missing isolated render: {root}', baseline)
        self.assertEqual(graph.validate_isolation(rendered, [connector]), baseline)
        blocked = f'Retired MCP fixture present: {root}'
        self.assertIn(blocked, graph.validate_isolation({root: isolated_mcp_policies()}, [connector]))
        self.assertIn(blocked, graph.validate_isolation(rendered, [connector, owner('isolated-mcp', [], path='./' + root)]))
        for policy in isolated_mcp_policies():
            with self.subTest(policy=policy['metadata']['name']):
                copied = {**policy, 'spec': {'egress': []}}
                self.assertIn(blocked, graph.validate_isolation(rendered, [connector, owner('other', [copied])]))

    def test_valid_cross_owner_reference(self):
        entries = [owner('consumer', [consumer()]), owner('secrets', [resource(name='credentials')])]
        self.assertEqual(self.errors(entries), [])
        receipt = graph.validate(wotlk() + entries)[1]
        self.assertEqual(receipt['ownerCount'], 4)
        self.assertEqual(receipt['ownerResourceEntries'], 4)
        self.assertEqual(receipt['distinctResourceIdentities'], 3)
        self.assertEqual(receipt['secretReferenceCount'], 1)

    def test_cert_manager_issuer_requires_a_local_token_and_certificate_generates_its_output(self):
        issuer = resource('Issuer', 'staging', 'pilot', 'cert-manager.io/v1', spec={
            'acme': {
                'privateKeySecretRef': {'name': 'account-created-by-cert-manager'},
                'solvers': [{'dns01': {'cloudflare': {'apiTokenSecretRef': {'name': 'credentials'}}}}],
            },
        })
        certificate = resource('Certificate', 'staging', 'pilot', 'cert-manager.io/v1',
                               spec={'secretName': 'tls-created-by-cert-manager'})
        issuance = owner('issuance', [issuer, certificate])
        credentials = resource(name='credentials', namespace='other')
        self.assertIn('Unresolved Secret pilot/credentials',
                      str(self.errors([issuance, owner('secrets', [credentials])])))
        credentials['metadata']['namespace'] = 'pilot'
        self.assertEqual(self.errors([issuance, owner('secrets', [credentials])]), [])

    def test_certificate_output_requires_unique_ready_dependency_and_local_namespace(self):
        cert = resource('Certificate', 'tls', 'app', 'cert-manager.io/v1',
                        spec={'secretName': 'credentials'})
        provider = owner('certificate', [cert], wait=True)
        workload = owner('consumer', [consumer()], dependsOn=[{'name': 'certificate'}])
        errors, receipt = graph.validate(wotlk() + [provider, workload])
        self.assertEqual(errors, [])
        self.assertEqual(receipt['certificateGeneratedReferences'], [{
            'owner': ('flux-system', 'consumer'),
            'resource': ('apps', 'Deployment', 'app', 'example'),
            'namespace': 'app', 'name': 'credentials',
            'producer': ('flux-system', 'certificate'),
            'certificate': ('cert-manager.io', 'Certificate', 'app', 'tls'),
        }])
        for entries in (
            [workload],
            [provider, owner('consumer', [consumer()])],
            [owner('certificate', [cert], wait=False), workload],
            [owner('certificate', [cert], wait=True, suspend=True), workload],
            [owner('certificate', [{**cert, 'spec': {'secretName': 'wrong'}}], wait=True), workload],
            [owner('certificate', [cert], wait=True, targetNamespace='other'), workload],
            [owner('certificate', [cert, consumer()], wait=True)],
            [provider, workload, owner('another', [
                resource('Certificate', 'second', 'app', 'cert-manager.io/v1',
                         spec={'secretName': 'credentials'})], wait=True)],
        ):
            with self.subTest(entries=entries):
                self.assertIn('Unresolved Secret app/credentials', str(self.errors(entries)))
        self.assertIn('Conflicting Certificate Secret producers',
                      str(self.errors([provider, workload, owner('static', [resource(name='credentials')])])))

    def test_suspended_certificate_output_requires_suspended_consumer(self):
        cert = resource('Certificate', 'tls', 'app', 'cert-manager.io/v1',
                        spec={'secretName': 'credentials'})
        provider = owner('certificate', [cert], wait=True, suspend=True)
        workload = owner('consumer', [consumer()], suspend=True, dependsOn=[{'name': 'certificate'}])
        errors, receipt = graph.validate(wotlk() + [provider, workload])
        self.assertEqual(errors, [])
        self.assertEqual(len(receipt['certificateGeneratedReferences']), 1)
        for entries in (
            [provider, owner('consumer', [consumer()], suspend=True)],
            [owner('certificate', [cert], suspend=True, wait=False), workload],
            [owner('certificate', [cert], suspend=True, wait=True, targetNamespace='other'), workload],
            [provider, owner('consumer', [consumer()], suspend=False, dependsOn=[{'name': 'certificate'}])],
        ):
            with self.subTest(entries=entries):
                self.assertIn('Unresolved Secret app/credentials', str(self.errors(entries)))

    @staticmethod
    def deployment_reference(shape, explicit_namespace=None):
        ref = {'name': 'credentials'}
        if explicit_namespace is not None:
            ref['namespace'] = explicit_namespace
        container = {'name': 'app', 'image': 'example.invalid/app:fixture'}
        if shape == 'env':
            container['env'] = [{'name': 'PASSWORD', 'valueFrom': {'secretKeyRef': {**ref, 'key': 'password'}}}]
        else:
            container['envFrom'] = [{'secretRef': ref}]
        return resource('Deployment', 'app', 'app', 'apps/v1', spec={
            'selector': {'matchLabels': {'app': 'fixture'}},
            'template': {'metadata': {'labels': {'app': 'fixture'}}, 'spec': {'containers': [container]}},
        })

    def test_deployment_env_and_envfrom_invalid_namespaces_cannot_resolve_remote_secrets(self):
        for shape in ['env', 'envFrom']:
            with self.subTest(shape=shape):
                doc = self.deployment_reference(shape, explicit_namespace='other')
                errors = self.errors([owner('workload', [doc]), owner('remote', [resource(name='credentials', namespace='other')])])
                self.assertIn('Unresolved Secret app/credentials', str(errors))

    def test_deployment_env_and_envfrom_missing_local_secret_fail(self):
        for shape in ['env', 'envFrom']:
            for secrets in [[], [resource(name='credentials', namespace='other')]]:
                with self.subTest(shape=shape, secrets=bool(secrets)):
                    errors = self.errors([owner('workload', [self.deployment_reference(shape)]), owner('secrets', secrets)])
                    self.assertIn('Unresolved Secret app/credentials', str(errors))

    def test_deployment_env_and_envfrom_valid_local_references_pass(self):
        for shape in ['env', 'envFrom']:
            with self.subTest(shape=shape):
                self.assertEqual(self.errors([owner('workload', [self.deployment_reference(shape)]),
                                              owner('secrets', [resource(name='credentials')])]), [])

    def test_invalid_local_namespace_field_is_ignored_by_resolution(self):
        for shape in ['env', 'envFrom']:
            with self.subTest(shape=shape):
                self.assertEqual(self.errors([owner('workload', [self.deployment_reference(shape, 'other')]),
                                              owner('secrets', [resource(name='credentials')])]), [])

    def test_inline_pod_csi_reference_cannot_resolve_remote_secret(self):
        doc = resource('Pod', 'inline-csi', 'app', spec={'volumes': [{'name': 'inline', 'csi': {
            'driver': 'example.invalid/csi', 'nodePublishSecretRef': {'name': 'credentials', 'namespace': 'other'}}}]})
        self.assertTrue(self.errors([owner('workload', [doc]), owner('remote', [resource(name='credentials', namespace='other')])]))
        self.assertEqual(self.errors([owner('workload', [doc]), owner('local', [resource(name='credentials')])]), [])

    def test_persistent_volume_csi_secret_references_keep_explicit_namespace(self):
        for field in ['nodeStageSecretRef', 'nodePublishSecretRef', 'controllerPublishSecretRef',
                      'controllerExpandSecretRef', 'nodeExpandSecretRef']:
            with self.subTest(field=field):
                doc = resource('PersistentVolume', 'csi', None, spec={'csi': {
                    field: {'name': 'credentials', 'namespace': 'storage'}}})
                self.assertEqual(self.errors([owner('volume', [doc]), owner('secrets', [resource(name='credentials', namespace='storage')])]), [])
                self.assertTrue(self.errors([owner('volume', [doc]), owner('secrets', [resource(name='credentials', namespace='app')])]))

    def test_missing_secret_reference_identifies_owner_without_payload(self):
        doc = consumer()
        doc['spec']['sentinel'] = 'PAYLOAD-MUST-NOT-APPEAR'
        errors = self.errors([owner('consumer', [doc])])
        self.assertIn('Unresolved Secret app/credentials', errors[0])
        self.assertIn('consumer', errors[0])
        self.assertNotIn('PAYLOAD-MUST-NOT-APPEAR', str(errors))

    def test_same_name_secret_in_other_namespace_cannot_resolve(self):
        self.assertTrue(self.errors([owner('consumer', [consumer()]),
                                     owner('secrets', [resource(name='credentials', namespace='other')])]))
        self.assertEqual(self.errors([owner('a', [consumer(namespace='one'), resource(name='credentials', namespace='one')]),
                                      owner('b', [consumer(namespace='two'), resource(name='credentials', namespace='two')])]), [])

    def test_effective_namespace_uses_flux_target_then_metadata_then_default(self):
        for target, source, expected in [('target', 'source', 'target'), (None, 'source', 'source'), (None, None, 'default')]:
            with self.subTest(target=target, source=source):
                ks, docs = owner('consumer', [consumer(namespace=source)], **({'targetNamespace': target} if target else {}))
                self.assertEqual(self.errors([(ks, docs), owner('secrets', [resource(name='credentials', namespace=expected)])]), [])
                self.assertTrue(self.errors([(ks, docs), owner('secrets', [resource(name='credentials', namespace='wrong')])]))

    def test_unnamespaced_secret_is_default_not_global_fallback(self):
        self.assertTrue(self.errors([owner('consumer', [consumer()]), owner('secrets', [resource(name='credentials', namespace=None)])]))
        self.assertEqual(self.errors([owner('consumer', [consumer(namespace=None)]), owner('secrets', [resource(name='credentials', namespace=None)])]), [])

    def test_explicit_cross_namespace_reference_and_cluster_scoped_csi_reference(self):
        pv = resource('PersistentVolume', 'pv', None, spec={'csi': {'nodeStageSecretRef': {'name': 'credentials', 'namespace': 'storage'}}})
        self.assertEqual(self.errors([owner('pv', [pv]), owner('secret', [resource(name='credentials', namespace='storage')])]), [])
        self.assertTrue(self.errors([owner('pv', [pv]), owner('secret', [resource(name='credentials', namespace='other')])]))

    def test_bootstrap_exceptions_remain_explicit(self):
        for name in ['flux-system', 'sops-age', 'wireguard-client-conf']:
            doc = resource('GitRepository', 'bootstrap', 'flux-system', 'source.toolkit.fluxcd.io/v1', spec={'secretRef': {'name': name}})
            # Source kind scope comes from its rendered CRD in production.
            crd = self.crd('source.toolkit.fluxcd.io', 'GitRepository', 'Namespaced')
            self.assertEqual(self.errors([owner('bootstrap', [doc, crd])]), [])
        self.assertEqual(ALLOWLIST_NAMES, {'flux-system', 'sops-age', 'wireguard-client-conf'})
        self.assertEqual(BOOTSTRAP_REFS, {('gitea-mcp-private', 'gitea-mcp-portal-owner')})
        self.assertTrue(bootstrap_reference('gitea-mcp-private', 'gitea-mcp-portal-owner'))
        self.assertFalse(bootstrap_reference('default', 'gitea-mcp-portal-owner'))

    def test_duplicate_occurrence_fails_even_when_identical(self):
        doc = resource()
        self.assertIn('Duplicate resource occurrence', str(self.errors([owner('same', [doc, copy.deepcopy(doc)])])))

    def test_unexpected_multiple_ownership_and_conflicting_documents(self):
        a = resource(); b = copy.deepcopy(a)
        errors = self.errors([owner('a', [a]), owner('b', [b])])
        self.assertIn('Unexpected multiple ownership', str(errors))
        b['data'] = {'key': 'PRIVATE-SENTINEL'}
        errors = self.errors([owner('a', [a]), owner('b', [b])])
        self.assertIn('Conflicting desired documents', str(errors))
        self.assertNotIn('PRIVATE-SENTINEL', str(errors))

    def test_api_versions_share_identity_and_effective_namespace_is_normalized(self):
        a = resource('Deployment', namespace=None, api='apps/v1')
        b = resource('Deployment', namespace='default', api='apps/v1beta2')
        errors = self.errors([owner('a', [a]), owner('b', [b])])
        self.assertIn('Unexpected multiple ownership', str(errors))
        self.assertIn('Conflicting desired documents', str(errors))

    def test_cluster_scope_is_not_inferred_from_metadata_or_kind_alone(self):
        a = resource('Node', 'worker', None)
        b = resource('Node', 'worker', 'ignored')
        self.assertIn('Unexpected multiple ownership', str(self.errors([owner('a', [a]), owner('b', [b])])) )
        # Longhorn Node is namespaced; same kind in core is cluster-scoped.
        self.assertEqual(self.errors([owner('a', [a, resource('Node', 'worker', 'one', 'longhorn.io/v1beta2')]),
                                      owner('b', [resource('Node', 'worker', 'two', 'longhorn.io/v1beta2')])]), [])

    def test_duplicate_owner_entry_is_rejected(self):
        entry = owner('same', [resource()])
        self.assertIn('Duplicate Flux owner entry', str(self.errors([entry, entry])))

    def test_wotlk_requires_exact_owners_even_if_documents_match(self):
        self.assertEqual(graph.validate(wotlk())[0], [])
        for entries in [[], wotlk()[:1], wotlk()[1:], wotlk() + [owner('extra', [resource('Namespace', 'wotlk', None)])]]:
            self.assertTrue(graph.validate(entries)[0])
        entries = wotlk(); entries[1][0]['metadata']['namespace'] = 'other'
        self.assertTrue(graph.validate(entries)[0])

    def test_wotlk_conflict_and_repeated_occurrence_fail(self):
        entries = wotlk(); entries[1][1][0]['metadata']['labels'] = {'pod-security.kubernetes.io/enforce': 'privileged'}
        self.assertIn('Conflicting desired documents', str(graph.validate(entries)[0]))
        entries = wotlk(); entries[1][1].append(copy.deepcopy(entries[1][1][0]))
        self.assertTrue(graph.validate(entries)[0])

    def test_wotlk_documents_must_match_even_for_cluster_namespace_aliases(self):
        entries = wotlk()
        entries[1][1][0]['metadata']['namespace'] = 'ignored-for-identity'
        self.assertIn('Conflicting desired documents', str(graph.validate(entries)[0]))

    @staticmethod
    def crd(group, kind, scope):
        return resource('CustomResourceDefinition', 'examples.' + group, None, 'apiextensions.k8s.io/v1',
                        spec={'group': group, 'names': {'kind': kind}, 'scope': scope})

    def test_rendered_crd_scope_is_used_and_unknown_scope_fails_closed(self):
        doc = resource('Example', namespace='one', api='example.io/v1')
        self.assertEqual(self.errors([owner('a', [self.crd('example.io', 'Example', 'Namespaced'), doc]),
                                      owner('b', [resource('Example', namespace='two', api='example.io/v1')])]), [])
        with self.assertRaisesRegex(ValueError, 'Unknown resource scope'):
            self.errors([owner('a', [doc])])
        for scope in ['invalid', 'Namespaced']:
            with self.assertRaisesRegex(ValueError, 'conflicting resource scope'):
                self.errors([owner('a', [self.crd('', 'Namespace', scope)])])

    def test_metallb_reviewed_crds_keep_namespace_and_owner_identity(self):
        for kind in ('IPAddressPool', 'L2Advertisement'):
            with self.subTest(kind=kind):
                a = resource(kind, 'vlan60-jellyfin', 'metallb-system', 'metallb.io/v1beta1')
                b = resource(kind, 'vlan60-jellyfin', 'other', 'metallb.io/v1beta1')
                self.assertEqual(self.errors([owner('a', [a]), owner('b', [b])]), [])
                self.assertIn('Unexpected multiple ownership',
                              str(self.errors([owner('a', [a]), owner('b', [a])])))
                self.assertIn('Unexpected multiple ownership',
                              str(self.errors([owner('a', [a]), owner('b', [b], targetNamespace='metallb-system')])))
                with self.assertRaisesRegex(ValueError, 'conflicting resource scope'):
                    graph.scopes_for([self.crd('metallb.io', kind, 'Cluster')])
        with self.assertRaisesRegex(ValueError, 'Unknown resource scope'):
            self.errors([owner('unknown', [resource('Unreviewed', api='metallb.io/v1beta1')])])

    def test_collection_failure_is_nonzero_and_payload_is_suppressed(self):
        with patch.object(graph, 'render_roots', side_effect=ValueError('PRIVATE-SENTINEL')), patch.object(sys, 'argv', ['check']), contextlib.redirect_stderr(io.StringIO()) as out:
            self.assertEqual(graph.main(), 1)
        self.assertNotIn('PRIVATE-SENTINEL', out.getvalue())

    def test_receipt_never_serializes_desired_documents(self):
        errors, receipt = graph.validate(wotlk() + [owner('secret', [resource(
            data={'secretName': 'PRIVATE-SENTINEL'}, stringData={'secretName': 'PRIVATE-SENTINEL'})])])
        self.assertEqual(errors, [])
        self.assertNotIn('PRIVATE-SENTINEL', str(receipt))


if __name__ == '__main__':
    unittest.main()
