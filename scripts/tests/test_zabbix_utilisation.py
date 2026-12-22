"""Offline coverage for the production-shaped Metrics API profile."""
import copy
import gzip
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
import uuid

import yaml

from test_zabbix_kubernetes import ROOT, profile


def sample(kind, value=1, **labels):
    encoded = ','.join(f'{key}={json.dumps(label)}' for key, label in labels.items())
    return f'kube_{kind}{{{encoded}}} {value}\n'


def metrics_list(kind, items):
    return {'kind': kind, 'apiVersion': 'metrics.k8s.io/v1beta1', 'items': items}


def metric(name, cpu, memory, namespace=None):
    data = {'metadata': {'name': name}, 'timestamp': '2026-12-20T01:59:47.123456789Z',
            'window': '30.123456s'}
    usage = {'cpu': cpu, 'memory': memory}
    if namespace:
        data['metadata']['namespace'] = namespace
        data['containers'] = [{'name': 'app', 'usage': usage}]
    else:
        data['usage'] = usage
    return data


def pod_inventory(namespace, name, kind, owner, phase='Running', node='metal0'):
    labels = {'namespace': namespace, 'pod': name, 'uid': name + '-uid'}
    return (sample('pod_info', node=node, **labels) +
            sample('pod_created', 1797728200, **labels) +
            sample('pod_status_phase', phase=phase, **labels) +
            sample('pod_owner', owner_kind=kind, owner_name=owner,
                   owner_is_controller='true' if kind else '', **labels) +
            sample('pod_container_status_running', container='app', **labels) +
            sample('pod_container_state_started', 1797728210, container='app', **labels))


def completed_job_inventory(count):
    """Generate retained KSM series for completed CronJob runs."""
    for index in range(count):
        job = f'backup-verification-{29800000 + index}'
        labels = {'namespace': 'batch', 'pod': f'{job}-p{index:04x}',
                  'uid': f'340f076a-2a7a-44b4-8151-{index:012x}'}
        yield (sample('pod_info', node=f'metal{index % 8}', host_ip='192.0.2.10',
                      pod_ip='198.51.100.4', created_by_kind='Job', created_by_name=job,
                      host_network='false', priority_class='', **labels) +
               sample('pod_created', 1797728200, **labels) +
               ''.join(sample('pod_status_phase', int(phase == 'Succeeded'), phase=phase, **labels)
                       for phase in ('Pending', 'Running', 'Succeeded', 'Failed', 'Unknown')) +
               sample('pod_owner', owner_kind='Job', owner_name=job,
                      owner_is_controller='true', **labels) +
               sample('pod_container_status_running', 0, container='verify-backup', **labels) +
               sample('job_owner', namespace='batch', job_name=job, owner_kind='CronJob',
                      owner_name='backup-verification', owner_is_controller='true'))


class MetricsSnapshot(unittest.TestCase):
    def setUp(self):
        self.nodes = metrics_list('NodeMetricsList', [])
        self.pods = metrics_list('PodMetricsList', [])
        self.inventory = ''
        for idx in range(8):
            name = f'metal{idx}'
            self.nodes['items'].append(metric(name, '750000000n', '2Gi'))
            self.inventory += (sample('node_info', node=name) +
                               sample('node_created', 1797728200, node=name) +
                               sample('node_status_allocatable', 4, node=name, resource='cpu', unit='core') +
                               sample('node_status_allocatable', 8589934592,
                                      node=name, resource='memory', unit='byte'))
        for ns in ('test', 'batch', 'idle'):
            self.inventory += sample('namespace_created', 1797728200, namespace=ns)
        self.inventory += pod_inventory('test', 'web-1', 'ReplicaSet', 'web-rs')
        self.inventory += pod_inventory('test', 'web-2', 'ReplicaSet', 'web-rs')
        self.inventory += pod_inventory('batch', 'task-1', 'Job', 'task')
        self.inventory += pod_inventory('idle', 'old', '', '', phase='Succeeded')
        self.inventory += pod_inventory('idle', 'waiting', '', '', phase='Pending', node='')
        self.inventory += sample('replicaset_owner', namespace='test', replicaset='web-rs',
                                 owner_kind='Deployment', owner_name='web', owner_is_controller='true')
        self.inventory += sample('job_owner', namespace='batch', job_name='task', owner_kind='CronJob',
                                 owner_name='schedule', owner_is_controller='true')
        self.pods['items'] = [metric('web-1', '500m', '64Mi', 'test'),
                              metric('web-2', '250000u', '1e8', 'test'),
                              metric('task-1', '1.25', '100M', 'batch')]

    def run_snapshot(self, *, check=True):
        script = ROOT / 'scripts/zabbix/kubernetes_utilisation.js'
        result = subprocess.run(['node', '-e', '''
const fs = require('fs');
Date.now = () => Date.parse('2026-12-20T02:00:00Z');
const source = fs.readFileSync(process.argv[1], 'utf8');
process.stdout.write(new Function('value', source)(fs.readFileSync(0, 'utf8')));
''', str(script)], text=True, capture_output=True, check=check,
            input=f'--nodes--\n{json.dumps(self.nodes)}\n--pods--\n{json.dumps(self.pods)}\n'
                  f'--inventory--\n{self.inventory}')
        return json.loads(result.stdout) if check else result

    def test_bulk_usage_and_distinct_denominators(self):
        data = self.run_snapshot()
        self.assertEqual(data['healthy'], 1)
        self.assertEqual(data['node']['metal0']['cpu_percent'], 18.75)
        self.assertEqual(data['cluster']['cpu'], 6)
        self.assertEqual(data['cluster']['memory'], 16 * 1024**3)
        self.assertEqual(data['cluster']['memory_percent'], 25)
        self.assertEqual(data['namespace']['test']['cpu'], 0.75)
        self.assertEqual(data['namespace']['test']['cpu_percent'], 100 * 0.75 / 32)
        self.assertEqual(data['workload']['test/Deployment/web']['memory'], 64 * 1024**2 + 100_000_000)
        self.assertEqual(data['workload']['batch/CronJob/schedule']['cpu'], 1.25)
        self.assertNotIn('cpu', data['namespace']['idle'])

    def test_preprocessing_consumes_large_retained_inventory(self):
        tail = sample('namespace_created', 1797728200, namespace='end-of-snapshot')
        budget = 1024**2 - len(self.inventory) - len(tail)
        for job in completed_job_inventory(1_000):
            if budget < len(job):
                break
            self.inventory += job
            budget -= len(job)
        self.inventory += tail
        self.assertGreater(len(self.inventory.encode()), 1_040_000)
        data = self.run_snapshot()
        self.assertEqual(data['healthy'], 1)
        self.assertEqual(data['cluster']['cpu'], 6)
        self.assertIn('end-of-snapshot', data['namespace'])

    def test_partial_node_and_pod_coverage_emit_gaps_for_affected_rollups(self):
        self.nodes['items'][0]['timestamp'] = '2026-12-20T01:58:20Z'
        self.pods['items'].pop(0)
        data = self.run_snapshot()
        self.assertEqual((data['nodeMissing'], data['podMissing'], data['healthy']), (1, 1, 0))
        for row in (data['node']['metal0'], data['cluster'], data['namespace']['test'],
                    data['workload']['test/Deployment/web']):
            self.assertEqual(row['complete'], 0)
            self.assertNotIn('cpu', row)
            self.assertNotIn('memory_percent', row)
        self.assertEqual(data['node']['metal1']['cpu'], 0.75)
        self.assertEqual(data['namespace']['batch']['cpu'], 1.25)

    def test_missing_source_and_missing_allocatable_do_not_reuse_old_values(self):
        self.nodes = None
        self.inventory = self.inventory.replace(
            sample('node_status_allocatable', 4, node='metal0', resource='cpu', unit='core'), '')
        data = self.run_snapshot()
        self.assertEqual(data['nodeMissing'], 8)
        self.assertNotIn('cpu', data['cluster'])
        self.assertEqual(data['namespace']['batch']['cpu'], 1.25)
        self.assertNotIn('cpu_percent', data['namespace']['batch'])
        self.assertEqual(data['healthy'], 0)

    def test_invalid_quantities_and_timestamps_and_real_zero(self):
        self.nodes['items'][0]['usage']['cpu'] = '1e-999'
        self.nodes['items'][1]['usage']['memory'] = '1m'
        self.nodes['items'][2]['timestamp'] = '2026-12-20T02:00:06Z'
        self.nodes['items'][3]['timestamp'] = '2026-11-31T01:59:50Z'
        self.nodes['items'][4]['window'] = '0s'
        self.nodes['items'][5]['window'] = '1m0.01s'
        self.nodes['items'][6]['usage']['cpu'] = '0'
        self.nodes['items'][7]['window'] = '100.3ms'
        data = self.run_snapshot()
        self.assertEqual(data['nodeMissing'], 5)
        self.assertEqual(data['node']['metal5']['cpu'], 0.75)
        self.assertEqual(data['node']['metal6']['cpu'], 0)
        self.assertEqual(data['node']['metal7']['cpu'], 0.75)
        self.assertNotIn('cpu', data['cluster'])

    def test_container_coverage_restart_and_unresolved_controller(self):
        labels = {'namespace': 'test', 'pod': 'web-1', 'uid': 'web-1-uid', 'container': 'init'}
        self.inventory += sample('pod_init_container_status_running', **labels)
        self.inventory += sample('pod_init_container_state_started', 1797728210, **labels)
        self.assertEqual(self.run_snapshot()['podMissing'], 1)
        self.pods['items'][0]['containers'].append({'name': 'init', 'usage': {'cpu': '1m', 'memory': '1Ki'}})
        self.assertEqual(self.run_snapshot()['podMissing'], 0)
        self.inventory = self.inventory.replace('1797728210', '1797731980', 1)
        self.assertEqual(self.run_snapshot()['podMissing'], 1)

        self.inventory = '\n'.join(line for line in self.inventory.split('\n')
                                   if not line.startswith('kube_replicaset_owner'))
        data = self.run_snapshot()
        self.assertEqual(data['unattributedPods'], 2)
        self.assertNotIn('test/Deployment/web', data['workload'])
        self.assertIn('batch/CronJob/schedule', data['workload'])

    def test_truncated_duplicate_and_unmatched_data(self):
        self.pods['metadata'] = {'continue': 'page2'}
        self.assertEqual(self.run_snapshot()['podMissing'], 3)
        self.pods.pop('metadata')
        self.pods['items'].append(copy.deepcopy(self.pods['items'][0]))
        self.assertEqual(self.run_snapshot()['podMissing'], 3)
        self.pods['items'][-1] = metric('unknown-pod', '1m', '1Ki', 'test')
        data = self.run_snapshot()
        self.assertEqual(data['unmatchedPods'], 1)
        self.assertNotIn('cpu', data['namespace']['test'])
        self.assertIn('cpu', data['namespace']['batch'])
        self.inventory = ''
        self.assertNotEqual(self.run_snapshot(check=False).returncode, 0)


class MetricsProfile(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixture = ROOT / 'scripts/tests/fixtures/zabbix/template_kubernetes_cluster-8.0.0.yaml.gz'
        cls.raw = gzip.decompress(fixture.read_bytes())
        cls.baseline = profile.build(cls.raw, stackrox=True)[0]
        cls.combined = profile.build(cls.raw, stackrox=True, utilisation=True)[0]

    @staticmethod
    def identities(value, path=()):
        if isinstance(value, dict):
            if 'uuid' in value:
                yield path, (value['uuid'], value.get('key'))
            for name, child in value.items():
                yield from MetricsProfile.identities(child, (*path, name))
        elif isinstance(value, list):
            for index, child in enumerate(value):
                yield from MetricsProfile.identities(child, (*path, index))

    def test_combined_export_has_stable_unique_uuid_v4_identities(self):
        first = profile.serialize(self.combined)
        repeated, _ = profile.build(self.raw, stackrox=True, utilisation=True)
        self.assertEqual(first, profile.serialize(repeated))
        self.assertFalse(any(isinstance(event, yaml.AliasEvent) for event in yaml.parse(first)))
        exported = yaml.safe_load(first)
        self.assertEqual(exported, self.combined)

        baseline = dict(self.identities(self.baseline))
        combined = dict(self.identities(exported))
        self.assertEqual(baseline, {path: combined[path] for path in baseline})
        introduced = combined.keys() - baseline.keys()
        self.assertEqual(len(introduced), 21)
        uuids = [identifier for identifier, _ in combined.values()]
        for path in introduced:
            identifier, _ = combined[path]
            with self.subTest(path=path):
                self.assertRegex(identifier, r'\A[0-9a-f]{12}4[0-9a-f]{3}[89ab][0-9a-f]{15}\Z')
                self.assertEqual(uuid.UUID(hex=identifier).version, 4)
                self.assertEqual(uuids.count(identifier), 1)

    def test_opt_in_keeps_existing_ids_and_other_item_definitions(self):
        baseline = self.baseline['zabbix_export']['templates']
        candidate = self.combined['zabbix_export']['templates']
        self.assertEqual(baseline[1], candidate[1])
        old, new = ({i['key']: i for i in cluster['items']} for cluster in (baseline[0], candidate[0]))
        self.assertEqual(new['kube.metrics.snapshot']['status'], 'DISABLED')
        self.assertEqual(new['kube.metrics.snapshot']['delay'], '60s')
        self.assertEqual(new['kube.metrics.snapshot']['history'], '0')
        for key in {'cpu_usage', 'memory_usage', 'cpu_utilization', 'memory_utilization'}:
            before, after = old.pop('kube.cluster.' + key), new['kube.cluster.' + key]
            self.assertEqual(before['uuid'], after['uuid'])
            self.assertEqual(after['master_item'], {'key': 'kube.metrics.snapshot'})
            self.assertEqual(after['status'], 'ENABLED')
            self.assertTrue(all(t['status'] == 'DISABLED' for t in after.get('triggers', [])))
        self.assertEqual(old, {key: new[key] for key in old})
        old_rules, new_rules = ({d['key']: d for d in t['discovery_rules']} for t in (baseline[0], candidate[0]))
        changed_rule = 'kube.namespace.discovery'
        for key, rule in old_rules.items():
            if key != changed_rule:
                self.assertEqual(rule, new_rules[key])
        for before, after in zip(old_rules[changed_rule]['item_prototypes'],
                                 new_rules[changed_rule]['item_prototypes']):
            self.assertEqual((before['uuid'], before['key']), (after['uuid'], after['key']))
        self.assertEqual(new['kube.usage.healthy']['triggers'][0]['status'], 'DISABLED')

    def test_transport_two_bulk_requests_and_separate_credential_free_inventory(self):
        manifest = (ROOT / 'infra/zabbix/server.yaml').read_text()
        self.assertIn('path: kube.metrics.snapshot', manifest)
        source = (ROOT / 'infra/zabbix/kubernetes/api-health.sh').read_text()
        with tempfile.TemporaryDirectory() as directory:
            temp = Path(directory)
            helper = temp / 'kube.metrics.snapshot'
            (temp / 'token').write_text('test.projected.token\n')
            retained = ''.join(completed_job_inventory(265))
            self.assertGreaterEqual(len(retained.encode()), 439_000)
            discarded = 'kube_unused_metric{label="excluded"} 1\n'
            inventory_response = temp / 'inventory-response'
            inventory_response.write_text(retained + discarded)
            wget = temp / 'wget'
            wget.write_text('''#!/bin/sh
for arg do
  case "$arg" in
    --output-document=*) output=${arg#*=} ;;
    --config=*) config=${arg#*=} ;;
    --ca-certificate=*) ca=${arg#*=} ;;
    https://*) url=$arg ;;
  esac
done
printf '%s|%s|%s\n' "$url" "$config" "$ca" >> "CALL_LOG"
case "$url" in
  */v1beta1/nodes) grep -qx 'header = Authorization: Bearer test.projected.token' "$config" || exit 1
    printf '{"node":"test"}' > "$output" ;;
  */v1beta1/pods) grep -qx 'header = Authorization: Bearer test.projected.token' "$config" || exit 1
    printf 'discard me' > "$output"
    exit 8 ;;
  */metrics?*) [ -f "$config" ] || exit 2
    [ ! -s "$config" ] || exit 1
    [ "$(stat -c %a "$config")" = 600 ] || exit 1
    [ "$(stat -c %a "${config%/*}")" = 700 ] || exit 1
    cat "INVENTORY_RESPONSE" ;;
  *) exit 1 ;;
esac
'''.replace('CALL_LOG', str(temp / 'log'))
                .replace('INVENTORY_RESPONSE', str(temp / 'inventory-response')))
            wget.chmod(0o755)
            helper.write_text(source.replace('/usr/bin/wget', str(wget))
                              .replace('/var/run/zabbix-api-request', directory)
                              .replace('/var/run/zabbix-api', directory))
            result = subprocess.run(['sh', str(helper)], text=True, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stdout)
            self.assertEqual(result.stdout, '--nodes--\n{"node":"test"}\n--pods--\nnull\n'
                                            '--inventory--\n' + retained)
            call_lines = (temp / 'log').read_text().splitlines()
            self.assertEqual(len(call_lines), 3)
            calls = {url: (Path(config), ca) for url, config, ca in
                     (line.split('|') for line in call_lines)}
            api = 'https://kubernetes.default.svc/apis/metrics.k8s.io/v1beta1/'
            nodes_config, nodes_ca = calls[api + 'nodes']
            self.assertEqual(nodes_ca, str(temp / 'ca.crt'))
            self.assertEqual(calls[api + 'pods'], (nodes_config, nodes_ca))
            inventory_config, inventory_ca = calls[
                'https://zabbix-kube-state-metrics.zabbix.svc:8080/metrics?'
                'resources=nodes,namespaces,pods,replicasets,jobs']
            self.assertEqual(inventory_ca, '/var/lib/zabbix/ssl/ssl_ca/metrics.crt')
            self.assertNotEqual(inventory_config, nodes_config)
            self.assertEqual(inventory_config.parent, nodes_config.parent)
            self.assertEqual(inventory_config.parent.parent, temp)
            self.assertEqual(list(temp.glob('request.*')), [])
            for flag in ('--no-proxy', '--max-redirect=0', '--no-netrc'):
                self.assertIn(flag, source)
            self.assertNotIn('--no-check-certificate', source)

            repeats, padding = divmod(2_058_695 - len(retained) - 2, len(discarded))
            inventory_response.write_text(
                retained + discarded * repeats + '#' + ' ' * padding + '\n')
            streamed = subprocess.run(['sh', str(helper)], text=True, capture_output=True)
            self.assertEqual(streamed.returncode, 0)
            self.assertEqual(streamed.stdout, result.stdout)
            self.assertEqual(list(temp.glob('request.*')), [])

            oversized = ''.join(completed_job_inventory(800))
            self.assertGreater(len(oversized.encode()), 1024**2)
            inventory_response.write_text(oversized)
            result = subprocess.run(['sh', str(helper)], text=True, capture_output=True)
            self.assertEqual(result.returncode, 1)
            self.assertEqual(result.stdout, 'Kubernetes API transport or credential file unavailable\n')
            self.assertEqual(result.stderr, '')
            self.assertEqual(list(temp.glob('request.*')), [])
