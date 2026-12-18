"""Native template shape and preprocessing contracts; no live cluster access."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import time
import unittest
import uuid

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts/zabbix'))
import build_private_dns_profile as profile


def row(name, value=1, **labels):
    return {'name': name, 'value': str(value), 'labels': labels}


def inventory():
    ns = {'namespace': 'internal-dns'}
    dep = {**ns, 'deployment': 'internal-dns'}
    sl = {**ns, 'endpointslice': 'internal-dns-12345'}
    rows = [row('kube_deployment_spec_replicas', 2, **dep),
            row('kube_deployment_status_replicas_ready', 2, **dep),
            row('kube_replicaset_owner', **ns, replicaset='internal-dns-rs',
                owner_kind='Deployment', owner_name='internal-dns', owner_is_controller='true'),
            row('kube_endpointslice_labels', **sl, label_kubernetes_io_service_name='internal-dns'),
            row('kube_endpointslice_info', **sl, addresstype='IPv4')]
    for name, protocol, number in [('metrics', 'TCP', '9153'), ('dns-udp', 'UDP', '53'), ('dns-tcp', 'TCP', '53')]:
        rows.append(row('kube_endpointslice_ports', **sl, port_name=name, port_protocol=protocol, port_number=number))
    for i in (1, 2):
        pod = f'internal-dns-{i}'
        tags = {**ns, 'uid': f'00000000-0000-0000-0000-{i:012d}', 'pod': pod}
        ip = f'10.245.{i}.10'
        node = f'metal{i}'
        rows.extend([
            row('kube_pod_info', **tags, created_by_kind='ReplicaSet', created_by_name='internal-dns-rs',
                pod_ip=ip, host_ip='192.168.1.1', host_network='false', node=node),
            row('kube_pod_created', int(time.time()) - 60, **tags),
            row('kube_pod_status_ready', **tags, condition='true'),
            row('kube_endpointslice_endpoints', **sl, ready='true', serving='true', terminating='false',
                targetref_kind='Pod', targetref_name=pod, targetref_namespace='internal-dns',
                address=ip, endpoint_nodename=node),
        ])
    return rows


def snapshot():
    return [row('coredns_build_info', version='1.15.0'),
            row('process_start_time_seconds', time.time() - 30),
            row('coredns_dns_requests_total', 8400, proto='udp'),
            row('coredns_dns_responses_total', 5578, rcode='NOERROR'),
            row('coredns_dns_responses_total', 2822, rcode='NXDOMAIN'),
            row('coredns_forward_healthcheck_broken_total', 0),
            row('coredns_forward_max_concurrent_rejects_total', 0),
            row('coredns_panics_total', 0),
            row('coredns_proxy_request_duration_seconds_sum', 7.2,
                proxy_name='forward', to='10.96.0.10:53', rcode='NOERROR'),
            row('coredns_proxy_request_duration_seconds_count', 5578,
                proxy_name='forward', to='10.96.0.10:53', rcode='NOERROR')]


class ExportTests(unittest.TestCase):
    def test_native_additive_export(self):
        data = profile.build()
        self.assertEqual(data, profile.build())
        self.assertEqual(yaml.safe_load(profile.serialize(data)), data)
        export = data['zabbix_export']
        template, = export['templates']
        rule, = template['discovery_rules']
        self.assertEqual(export['version'], '8.0')
        self.assertEqual(template['template'], profile.NAME)
        self.assertNotIn('templates', template)
        for entry in [*template['items'], rule, *rule['item_prototypes'],
                      *rule['trigger_prototypes'], *export['triggers']]:
            self.assertEqual(uuid.UUID(entry['uuid']).version, 4)
            if 'key' in entry:
                self.assertTrue(entry['key'].startswith(profile.PREFIX))
        ksm = template['items'][0]
        pod = rule['item_prototypes'][0]
        self.assertEqual((ksm['verify_peer'], ksm['verify_host']), ('YES', 'YES'))
        self.assertEqual(pod['url'], 'http://{#IP}:9153/metrics')
        for item in (ksm, pod):
            self.assertEqual(item['follow_redirects'], 'NO')
            self.assertEqual(item['status_codes'], '200')
            self.assertEqual(item['delay'], '1m')
            self.assertEqual([p['type'] for p in item['preprocessing']],
                             ['JAVASCRIPT', 'PROMETHEUS_TO_JSON', 'JAVASCRIPT'])
        self.assertIn('namespace="internal-dns"', ksm['preprocessing'][0]['parameters'][0])
        self.assertEqual(rule['enabled_lifetime_type'], 'DISABLE_IMMEDIATELY')
        self.assertEqual(rule['lifetime'], '1d')
        self.assertEqual(len(rule['item_prototypes']), 19)
        self.assertEqual(len(template['items']), 9)
        self.assertEqual(len(rule['trigger_prototypes']), 3)
        for trigger in [*rule['trigger_prototypes'], *export['triggers']]:
            self.assertEqual(trigger['recovery_mode'], 'RECOVERY_EXPRESSION')
            self.assertIn('#3', trigger['recovery_expression'])
        self.assertNotIn('CHANGE_PER_SECOND', str(export))

    def test_current_manifest_contract(self):
        service = yaml.safe_load((ROOT / 'infra/internal-dns/resolver/service.yaml').read_text())
        deploy = yaml.safe_load((ROOT / 'infra/internal-dns/resolver/deployment.yaml').read_text())
        self.assertEqual(service['metadata']['name'], 'internal-dns')
        self.assertEqual({(p['name'], p['protocol'], p['port']) for p in service['spec']['ports']},
                         {('metrics', 'TCP', 9153), ('dns-udp', 'UDP', 53), ('dns-tcp', 'TCP', 53)})
        self.assertEqual(deploy['spec']['replicas'], int(profile.MACROS['MIN.REPLICAS'][0]))
        self.assertIn('v1.15.0@', deploy['spec']['template']['spec']['containers'][0]['image'])
        ksm = list(yaml.safe_load_all((ROOT / 'infra/zabbix/kubernetes/collectors.yaml').read_text()))[1]
        self.assertEqual(ksm['spec']['values']['metricLabelsAllowlist'],
                         ['endpointslices=[kubernetes.io/service-name]'])
        self.assertLessEqual(set(profile.build()['zabbix_export']['templates'][0]['items'][0]
                                 ['query_fields'][0]['value'].split(',')), set(ksm['spec']['values']['collectors']))
        cilium = yaml.safe_load((ROOT / 'infra/cilium/helmrelease.yaml').read_text())
        self.assertEqual(cilium['spec']['values']['ipam']['operator']['clusterPoolIPv4PodCIDRList'],
                         ['10.245.0.0/16'])


@unittest.skipUnless(shutil.which('node'), 'Node required for JS preprocessing simulation')
class PreprocessingTests(unittest.TestCase):
    def execute(self, script, rows, *, fail=False):
        source = (ROOT / 'scripts/zabbix' / script).read_text()
        result = subprocess.run(['node', '-e',
                                 'const input = require("fs").readFileSync(0,"utf8");'
                                 'console.log(new Function("value", process.argv[1])(input));', source],
                                input=json.dumps(rows), text=True, capture_output=True, timeout=10)
        if fail:
            self.assertNotEqual(result.returncode, 0)
            return
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_exact_service_join_and_replacement(self):
        rows = inventory()
        normal = self.execute('private_dns_discovery.js', rows)
        self.assertEqual(normal['topology'], 1)
        self.assertEqual(normal['count'], 2)
        # Rotate one Pod UID, address and endpoint with its name held stable.
        for r in rows:
            l = r['labels']
            if l.get('pod') == 'internal-dns-2':
                l['uid'] = '00000000-0000-0000-0000-000000000003'
                if 'pod_ip' in l:
                    l['pod_ip'] = '10.245.2.11'
            if l.get('targetref_name') == 'internal-dns-2':
                l['address'] = '10.245.2.11'
        replaced = self.execute('private_dns_discovery.js', rows)
        self.assertEqual(replaced['topology'], 1)
        self.assertNotEqual(normal['cohort'], replaced['cohort'])

    def test_mismatched_or_missing_inventory_never_scraped(self):
        for label, change in [('address', '10.96.0.10'), ('targetref_name','unowned'),
                              ('targetref_namespace', 'untrusted'), ('serving', 'false'),
                              ('terminating', 'true'), ('ready', 'false'), ('endpoint_nodename', 'other')]:
            with self.subTest(label=label):
                rows = inventory()
                rows[-1]['labels'][label] = change
                data = self.execute('private_dns_discovery.js', rows)
                self.assertEqual((data['topology'], data['count']), (0, 1))
        rows = inventory()
        rows[3]['labels']['label_kubernetes_io_service_name'] = 'other'
        self.assertEqual(self.execute('private_dns_discovery.js', rows)['count'], 0)
        rows = inventory()
        rows[5]['labels']['port_number'] = '80'
        self.assertEqual(self.execute('private_dns_discovery.js', rows)['count'], 0)
        rows = inventory()
        self.execute('private_dns_discovery.js', rows + [rows[-1]], fail=True)
        self.execute('private_dns_discovery.js', rows[1:], fail=True)
        rows[8]['labels']['pod_ip'] = '10.245.999.10'
        self.execute('private_dns_discovery.js', rows, fail=True)

    def test_counter_observations_and_optional_absence(self):
        result = self.execute('private_dns_snapshot.js', snapshot())
        self.assertEqual(result['responses']['NXDOMAIN'], 2822)
        self.assertEqual(result['responses']['SERVFAIL'], 0)
        self.assertEqual(result['forward_failures'], -1)
        self.assertEqual(result['interval'], 'unknown')
        self.assertAlmostEqual(result['forward_mean'], 7.2 / 5578)
        empty = [r for r in snapshot() if r['name'] in ('coredns_build_info', 'process_start_time_seconds',
                 'coredns_forward_healthcheck_broken_total', 'coredns_forward_max_concurrent_rejects_total',
                 'coredns_panics_total')]
        result = self.execute('private_dns_snapshot.js', empty)
        self.assertEqual((result['requests'], result['responses']['NOERROR'], result['forward_mean']), (-1, -1, -1))

    def test_invalid_snapshot_is_not_healthy(self):
        rows = snapshot()
        self.execute('private_dns_snapshot.js', rows[:-1], fail=True)
        self.execute('private_dns_snapshot.js', rows + [rows[-1]], fail=True)
        self.execute('private_dns_snapshot.js', [r for r in rows if r['name'] != 'coredns_panics_total'], fail=True)
        rows[-1]['labels']['to'] = '8.8.8.8:53'
        self.execute('private_dns_snapshot.js', rows, fail=True)
