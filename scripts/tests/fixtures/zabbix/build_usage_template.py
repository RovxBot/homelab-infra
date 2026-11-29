#!/usr/bin/env python3
"""Generate a DISPOSABLE native Zabbix 8.0 Metrics API experiment.

Not a production integration: Metrics Server's maintainers exclude accurate
monitoring from its supported use cases. This fixture measures native behavior
and costs only. It must not be imported into production for capacity approval.
"""
import argparse
from pathlib import Path
import sys
import uuid

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT / 'scripts/zabbix'))
from build_kubernetes_profile import serialize

NAME = 'Disposable Kubernetes Metrics API experiment'


def uid(identity):
    return uuid.UUID(bytes=uuid.uuid5(uuid.NAMESPACE_URL, 'homelab-usage-2343:' + identity).bytes, version=4).hex


def extract(path):
    return [{'type': 'JSONPATH', 'parameters': [path], 'error_handler': 'DISCARD_VALUE'}]


def dependent(key, label, path, *, history='14d', trends='90d', units='', floating=False):
    return {'uuid': uid(key), 'name': label, 'type': 'DEPENDENT', 'key': key,
            'value_type': 'FLOAT' if floating else 'UNSIGNED', 'units': units,
            'history': history, 'trends': trends, 'master_item': {'key': 'kube.metrics.snapshot'},
            'preprocessing': extract(path), 'tags': [{'tag': 'component', 'value': 'actual-usage'}]}


def trigger(key, name, expression):
    return {'uuid': uid('trigger:' + key), 'name': name, 'expression': expression,
            'priority': 'WARNING', 'tags': [{'tag': 'scope', 'value': 'availability'}]}


def build():
    master = {'uuid': uid('kube.metrics.snapshot'), 'name': 'Kubernetes usage: validated snapshot',
              'type': 'EXTERNAL', 'key': 'kube.metrics.snapshot', 'delay': '1m', 'timeout': '25s',
              'history': '0', 'value_type': 'TEXT',
              'preprocessing': [{'type': 'JAVASCRIPT', 'parameters': [
                  (Path(__file__).with_name('normalise_usage.js')).read_text()]}],
              'description': 'Six fixed API LIST requests; projected credential, strict API TLS. '
                  'Raw Pod objects and normalised JSON are not stored. Reject partial/paginated lists.'}
    items = [master]
    for field in ('observed', 'missing_nodes', 'missing_containers', 'unresolved', 'nodes'):
        item = dependent('kube.usage.' + field, 'Kubernetes usage: ' + field.replace('_', ' '),
                         '$.' + field, history='30d', trends='0')
        if field == 'observed':
            item['units'] = 'unixtime'
            path = '/' + NAME + '/' + item['key']
            item['triggers'] = [trigger(field, 'Kubernetes usage: collection unavailable or stale',
                                      f'nodata({path},5m)=1')]
            item['triggers'][0].update(recovery_mode='RECOVERY_EXPRESSION',
                recovery_expression=f'count({path},3m)>=3 and nodata({path},90s)=0')
        elif field in ('missing_nodes', 'missing_containers', 'unresolved'):
            item['triggers'] = [trigger(field, 'Kubernetes usage: ' + field.replace('_', ' '),
                'last(/' + NAME + '/' + item['key'] + ')>0')]
        elif field == 'nodes':
            item['triggers'] = [trigger(field, 'Kubernetes usage: expected eight nodes',
                'last(/' + NAME + '/' + item['key'] + ')<>8')]
        items.append(item)
    rules = []
    for scope in ('node', 'namespace', 'workload', 'pod', 'container', 'cluster'):
        ephemeral = scope in ('pod', 'container')
        history, trends = ('2d', '0') if ephemeral else ('14d', '90d')
        if scope in ('node', 'namespace', 'cluster'):
            history, trends = '30d', '365d'
        rule = {'uuid': uid('lld:' + scope), 'name': 'Actual usage: ' + scope + ' discovery',
                'type': 'DEPENDENT', 'key': 'kube.usage.discovery[' + scope + ']',
                'master_item': {'key': master['key']},
                'lifetime_type': 'DELETE_AFTER', 'lifetime': '3d' if ephemeral else '400d' if scope in ('node', 'namespace', 'cluster') else '100d',
                'enabled_lifetime_type': 'DISABLE_IMMEDIATELY',
                'preprocessing': [{'type': 'JSONPATH', 'parameters': ['$.' + scope]}],
                'lld_macro_paths': [{'lld_macro': '{#ID}', 'path': '$.id'},
                                    {'lld_macro': '{#NAME}', 'path': '$.name'},
                                    {'lld_macro': '{#NAMESPACE}', 'path': '$.namespace'}],
                'item_prototypes': []}
        fields = [('cpu', 'CPU actual', '', True), ('memory', 'Memory working set', 'B', True),
                  ('complete', 'Coverage complete', '', False), ('expected', 'Expected samples', '', False),
                  ('available', 'Available samples', '', False)]
        if scope in ('node', 'pod', 'container'):
            fields += [('sample', 'Source timestamp', 'unixtime', False), ('window', 'CPU averaging window', 's', True)]
        if scope == 'node':
            fields += [(f, label, units, True) for f, label, units in (
                ('capacity_cpu', 'CPU capacity', ''), ('allocatable_cpu', 'CPU allocatable', ''),
                ('capacity_memory', 'Memory capacity', 'B'), ('allocatable_memory', 'Memory allocatable', 'B'),
                ('cpu_percent', 'CPU actual / capacity', '%'), ('memory_percent', 'Working set / capacity', '%'))]
        for field, label, units, floating in fields:
            key = f'kube.usage.{scope}.{field}["{{#ID}}"]'
            item = dependent(key, f'{scope}: {{#NAME}}: {label}',
                             f'$.{scope}[?(@.id == "{{#ID}}")].{field}.first()',
                             history=history, trends=trends, units=units, floating=floating)
            item['tags'] += [{'tag': 'namespace', 'value': '{#NAMESPACE}'}, {'tag': 'usage-scope', 'value': scope}]
            item['description'] = ('Actual CPU is cores averaged over the source window, not a counter/rate. '
                'Memory is working set, not RSS. Missing/stale/incomplete usage is discarded, never zero-filled. '
                'Coverage is recorded every poll. Requests and limits remain separate inventory metrics.')
            rule['item_prototypes'].append(item)
        rules.append(rule)
    pages = []
    for scope in ('cluster', 'node', 'namespace', 'workload'):
        widgets = []
        for i, label in enumerate(('CPU actual', 'Memory working set', 'Coverage complete')):
            widgets.append({'type': 'svggraph', 'name': scope + ': ' + label,
                'x': str(i * 24), 'width': '24', 'height': '7', 'fields': [
                    {'type': 'STRING', 'name': 'ds.0.items.0', 'value': scope + ': *: ' + label},
                    {'type': 'STRING', 'name': 'ds.0.color', 'value': '1976D2'},
                    {'type': 'INTEGER', 'name': 'ds.0.missingdatafunc', 'value': '0'},
                    {'type': 'INTEGER', 'name': 'ds.0.approximation', 'value': '4'}]})
        pages.append({'name': scope.capitalize() + ' actual usage', 'widgets': widgets})
    template = {'uuid': uid(NAME), 'template': NAME, 'name': NAME,
        'description': 'DISPOSABLE EXPERIMENT ONLY. Metrics Server is not an accurate monitoring source '
            'per its maintainers. No production deployment or capacity approval. '
            'Node and container totals are separate; they are not interchangeable.',
        'groups': [{'name': 'Templates/Applications'}], 'items': items, 'discovery_rules': rules,
        'dashboards': [{'uuid': uid('dashboard'), 'name': 'Actual resource utilisation', 'pages': pages}]}
    return {'zabbix_export': {'version': '8.0', 'template_groups': [
        {'uuid': 'a571c0d144b14fd4a87a9d9b2aa9fcd6', 'name': 'Templates/Applications'}], 'templates': [template]}}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    args.output.write_text(serialize(build()))
    print('DISPOSABLE experiment template written; not for production import')
