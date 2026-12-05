"""Infrastructure source/security contracts; native runtime is a separate fixture."""
import copy
from pathlib import Path
import sys
import unittest
import uuid

import yaml

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'scripts/zabbix'))
import build_infrastructure_profile as profile


class InfrastructureContract(unittest.TestCase):
    def setUp(self):
        self.values=yaml.safe_load((ROOT/'infra/zabbix/infrastructure/collector-values.yaml').read_text())
        self.data=profile.build()
        self.template=self.data['zabbix_export']['templates'][0]

    def test_read_only_explicit_resource_allowlist(self):
        allowed={('kustomize.toolkit.fluxcd.io','kustomizations'),('helm.toolkit.fluxcd.io','helmreleases'),
                 *[('source.toolkit.fluxcd.io',r) for r in ['gitrepositories','ocirepositories','helmrepositories']],
                 *[('longhorn.io',r) for r in ['volumes','nodes','backuptargets','systembackups']]}
        observed=set()
        for rule in self.values['rbac']['extraRules']:
            self.assertEqual(rule['verbs'],['list','watch'])
            observed.update((g,r) for g in rule['apiGroups'] for r in rule['resources'])
        self.assertEqual(observed,allowed)
        self.assertTrue(self.values['selfMonitor']['enabled'])

    def test_metrics_never_export_free_form_or_secret_fields(self):
        config=self.values['customResourceState']['config']
        self.assertEqual(len(config['spec']['resources']),9)
        for resource in config['spec']['resources']:
            self.assertNotIn('*',str(resource))
            self.assertEqual(set(resource['labelsFromPath']),{'namespace','name'})
        for field in ['backupTargetURL','credentialSecret','annotations','message','url','lastAppliedRevision']:
            self.assertNotIn(field,str(config))

    def test_unique_metric_families_for_native_prometheus_parser(self):
        families=[r['metricNamePrefix']+'_'+m['name'] for r in self.values['customResourceState']['config']['spec']['resources'] for m in r['metrics']]
        self.assertEqual(len(families),len(set(families)))

    def test_deterministic_native_identity_and_serialization(self):
        self.assertEqual(self.data,profile.build())
        self.assertEqual(yaml.safe_load(profile.serialize(self.data)),self.data)
        def walk(x):
            if isinstance(x,dict):
                for k,v in x.items():
                    if k=='uuid': self.assertEqual(uuid.UUID(v).version,4)
                    else:walk(v)
            elif isinstance(x,list):
                for v in x:walk(v)
        walk(self.data)

    def test_existing_monitoring_and_projected_auth_not_in_extension(self):
        self.assertNotIn('KUBE.API.TOKEN',str(self.data))
        for item in self.template['items']:
            if item['type']=='HTTP_AGENT':
                self.assertEqual(item['verify_peer'],'YES')
                self.assertEqual(item['verify_host'],'YES')
                self.assertEqual(item['follow_redirects'],'NO')
                self.assertNotIn('headers',item)
        self.assertTrue(all(i['key'].startswith('infra.') for i in self.template['items']))
        self.assertNotIn('host_prototypes',str(self.data))

    def test_lost_entities_preserve_history_and_allow_missing_data_alert(self):
        for rule in self.template['discovery_rules']:
            self.assertEqual(rule['enabled_lifetime'],'1h')
            self.assertEqual(rule['lifetime'],'30d')
            self.assertEqual(rule['type'],'DEPENDENT')

    def test_backup_success_not_failed_job_disappearance_controls_recovery(self):
        rule=next(r for r in self.template['discovery_rules'] if r['key']=='infra.backup.job.discovery')
        self.assertTrue(all('kube_cronjob_' in i['preprocessing'][0]['parameters'][0] for i in rule['item_prototypes']))
        self.assertIn('success',rule['trigger_prototypes'][0]['recovery_expression'])
        self.assertNotIn('kube_job_status_failed',str(self.data))
        self.assertIn('policy="always"',str(self.data))
        self.assertIn('1468800',str(self.data)) # 17 days covers longest monthly gap + grace.

    def test_expected_cronjob_presence_is_independent_of_discovery(self):
        items={i['key']:i for i in self.template['items']}
        triggers=self.data['zabbix_export']['triggers']
        for namespace,name in profile.BACKUP_JOBS:
            key='infra.backup.job.present["'+namespace+'/'+name+'"]'
            self.assertEqual(items[key]['master_item']['key'],profile.MASTER)
            self.assertNotIn('error_handler',str(items[key]['preprocessing']))
            expected=next(t for t in triggers if t['name']=='Backup job '+namespace+'/'+name+': Expected CronJob missing')
            self.assertIn('last('+profile.path(key)+')=0',expected['expression'])
            self.assertIn('nodata('+profile.path(key),expected['expression'])

    def test_empty_collections_do_not_invalidate_shared_state(self):
        items={i['key']:i for i in self.template['items']}
        self.assertNotIn('homelab_',str(items[profile.MASTER]['preprocessing']))
        for key in ['infra.backup.archive.latest','infra.backup.archive.ready']:
            steps=items[key]['preprocessing']
            self.assertEqual(steps[0]['type'],'PROMETHEUS_TO_JSON')
            self.assertEqual(steps[1]['type'],'JAVASCRIPT')
            self.assertNotIn('error_handler',str(steps))

    def test_rates_have_no_failure_to_zero_fallback(self):
        items={i['key']:i for i in self.template['items']}
        telemetry=items['infra.ksm.telemetry']['preprocessing']
        self.assertEqual([s['type'] for s in telemetry],['MATCHES_REGEX','PROMETHEUS_TO_JSON','JAVASCRIPT'])
        for method in ['list','watch']:
            key='infra.ksm.'+method+'.errors'
            self.assertEqual(items[key]['preprocessing'][-1]['type'],'CHANGE_PER_SECOND')
            self.assertNotIn('error_handler',str(items[key]['preprocessing']))
            self.assertIn('nodata('+profile.path(key)+',5m)=1',profile.SOURCE_EXPR)
            recovery=profile.fresh('infra.backup.archive.ready')
            self.assertIn('nodata('+profile.path(key)+',90s)=0',recovery)
            self.assertIn('count('+profile.path(key)+',3m)>=3',recovery)
            self.assertIn('monoinc('+profile.path('infra.ksm.'+method+'.counter'),recovery)
        self.assertIn('changecount('+profile.path('infra.ksm.started'),recovery)

    def test_every_recovery_requires_recent_samples(self):
        triggers=copy.deepcopy(self.data['zabbix_export']['triggers'])
        for rule in self.template['discovery_rules']:triggers+=rule['trigger_prototypes']
        for trigger in triggers:
            self.assertEqual(trigger['recovery_mode'],'RECOVERY_EXPRESSION')
            self.assertIn('count(',trigger['recovery_expression'])
            self.assertIn('nodata(',trigger['recovery_expression'])
            self.assertNotIn('manual_close',trigger)
        self.assertIn('watch.errors',profile.SOURCE_EXPR)
        self.assertIn('list.errors',profile.SOURCE_EXPR)


class ZabbixNetworkPolicyTests(unittest.TestCase):
    @staticmethod
    def _documents(path):
        return list(yaml.safe_load_all((ROOT / path).read_text()))

    def test_monitoring_candidate_scopes_api_probes_and_collectors(self):
        policies = self._documents('infra/zabbix/policies/monitoring.yaml')
        server, frontend, collector = [policy['spec'] for policy in policies]
        account = 'io.cilium.k8s.policy.serviceaccount'
        server_labels = {'app': 'zabbix-server', account: 'zabbix-api-reader'}
        collector_labels = {
            'app.kubernetes.io/name': 'kube-state-metrics',
            'app.kubernetes.io/instance': 'zabbix-kube-state-metrics',
            account: 'zabbix-kube-state-metrics',
        }
        self.assertEqual(server['endpointSelector']['matchLabels'], server_labels)
        self.assertEqual(collector['endpointSelector']['matchLabels'], collector_labels)
        self.assertEqual(frontend['endpointSelector']['matchLabels'], {'app': 'zabbix-frontend'})

        def ports(*numbers):
            return [{'ports': [{'port': str(number), 'protocol': 'TCP'} for number in numbers]}]

        self.assertEqual(server['ingress'], [
            {'fromEndpoints': [{'matchLabels': {'app': 'zabbix-frontend'}}], 'toPorts': ports(10051)},
            {'fromEntities': ['host'], 'toPorts': ports(10051)},
        ])
        self.assertEqual(frontend['ingress'], [{'fromEntities': ['host'], 'toPorts': ports(2001)}])
        self.assertEqual(collector['ingress'], [
            {'fromEndpoints': [{'matchLabels': server_labels}], 'toPorts': ports(8080, 8081)},
            {'fromEntities': ['host'], 'toPorts': ports(8080, 8081)},
        ])
        self.assertIn({'toEndpoints': [{'matchLabels': collector_labels}], 'toPorts': ports(8080, 8081)},
                      server['egress'])
        for spec in (server, collector):
            self.assertEqual([rule for rule in spec['egress'] if 'toEntities' in rule], [
                {'toEntities': ['kube-apiserver'], 'toPorts': ports(6443)},
            ])
        self.assertFalse(any('toEntities' in rule for rule in frontend['egress']))

    def test_database_policy_matches_only_the_two_database_clients(self):
        zabbix = Path('infra/zabbix')
        service, database = self._documents(zabbix / 'postgres.yaml')
        selector = {'app': 'zabbix-postgres'}
        self.assertEqual(service['spec']['type'], 'ClusterIP')
        self.assertEqual(service['spec']['selector'], selector)
        self.assertEqual(database['spec']['template']['metadata']['labels'], selector)
        self.assertEqual(service['spec']['ports'], [
            {'name': 'postgres', 'port': 5432, 'targetPort': 'postgres'},
        ])
        postgres, = database['spec']['template']['spec']['containers']
        self.assertIn({'name': 'postgres', 'containerPort': 5432}, postgres['ports'])

        clients = []
        for name, filename in (('zabbix-server', 'server.yaml'), ('zabbix-frontend', 'frontend.yaml')):
            deployment, = [doc for doc in self._documents(zabbix / filename) if doc['kind'] == 'Deployment']
            template = deployment['spec']['template']
            self.assertEqual(template['metadata']['labels']['app'], name)
            self.assertFalse(template['spec'].get('hostNetwork', False))
            self.assertTrue(any(
                env.get('value') == service['metadata']['name']
                for container in template['spec']['containers']
                for env in container.get('env', [])
                if env['name'] == 'DB_SERVER_HOST'
            ))
            clients.append({'podSelector': {'matchLabels': {'app': name}}})

        policy, = self._documents(zabbix / 'policies/networkpolicies.yaml')
        self.assertEqual(policy['metadata']['namespace'], 'zabbix')
        self.assertEqual(policy['spec'], {
            'podSelector': {'matchLabels': selector},
            'policyTypes': ['Ingress'],
            'ingress': [{'from': clients, 'ports': [{'protocol': 'TCP', 'port': 5432}]}],
        })

if __name__=='__main__':unittest.main()
