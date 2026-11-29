"""Offline security contracts; live Entra/Cloudflare acceptance is separate."""
import base64
import copy
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest
import urllib.parse
import urllib.request
import uuid

import yaml

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location('access', ROOT / 'scripts/zabbix/build_access_bundle.py')
access = importlib.util.module_from_spec(spec)
spec.loader.exec_module(access)


class AccessContract(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        p = Path(cls.temp.name)
        subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes',
                        '-keyout', str(p / 'key'), '-out', str(p / 'cert'), '-days', '2',
                        '-subj', '/CN=Disposable-unit-fixture'], check=True, capture_output=True)
        cls.cert = (p / 'cert').read_text()
        cls.owner = {'tenant_id': str(uuid.uuid4()),
                     'group_object_ids': {k: str(uuid.uuid4()) for k in ['admin', 'operator', 'viewer']},
                     'cloudflare': {'team_name': 'unit-fixture', 'audience': 'a' * 64,
                                    'tunnel_credentials': {'AccountTag': 'b' * 32,
                                        'TunnelID': str(uuid.uuid4()),
                                        'TunnelSecret': base64.b64encode(b'x' * 32).decode()}}}
        cls.inventory = json.loads((ROOT / 'scripts/tests/fixtures/zabbix/modules-8.0.0.json').read_text())['modules']
        cls.roles = access.roles(cls.inventory)
        cls.bundle = access.build(cls.owner, cls.cert, cls.inventory)
        cls.plan = json.loads(cls.bundle['stringData']['native-plan.json'])['operations']

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def test_exact_group_ids_with_no_fallback_or_super_admin(self):
        self.assertEqual(self.plan[0], {'method': 'usergroup.update', 'params': {
            'usrgrpid': '@group.Guests', 'gui_access': 3, 'users_status': 1}})
        directory = next(op['params'] for op in self.plan if op['method'] == 'userdirectory.create')
        self.assertEqual({p['name'] for p in directory['provision_groups']}, set(self.owner['group_object_ids'].values()))
        self.assertEqual(directory['username_attribute'], access.CLAIMS['username'])
        self.assertEqual(directory['group_name'], access.CLAIMS['groups'])
        self.assertEqual(directory['scim_status'], 0)
        self.assertNotIn('*', str(directory['provision_groups']))
        self.assertEqual([r['type'] for r in self.roles.values()], [2, 1, 1])
        auth = self.plan[-1]['params']
        self.assertEqual(auth['disabled_usrgrpid'], '@group.disabled')
        self.assertEqual((auth['authentication_type'], auth['http_auth_enabled']), (0, 0))

    def test_overlapping_user_roles_choose_operator_before_viewer(self):
        # Native 8.0 sorts type DESC then name ASC; runtime fixtures are retained
        # separately. This guards the names whose order is security-relevant.
        roles = self.roles
        self.assertLess(roles['operator']['name'], roles['viewer']['name'])
        self.assertGreater(roles['admin']['type'], roles['operator']['type'])

    def test_explicit_rules_cover_every_native_current_permission(self):
        fixture = json.loads((ROOT / 'scripts/tests/fixtures/zabbix/role-permissions-8.0.0.json').read_text())
        self.assertEqual(fixture['nativeVersion'], '8.0.0')
        # Captured via native role.get, independently of the plan builder. Missing
        # entries inherit enabled creation defaults in 8.0.0 despite the new
        # default_access=0. Both full explicit coverage and default flags matter.
        for role in self.roles.values():
            native = fixture['permissionsByType'][str(role['type'])]
            for field in ['ui', 'actions']:
                self.assertEqual(sorted(r['name'] for r in role['rules'][field]), native[field])

    def test_roles_deny_api_scripts_and_new_permissions_by_default(self):
        for role in self.roles.values():
            rules = role['rules']
            for field in ['ui.default_access', 'modules.default_access', 'api.access', 'actions.default_access']:
                self.assertEqual(rules[field], 0)
            actions = {a['name']: a['status'] for a in rules['actions']}
            self.assertEqual(actions['execute_scripts'], 0)
            self.assertEqual(actions['manage_api_tokens'], 0)
            self.assertEqual(actions['invoke_execute_now'], 0)
            ui = {u['name']: u['status'] for u in rules['ui']}
            self.assertEqual(ui['services.services'], 0)
            self.assertEqual(ui['apm.traces'], 0)
            self.assertEqual((rules['services.read.mode'], rules['services.write.mode']), (0, 0))
            self.assertEqual({u['name'] for u in rules['ui'] if u['status']}, {
                'monitoring.dashboard', 'monitoring.problems', 'monitoring.hosts',
                'monitoring.latest_data', 'monitoring.maps',
            } | ({'configuration.hosts', 'configuration.maintenance'} if role['type'] == 2 else set()))
        self.assertEqual({a['name'] for a in self.roles['admin']['rules']['actions'] if a['status']},
                         {'acknowledge_problems', 'add_problem_comments', 'edit_maintenance',
                          'change_severity', 'suppress_problems', 'close_problems'})
        self.assertTrue(all(a['status'] == 0 for a in self.roles['viewer']['rules']['actions']))
        self.assertEqual({a['name'] for a in self.roles['operator']['rules']['actions'] if a['status']},
                         {'acknowledge_problems', 'add_problem_comments'})

    def test_only_exact_qualified_native_builtins_are_enabled(self):
        fixture = json.loads((ROOT / 'scripts/tests/fixtures/zabbix/modules-8.0.0.json').read_text())
        self.assertEqual(fixture['nativeVersion'], '8.0.0')
        manifests = {m['id']: m['relative_path'] for m in fixture['manifests']}
        self.assertEqual(set(access.BUILTIN_MODULES), set(manifests))
        self.assertEqual(manifests, {m['id']: m['relative_path'] for m in self.inventory})
        inventory = self.inventory + [
            {'moduleid': '9001', 'id': 'thirdparty', 'relative_path': 'modules/thirdparty', 'status': '1'},
            {'moduleid': '9002', 'id': 'futurewidget', 'relative_path': 'widgets/futurewidget', 'status': '1'}]
        for role in access.roles(inventory).values():
            rules = role['rules']
            self.assertEqual(rules['modules.default_access'], 0)
            allowed = {m['moduleid'] for m in rules['modules'] if m['status']}
            self.assertEqual(allowed, {m['moduleid'] for m in self.inventory})
            self.assertEqual([m['status'] for m in rules['modules'] if m['moduleid'] in ('9001', '9002')], [0, 0])

    def test_module_inventory_fails_closed_on_missing_ambiguous_or_unqualified_builtin(self):
        mutations = [
            lambda m: m.pop(),
            lambda m: m.append(copy.deepcopy(m[0])),
            lambda m: m[0].update(moduleid='0'),
            lambda m: m[0].update(moduleid='@module.clock'),
            lambda m: m[0].update(relative_path='modules/' + m[0]['id']),
            lambda m: m[0].update(status='0'),
            lambda m: m[0].update(moduleid=m[1]['moduleid']),
        ]
        for mutate in mutations:
            inventory = copy.deepcopy(self.inventory)
            mutate(inventory)
            with self.subTest(mutation=mutate), self.assertRaises(ValueError):
                access.module_rules(inventory)

    def test_host_permissions_are_explicit_and_deprovisioned_group_disabled(self):
        groups = [op['params'] for op in self.plan if op['method'] == 'usergroup.create']
        self.assertEqual([g['hostgroup_rights'] for g in groups[:3]], [
            [{'id': '@hostgroup.Applications', 'permission': 3},
             {'id': '@hostgroup.Kubernetes', 'permission': 3}],
            [{'id': '@hostgroup.Applications', 'permission': 3},
             {'id': '@hostgroup.Kubernetes', 'permission': 3}],
            [{'id': '@hostgroup.Applications', 'permission': 2},
             {'id': '@hostgroup.Kubernetes', 'permission': 2}]])
        self.assertEqual((groups[-1]['gui_access'], groups[-1]['users_status']), (3, 1))

    def test_both_response_and_assertion_must_be_signed(self):
        directory = next(op['params'] for op in self.plan if op['method'] == 'userdirectory.create')
        self.assertEqual((directory['sign_messages'], directory['sign_assertions']), (1, 1))
        self.assertEqual((directory['sign_authn_requests'], directory['encrypt_assertions']), (0, 0))
        self.assertEqual(directory['slo_url'], '')
        patch = yaml.safe_load((ROOT / 'infra/zabbix-access/frontend.yaml').read_text())
        env = {e['name']: e['value'] for e in patch['spec']['template']['spec']['containers'][0]['env']}
        settings = json.loads(env['ZBX_SSO_SETTINGS'])
        self.assertTrue(settings['strict'])
        self.assertFalse(settings['use_proxy_headers'])
        self.assertEqual(settings['baseurl'], 'https://zabbix.cooked.beer/')
        self.assertEqual(env['ZBX_CERT_STORAGE'], 'file')

    def test_connector_validates_access_jwt_for_all_paths(self):
        config = yaml.safe_load(self.bundle['stringData']['config.yaml'])
        ingress = config['ingress']
        self.assertEqual(len(ingress), 2)
        self.assertEqual(ingress[0]['service'], 'http://127.0.0.1:8081')
        self.assertNotIn('path', ingress[0])
        self.assertEqual(ingress[0]['originRequest']['access'], {
            'required': True, 'teamName': 'unit-fixture', 'audTag': ['a' * 64]})
        self.assertEqual(ingress[1], {'service': 'http_status:404'})

    def test_invalid_or_ambiguous_identity_and_access_inputs_fail_closed(self):
        mutations = [
            lambda o: o['group_object_ids'].update(admin='*'),
            lambda o: o['group_object_ids'].update(admin=o['group_object_ids']['viewer']),
            lambda o: o.update(tenant_id='00000000-0000-0000-0000-000000000000'),
            lambda o: o['cloudflare'].update(team_name='example.com/escape'),
            lambda o: o['cloudflare'].update(audience=''),
            lambda o: o['cloudflare']['tunnel_credentials'].update(TunnelID=access.SHARED_TUNNEL),
            lambda o: o['cloudflare']['tunnel_credentials'].update(TunnelSecret='bad'),
        ]
        for mutate in mutations:
            owner = copy.deepcopy(self.owner)
            mutate(owner)
            with self.subTest(owner_field_validation=True), self.assertRaises(ValueError):
                access.build(owner, self.cert, self.inventory)

    def test_malformed_or_private_key_certificate_is_rejected(self):
        for cert in ['', 'not a certificate', self.cert * 2, self.cert + '\nPRIVATE KEY']:
            with self.assertRaises(ValueError):
                access.build(self.owner, cert, self.inventory)

    def test_activation_uses_encrypted_bundle_and_keeps_frontend_on_loopback(self):
        flux = yaml.safe_load((ROOT / 'clusters/home/infrastructure/zabbix-kustomization.yaml').read_text())
        self.assertEqual(flux['spec']['path'], './infra/zabbix-access')
        self.assertEqual(flux['spec']['decryption'], {'provider': 'sops', 'secretRef': {'name': 'sops-age'}})
        overlay = yaml.safe_load((ROOT / 'infra/zabbix-access/kustomization.yaml').read_text())
        self.assertEqual(overlay['resources'], ['../zabbix', '../../secrets/zabbix-access.enc.yaml'])
        self.assertNotIn('zabbix-access', (ROOT / 'infra/cloudflared/config.yaml').read_text())
        config = (ROOT / 'infra/zabbix-access/nginx.conf').read_text()
        self.assertIn('listen 127.0.0.1:8080;', config)
        self.assertIn('listen 127.0.0.1:8081;', config)
        self.assertNotIn('listen-ipv6', config)
        self.assertIn('if ($arg_reconnect != 1) { return 302 https://zabbix.cooked.beer/index_sso.php; }', config)
        self.assertIn('if ($arg_enter != "") { return 403; }', config)
        self.assertIn('api_jsonrpc|api_scim|setup', config)
        params = (ROOT / 'infra/zabbix-access/fastcgi_params').read_text()
        self.assertIn('HTTPS $zabbix_https', params)
        self.assertNotIn('$http_x_forwarded', params)

    def test_owner_bundle_has_only_encrypted_data_and_expected_sops_recipient(self):
        # Inspect structure only. Never decrypt or include payloads in failures.
        bundle = yaml.safe_load((ROOT / 'secrets/zabbix-access.enc.yaml').read_text())
        self.assertEqual(set(bundle), {'apiVersion', 'kind', 'metadata', 'type', 'stringData', 'sops'})
        self.assertEqual((bundle['apiVersion'], bundle['kind'], bundle['type']), ('v1', 'Secret', 'Opaque'))
        self.assertEqual(bundle['metadata'], {'name': 'zabbix-access', 'namespace': 'zabbix'})
        self.assertEqual(set(bundle['stringData']), {'config.yaml', 'credentials.json', 'idp.crt', 'native-plan.json'})
        encrypted = re.compile(r'^ENC\[AES256_GCM,data:[A-Za-z0-9+/=]+,iv:[A-Za-z0-9+/=]+,tag:[A-Za-z0-9+/=]+,type:str\]$')
        self.assertTrue(all(isinstance(v, str) and encrypted.fullmatch(v)
                            for v in bundle['stringData'].values()), 'All bundle values must be encrypted')
        sops = bundle['sops']
        self.assertEqual(sops['encrypted_regex'], '^(data|stringData)$')
        self.assertTrue(bool(encrypted.fullmatch(sops['mac'])), 'SOPS MAC must be encrypted')
        self.assertTrue(bool(sops['lastmodified'] and sops['version']), 'SOPS metadata must be present')
        recipient = yaml.safe_load((ROOT / '.sops.yaml').read_text())['creation_rules'][0]['age']
        self.assertEqual(len(sops['age']), 1)
        self.assertTrue(sops['age'][0]['recipient'] == recipient, 'Use the repository age recipient')
        self.assertTrue(sops['age'][0]['enc'].startswith('-----BEGIN AGE ENCRYPTED FILE-----\n'))
        self.assertFalse(any(sops.get(k) for k in ('kms', 'gcp_kms', 'azure_kv', 'hc_vault', 'pgp')))

    def test_certificate_and_tunnel_credentials_are_separate_projections(self):
        patch = yaml.safe_load((ROOT / 'infra/zabbix-access/frontend.yaml').read_text())
        volumes = patch['spec']['template']['spec']['volumes']
        self.assertEqual([i['key'] for i in volumes[0]['secret']['items']], ['idp.crt'])
        self.assertEqual({i['key'] for i in volumes[1]['secret']['items']}, {'config.yaml', 'credentials.json'})
        sidecar = patch['spec']['template']['spec']['containers'][1]
        self.assertTrue(sidecar['securityContext']['readOnlyRootFilesystem'])
        self.assertEqual(sidecar['securityContext']['capabilities']['drop'], ['ALL'])


@unittest.skipUnless(os.environ.get('ZABBIX_NATIVE_FIXTURE_URL'),
                     'Opt-in: disposable native 8.0.0 fixture only')
class NativeAccessContract(unittest.TestCase):
    """Attended local qualification; never target a production port-forward.

    Run against a clean, disposable database with stock fixture credentials:
    ZABBIX_NATIVE_FIXTURE_URL=http://127.0.0.1:<port>/api_jsonrpc.php
    python3 -m unittest discover -s scripts/tests -p test_zabbix_access.py
    """

    def call(self, method, params, token=None):
        request = urllib.request.Request(self.url, data=json.dumps({
            'jsonrpc': '2.0', 'id': 1, 'method': method, 'params': params}).encode(),
            headers={'Content-Type': 'application/json',
                     **({'Authorization': 'Bearer ' + token} if token else {})})
        with urllib.request.urlopen(request, timeout=20) as response:
            result = json.load(response)
        if 'error' in result:
            raise AssertionError((method, result['error']))
        return result['result']

    def test_native_effective_roles_modules_and_host_scope(self):
        self.url = os.environ['ZABBIX_NATIVE_FIXTURE_URL']
        parsed = urllib.parse.urlsplit(self.url)
        self.assertEqual((parsed.scheme, parsed.hostname, parsed.path),
                         ('http', '127.0.0.1', '/api_jsonrpc.php'))
        self.assertIsNotNone(parsed.port)
        self.assertFalse(parsed.username or parsed.password or parsed.query or parsed.fragment)
        self.assertEqual(self.call('apiinfo.version', {}), '8.0.0')
        admin = self.call('user.login', {'username': 'Admin', 'password': 'zabbix'})
        prefix = 'Disposable-RBAC-' + uuid.uuid4().hex[:12]
        cleanup = []
        try:
            # Both an existing unknown module and a module registered after role
            # creation must be denied. This exercises native creation defaults.
            unknown = self.call('module.create', {'id': prefix, 'relative_path': 'modules/' + prefix,
                                                  'status': 1}, admin)['moduleids'][0]
            cleanup.append(('module.delete', [unknown]))
            inventory = self.call('module.get', {'output': 'extend'}, admin)
            roles = access.roles(inventory)
            role_ids = {}

            def verify_roles(future=None):
                for kind, role in roles.items():
                    actual = self.call('role.get', {'roleids': [role_ids[kind]],
                                                   'output': 'extend', 'selectRules': 'extend'}, admin)[0]
                    self.assertEqual(int(actual['type']), role['type'])
                    for field, expected in role['rules'].items():
                        observed = actual['rules'][field]
                        if field in ('ui', 'actions'):
                            self.assertEqual({r['name']: int(r['status']) for r in observed},
                                             {r['name']: r['status'] for r in expected})
                        elif field == 'modules':
                            wanted = {r['moduleid']: r['status'] for r in expected}
                            if future:
                                wanted[future] = 0
                            self.assertEqual({str(r['moduleid']): int(r['status']) for r in observed}, wanted)
                        else:
                            self.assertEqual(int(observed), expected)

            for kind, role in roles.items():
                role['name'] = prefix + '-' + kind
                role_ids[kind] = self.call('role.create', role, admin)['roleids'][0]
                cleanup.append(('role.delete', [role_ids[kind]]))
            verify_roles()
            future = self.call('module.create', {'id': prefix + '-future',
                                                'relative_path': 'widgets/' + prefix + '-future',
                                                'status': 1}, admin)['moduleids'][0]
            cleanup.append(('module.delete', [future]))
            verify_roles(future)
            # Reconcile an existing role from deliberately broad fixture rules.
            refreshed = access.roles(self.call('module.get', {'output': 'extend'}, admin))
            for kind in roles:
                self.call('role.update', {'roleid': role_ids[kind], 'rules': {
                    'modules.default_access': 1, 'modules': [
                        {'moduleid': m['moduleid'], 'status': 1}
                        for m in self.call('module.get', {'output': 'extend'}, admin)]}}, admin)
                roles[kind]['rules'] = refreshed[kind]['rules']
                self.call('role.update', {'roleid': role_ids[kind],
                                         'rules': roles[kind]['rules']}, admin)
            verify_roles(future)

            groups, hosts = {}, {}
            for scope in ('Applications', 'Kubernetes', 'Unrelated'):
                group_id = self.call('hostgroup.create', {'name': prefix + '-' + scope}, admin)['groupids'][0]
                cleanup.append(('hostgroup.delete', [group_id]))
                groups[scope] = group_id
                host_id = self.call('host.create', {'host': prefix + '-' + scope,
                    'groups': [{'groupid': group_id}]}, admin)['hostids'][0]
                cleanup.append(('host.delete', [host_id]))
                hosts[scope] = host_id
            for kind in roles:
                group = {'name': prefix + '-SAML-' + kind, 'gui_access': 0, 'hostgroup_rights': [
                    {'id': groups[r['id'].removeprefix('@hostgroup.')], 'permission': r['permission']}
                    for r in access.hostgroup_rights(kind)]}
                gid = self.call('usergroup.create', group, admin)['usrgrpids'][0]
                cleanup.append(('usergroup.delete', [gid]))
                readback = self.call('usergroup.get', {'usrgrpids': [gid], 'output': 'extend',
                    'selectHostGroupRights': 'extend', 'selectTemplateGroupRights': 'extend'}, admin)[0]
                self.assertEqual({r['id']: int(r['permission']) for r in readback['hostgroup_rights']},
                                 {groups['Applications']: 2 if kind == 'viewer' else 3,
                                  groups['Kubernetes']: 2 if kind == 'viewer' else 3})
                self.assertEqual(readback['templategroup_rights'], [])
                uid = self.call('user.create', {'username': prefix + '-' + kind,
                    'passwd': 'Disposable-Only-8.0-Fixture!', 'roleid': role_ids[kind],
                    'usrgrps': [{'usrgrpid': gid}]}, admin)['userids'][0]
                cleanup.append(('user.delete', [uid]))
                token = self.call('user.login', {'username': prefix + '-' + kind,
                                                'password': 'Disposable-Only-8.0-Fixture!'})
                try:
                    with self.assertRaises(AssertionError) as denied:
                        self.call('host.get', {'output': ['hostid']}, token)
                    self.assertIn('No permissions to call', str(denied.exception))
                    # Fixture-only API enablement isolates the native host filter
                    # from the API-deny gate already verified above. Always reset.
                    self.call('role.update', {'roleid': role_ids[kind], 'rules': {'api.access': 1}}, admin)
                    visible = self.call('host.get', {'hostids': list(hosts.values()), 'output': ['hostid']}, token)
                    editable = self.call('host.get', {'hostids': list(hosts.values()), 'output': ['hostid'],
                                                      'editable': True}, token)
                    self.assertEqual({h['hostid'] for h in visible}, {hosts['Applications'], hosts['Kubernetes']})
                    self.assertEqual({h['hostid'] for h in editable}, set() if kind == 'viewer'
                                     else {hosts['Applications'], hosts['Kubernetes']})
                finally:
                    try:
                        self.call('user.logout', [], token)
                    finally:
                        self.call('role.update', {'roleid': role_ids[kind], 'rules': {'api.access': 0}}, admin)
            verify_roles(future)
        finally:
            # Delete dependants first regardless of the order fixtures were made.
            for method in ('user.delete', 'host.delete', 'usergroup.delete', 'hostgroup.delete',
                           'role.delete', 'module.delete'):
                for delete, ids in reversed(cleanup):
                    if delete == method:
                        self.call(delete, ids, admin)
            self.call('user.logout', [], admin)


if __name__ == '__main__':
    unittest.main()
