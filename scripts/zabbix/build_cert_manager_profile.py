#!/usr/bin/env python3
"""Build native Zabbix templates for cert-manager and the MCP Certificates."""
import argparse
from pathlib import Path

from build_infrastructure_profile import uid
from build_kubernetes_profile import serialize

CONTROLLER = 'Homelab cert-manager controller by HTTP'
STAGING = 'Homelab cert-manager staging certificate by HTTP'
PRODUCTION = 'Homelab cert-manager production certificate by HTTP'
GROUP = 'Templates/Homelab'
WORKLOAD = 'certmanager.workload.metrics'
DEPLOYMENTS = ('cert-manager', 'cert-manager-cainjector', 'cert-manager-webhook')
KSM_URL = 'https://zabbix-kube-state-metrics.zabbix.svc:8080/metrics'
CERT_MANAGER_URL = 'http://cert-manager-metrics.cert-manager.svc.cluster.local:9402/metrics'


def master(key, url, tls=False):
    item = {'uuid': uid(key), 'name': key, 'key': key, 'type': 'HTTP_AGENT',
            'value_type': 'TEXT', 'delay': '1m', 'history': '0', 'trends': '0',
            'url': url, 'status_codes': '200', 'follow_redirects': 'NO', 'timeout': '10s'}
    if tls:
        item.update(verify_peer='YES', verify_host='YES')
    return item


def gauge(key, source, pattern, minimum=0, units=None):
    item = {'uuid': uid(key), 'name': key, 'key': key, 'type': 'DEPENDENT',
            'value_type': 'UNSIGNED', 'history': '7d', 'trends': '90d',
            'master_item': {'key': source}, 'preprocessing': [
                {'type': 'PROMETHEUS_PATTERN', 'parameters': [pattern, 'value', '']},
                {'type': 'JAVASCRIPT', 'parameters': [
                    'var n = Number(value); '
                    f'if (!isFinite(n) || n < {minimum} || Math.floor(n) !== n) '
                    'throw "Invalid cert-manager telemetry"; return n;']},
            ]}
    if units:
        item['units'] = units
    return item


def trigger(name, expression, priority, recovery=None):
    result = {'uuid': uid(name), 'name': name, 'expression': expression, 'priority': priority,
              'tags': [{'tag': 'component', 'value': 'cert-manager'}]}
    if recovery:
        result.update(recovery_mode='RECOVERY_EXPRESSION', recovery_expression=recovery)
    return result


def absent(paths):
    return ' or '.join(f'nodata({path},5m)=1' for path in paths)


def fresh(paths):
    return ' and '.join(f'nodata({path},90s)=0' for path in paths)


def controller_profile():
    items = [master(WORKLOAD, KSM_URL, tls=True)]
    triggers = []
    for name in DEPLOYMENTS:
        labels = f'{{namespace="cert-manager", deployment="{name}"}}'
        fields = {'desired': 'spec_replicas', 'available': 'status_replicas_available',
                  'generation': 'metadata_generation', 'observed': 'status_observed_generation'}
        keys = {field: f'certmanager.workload.{field}[{name}]' for field in fields}
        paths = {field: f'/{CONTROLLER}/{key}' for field, key in keys.items()}
        items.extend(gauge(keys[field], WORKLOAD, f'kube_deployment_{suffix}{labels}')
                     for field, suffix in fields.items())
        triggers.append(trigger(f'{name}: workload telemetry missing', absent(paths.values()), 'WARNING'))
        desired, available = paths['desired'], paths['available']
        webhook = name == 'cert-manager-webhook'
        window = '3m' if webhook else '5m'
        samples = 3 if webhook else 5
        availability = f'max({available},{window})<min({desired},{window})'
        recovery = f'min({available},3m)>=max({desired},3m)'
        if webhook:
            availability = f'max({available},{window})=0'
            recovery = f'min({available},3m)>0'
        triggers.append(trigger(f'{name}: availability deficit',
                                f'{fresh((desired, available))} and count({available},{window})>={samples}'
                                f' and count({desired},{window})>={samples} and {availability}',
                                'HIGH' if webhook else 'AVERAGE',
                                f'{fresh((desired, available))} and count({available},3m)>=2 and {recovery}'))
        generation, observed = paths['generation'], paths['observed']
        triggers.append(trigger(f'{name}: rollout generation not observed',
                                f'{fresh((generation, observed))} and count({observed},5m)>=5'
                                f' and count({generation},5m)>=5 and max({observed},5m)<min({generation},5m)',
                                'WARNING', f'{fresh((generation, observed))} and last({observed})>=last({generation})'))
    return items, triggers


def certificate_profile(template, environment, certificate):
    prefix = f'certmanager.{environment}'
    master_key = f'{prefix}.metrics'
    title = f'{environment.capitalize()} certificate'
    items = [master(master_key, CERT_MANAGER_URL)]
    labels = (f'namespace="diagnostics-pilot", name="{certificate}", '
              f'issuer_name="letsencrypt-{environment}", issuer_kind="Issuer", issuer_group="cert-manager.io"')
    ready, expiry, renewal = (f'/{template}/{prefix}.{field}'
                              for field in ('ready', 'expiry', 'renewal'))
    fields = {
        'ready': ('ready_status', labels + ', condition="True"', 0, None),
        'expiry': ('expiration_timestamp_seconds', labels, 1, 'unixtime'),
        'renewal': ('renewal_timestamp_seconds', labels, 1, 'unixtime'),
    }
    items.extend(gauge(f'{prefix}.{field}', master_key,
                       f'certmanager_certificate_{metric}{{{selectors}}}', minimum, units)
                 for field, (metric, selectors, minimum, units) in fields.items())
    triggers = [
        trigger(f'{title}: telemetry missing', absent((ready, expiry, renewal)), 'WARNING'),
        trigger(f'{title}: not Ready',
                f'{fresh((ready,))} and count({ready},3m)>=3 and max({ready},3m)=0', 'AVERAGE',
                f'{fresh((ready,))} and last({ready})=1'),
        trigger(f'{title}: renewal overdue',
                f'{fresh((renewal,))} and now()-last({renewal})>3600', 'WARNING', fresh((renewal,))),
        trigger(f'{title}: expires within 30 days',
                f'{fresh((expiry,))} and last({expiry})-now()<2592000 and last({expiry})-now()>=604800',
                'WARNING', fresh((expiry,))),
        trigger(f'{title}: expires within 7 days',
                f'{fresh((expiry,))} and last({expiry})-now()<604800', 'HIGH', fresh((expiry,))),
    ]
    return items, triggers


def build(production_only=False):
    profiles = []
    if not production_only:
        profiles.extend([
            (CONTROLLER, controller_profile()),
            (STAGING, certificate_profile(STAGING, 'staging', 'kubernetes-mcp-pilot-tls-staging')),
        ])
    profiles.append((PRODUCTION, certificate_profile(PRODUCTION, 'production', 'kubernetes-mcp-pilot-tls')))
    templates = []
    triggers = []
    for name, (items, profile_triggers) in profiles:
        templates.append({'uuid': uid(name), 'template': name, 'name': name,
                          'groups': [{'name': GROUP}], 'items': items})
        triggers.extend(profile_triggers)
    return {'zabbix_export': {'version': '8.0', 'template_groups': [{'uuid': uid('group'), 'name': GROUP}],
                              'templates': templates, 'triggers': triggers}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--production-only', action='store_true', help='Export only the additive production template')
    args = parser.parse_args()
    args.output.write_text(serialize(build(production_only=args.production_only)))


if __name__ == '__main__':
    main()
