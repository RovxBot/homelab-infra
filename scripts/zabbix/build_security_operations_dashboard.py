#!/usr/bin/env python3
"""Resolve existing Zabbix 8.0 items and preview or install the native dashboard."""

import argparse
from getpass import getpass
import json
from pathlib import Path
import re
import sys
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from build_kyverno_assurance_profile import HOST as ASSURANCE_HOST, KEY as ASSURANCE
from build_kyverno_profile import COVERAGE as KYVERNO_COVERAGE
from stackrox_security import SEVERITIES, SOURCES, key

NAME = 'Homelab Security Operations'
CLUSTER_HOST = 'cooked-k8s'
CLUSTER_HOST_ID = '10821'
INT, STRING, HOST, ITEM = 0, 1, 3, 4
CRITICAL, HIGH, MEDIUM, LOW = 'BA2442', 'C46116', '8462AA', '4278B8'
UNKNOWN, WARNING, FAILED, HEALTHY = 'E6EAF0', 'F9E2AC', 'F4C6CB', 'CDEADD'
AGGREGATE_LAST = 7
VULNERABILITY_AGE = SOURCES['vulnerability'][2]
VIOLATION_AGE = SOURCES['violation'][2]
SENSOR_AGE = SOURCES['sensor'][2]

CENTRAL_PING = 'stackrox.ping.available'
CENTRAL_DATABASE = 'stackrox.database.status'
SCANNER_ASSESSMENT = 'stackrox.scanner.assessment'
SCANNER_DEFINITIONS = 'stackrox.definitions.timestamp'
KUBE = (
    ('Collector ready', 'kube.stackrox.collector.ready'),
    ('Collector desired', 'kube.stackrox.collector.desired'),
    ('Sensor available', 'kube.stackrox.sensor.available'),
    ('Admission available', 'kube.stackrox.admission.available'),
)
ASSURANCE_ITEMS = (
    ('Exceptions due', ASSURANCE + 'counts.exceptionDue'),
    ('Expired exceptions', ASSURANCE + 'counts.exceptionExpired'),
    ('Assurance observed at', ASSURANCE + 'observedAt'),
)


def field(kind, name, value):
    return {'type': kind, 'name': name, 'value': str(value)}


def widget(kind, name, x, y, width, height, fields):
    return {'type': kind, 'name': name, 'x': x, 'y': y, 'width': width,
            'height': height, 'fields': fields}


def recent_period(seconds):
    return [field(STRING, 'time_period.from', f'now-{seconds}s'),
            field(STRING, 'time_period.to', 'now')]


def dashboard(items, hosts, visible_cluster):
    def card(title, item_key, x, y, width, *, age, thresholds=(), host=CLUSTER_HOST, timestamp=False):
        fields = [
            field(ITEM, 'itemid.0', items[host, item_key]),
            field(INT, 'show.0', 2), field(INT, 'show.1', 3),
            field(INT, 'decimal_places', 0), field(INT, 'units_show', int(timestamp)),
            field(INT, 'value_size', 21 if timestamp else 24),
            field(INT, 'time_size', 18), field(INT, 'time_v_pos', 2),
            field(INT, 'history', 1), field(INT, 'aggregate_function', AGGREGATE_LAST),
            field(STRING, 'bg_color', UNKNOWN),
            *recent_period(age),
        ]
        for i, (limit, color) in enumerate(thresholds):
            fields.extend([field(STRING, f'thresholds.{i}.threshold', limit),
                           field(STRING, f'thresholds.{i}.color', color)])
        return widget('item', title, x, y, width, 2, fields)

    def latest(title, columns, x, y, width, age):
        # The dependents of a single master share a sample clock. Item History
        # leaves discarded fields blank on the failed poll's row.
        fields = [
            field(INT, 'layout', 1), field(INT, 'show_lines', 1),
            field(INT, 'show_timestamp', 1), field(INT, 'show_column_header', 1),
            *recent_period(age),
        ]
        for i, (label, item_key) in enumerate(columns):
            fields.extend([field(STRING, f'columns.{i}.name', label),
                           field(ITEM, f'columns.{i}.itemid', items[CLUSTER_HOST, item_key]),
                           field(INT, f'columns.{i}.history', 1)])
        return widget('itemhistory', title, x, y, width, 2, fields)

    def item_dataset(series):
        fields = [field(INT, 'ds.0.dataset_type', 0)]
        for i, (item_key, color) in enumerate(series):
            fields.extend([field(ITEM, f'ds.0.itemids.{i}', items[CLUSTER_HOST, item_key]),
                           field(STRING, f'ds.0.color.{i}', color)])
        return fields

    def graph(title, dataset, x, y, width, legend_rows):
        return widget('svggraph', title, x, y, width, 6, [
            field(INT, 'source', 1), field(STRING, 'lefty_min', '0'),
            field(INT, 'lefty_unsigned', 1),
            field(INT, 'legend', 1), field(INT, 'legend_lines', legend_rows),
            field(INT, 'legend_columns', 1),
            field(INT, 'ds.0.type', 2), field(INT, 'ds.0.width', 2),
            field(INT, 'ds.0.fill', 0), field(INT, 'ds.0.transparency', 0),
            field(INT, 'ds.0.missingdatafunc', 0), field(INT, 'ds.0.approximation', 4),
            *dataset,
        ])

    def problems(title, y, height, tags, text=''):
        fields = [field(INT, 'show', 3), field(INT, 'evaltype', 2),
                  field(INT, 'show_suppressed', 1), field(INT, 'sort_triggers', 1),
                  field(INT, 'show_timeline', 0)]
        fields.extend(field(HOST, f'hostids.{i}', hosts[name])
                      for i, name in enumerate((CLUSTER_HOST, ASSURANCE_HOST)))
        for i, (tag, value) in enumerate(tags):
            fields.extend([field(STRING, f'tags.{i}.tag', tag),
                           field(INT, f'tags.{i}.operator', 1),
                           field(STRING, f'tags.{i}.value', value)])
        if text:
            fields.append(field(STRING, 'problem', text))
        return widget('problems', title, 0, y, 72, height, fields)

    vuln_response = ('Response', key('vulnerability', 'ok'))
    violation_response = ('Response', key('violation', 'ok'))
    coverage = widget('piechart', 'Image scan coverage · last validated sample', 40, 4, 32, 4, [
        field(INT, 'source', 1), field(INT, 'draw_type', 1),
        field(INT, 'total_show', 1), field(INT, 'decimal_places', 0),
        field(INT, 'legend', 1), field(INT, 'legend_value', 1),
        field(INT, 'legend_lines', 2), field(INT, 'ds.0.aggregate_function', AGGREGATE_LAST),
        *recent_period(VULNERABILITY_AGE),
        *item_dataset([(key('vulnerability', 'scanned'), '398C80'),
                       (key('vulnerability', 'unscanned'), HIGH)]),
    ])
    overview = [
        problems('Active security and evidence problems', 0, 4,
                 (('scope', 'security-operations'), ('component', 'stackrox'),
                  ('component', 'kyverno-security'))),
        latest('Latest vulnerability poll', (vuln_response,
               ('Images in scope', key('vulnerability', 'images')),
               ('Fixable critical CVEs', key('vulnerability', 'criticalFixable'))),
               0, 4, 40, VULNERABILITY_AGE),
        latest('Latest violation poll', (violation_response,
               ('High / critical runtime · 24h', key('violation', 'runtimeHighRecent'))),
               0, 6, 40, VIOLATION_AGE),
        coverage,
        card('Central ping', CENTRAL_PING, 0, 8, 14, age=150,
             thresholds=((0, FAILED), (1, HEALTHY))),
        card('Central database', CENTRAL_DATABASE, 14, 8, 18, age=150,
             thresholds=((1, HEALTHY), (2, FAILED))),
        card('Scanner V4 assessment', SCANNER_ASSESSMENT, 32, 8, 18, age=150,
             thresholds=((1, WARNING), (2, FAILED), (3, HEALTHY))),
        card('Definitions · epoch = unknown', SCANNER_DEFINITIONS, 50, 8, 22, age=150,
             thresholds=((0, WARNING), (1, UNKNOWN)), timestamp=True),
        latest('StackRox Sensor', (
            ('Response', key('sensor', 'ok')),
            ('Central health', key('sensor', 'state')),
            ('Last contact (epoch = unknown)', key('sensor', 'contact')),
        ), 0, 10, 72, SENSOR_AGE),
        latest('StackRox workload availability', KUBE, 0, 12, 72, 300),
        problems('Active StackRox workload availability problems', 14, 3,
                 (('scope', 'availability'),), 'StackRox'),
    ]

    vuln_counts = (
        ('Critical', 'critical'), ('Important', 'important'),
        ('Fixable critical', 'criticalFixable'), ('Fixable important', 'importantFixable'),
    )
    vulns = [
        latest('Observed workload CVEs · latest poll', (vuln_response, *(
            (title, key('vulnerability', metric)) for title, metric in vuln_counts
        )), 0, 0, 72, VULNERABILITY_AGE),
        latest('Workloads with critical or important CVEs · latest poll', (
            vuln_response, ('Affected images', key('vulnerability', 'affectedImages')),
            ('Affected deployments', key('vulnerability', 'affectedDeployments')),
        ), 0, 2, 72, VULNERABILITY_AGE),
        latest('Image scan inventory · latest poll', (
            vuln_response, ('In scope', key('vulnerability', 'images')),
            ('With scan', key('vulnerability', 'scanned')),
            ('Without scan', key('vulnerability', 'unscanned')),
            ('Scan age ≥7 days', key('vulnerability', 'stale')),
            ('Oldest scan', key('vulnerability', 'oldest')),
        ), 0, 4, 72, VULNERABILITY_AGE),
        graph('Observed CVEs by severity', item_dataset([
            (key('vulnerability', 'important'), HIGH), (key('vulnerability', 'critical'), CRITICAL),
        ]), 0, 6, 36, 2),
        graph('Fixable observed CVEs by severity', item_dataset([
            (key('vulnerability', 'importantFixable'), HIGH),
            (key('vulnerability', 'criticalFixable'), CRITICAL),
        ]), 36, 6, 36, 2),
    ]

    violations = [latest('Active violations with activity in 24h · latest poll', (
        violation_response, ('Critical deploy', key('violation', 'deployCriticalRecent')),
        ('High / critical runtime', key('violation', 'runtimeHighRecent')),
    ), 0, 0, 72, VIOLATION_AGE)]
    severity_colors = {'low': LOW, 'medium': MEDIUM, 'high': HIGH, 'critical': CRITICAL}
    for x, stage in ((0, 'deploy'), (36, 'runtime')):
        levels = [(level, key('violation', stage + level.title())) for level in SEVERITIES]
        violations.extend([
            latest(f'Active {stage} · latest poll',
                   [(level.title(), item_key) for level, item_key in reversed(levels)],
                   x, 2, 36, VIOLATION_AGE),
            graph(f'Active {stage} violations by severity', item_dataset([
                (item_key, severity_colors[level]) for level, item_key in levels
            ]), x, 4, 36, len(levels)),
        ])

    kyverno = [
        card('Exceptions due', ASSURANCE_ITEMS[0][1], 0, 0, 16, age=4500,
             thresholds=((1, WARNING),), host=ASSURANCE_HOST),
        card('Expired exceptions', ASSURANCE_ITEMS[1][1], 16, 0, 16, age=4500,
             thresholds=((1, FAILED),), host=ASSURANCE_HOST),
        card('Assurance observed at', ASSURANCE_ITEMS[2][1], 32, 0, 20, age=4500,
             host=ASSURANCE_HOST, timestamp=True),
        card('Admission coverage · 1 = complete', KYVERNO_COVERAGE, 52, 0, 20, age=95,
             thresholds=((0, WARNING), (1, HEALTHY))),
        graph('Observed admission denials per Pod (cumulative)', [
            field(STRING, 'ds.0.hosts.0', visible_cluster),
            field(STRING, 'ds.0.items.0', 'Kyverno *: Observed admission denials, cumulative'),
            field(STRING, 'ds.0.color', CRITICAL),
        ], 0, 2, 72, 3),
    ]
    pages = [
        {'name': title, 'widgets': widgets}
        for title, widgets in (('Overview', overview), ('Workload CVEs and scans', vulns),
                               ('Deploy and runtime violations', violations), ('Kyverno', kyverno))
    ]
    for page_index, page in enumerate(pages):
        for widget_index, panel in enumerate(page['widgets']):
            if panel['type'] in ('itemhistory', 'problems', 'svggraph'):
                # The native forms use unique five-character references for widget outputs.
                panel['fields'].append(field(STRING, 'reference', f'S{page_index:02d}{widget_index:02d}'))
    return {'name': NAME, 'private': 1, 'auto_start': 0, 'pages': pages}


def resolve(api):
    hosts = {}
    inventory = api('host.get', {'output': ['hostid', 'host', 'name'],
                                 'filter': {'host': [CLUSTER_HOST, ASSURANCE_HOST]}})
    for row in inventory:
        hosts[row['host']] = row
    if set(hosts) != {CLUSTER_HOST, ASSURANCE_HOST} or hosts[CLUSTER_HOST]['hostid'] != CLUSTER_HOST_ID:
        raise ValueError('Required Zabbix hosts are missing or cooked-k8s does not match host 10821')
    cluster_keys = [
        CENTRAL_PING, CENTRAL_DATABASE, SCANNER_ASSESSMENT, SCANNER_DEFINITIONS,
        key('sensor', 'state'), key('sensor', 'contact'), key('sensor', 'ok'), KYVERNO_COVERAGE,
        *(k for _, k in KUBE),
    ] + [
        key(source, metric) for source, metrics in {
            'vulnerability': ('ok', 'affectedImages', 'affectedDeployments', 'oldest', 'images',
                              'scanned', 'unscanned', 'stale', 'critical', 'important',
                              'criticalFixable', 'importantFixable'),
            'violation': ('ok', 'deployCriticalRecent', 'runtimeHighRecent',
                          *(stage + level.title() for stage in ('deploy', 'runtime') for level in SEVERITIES)),
        }.items() for metric in metrics]
    ids = {}
    for host, keys in ((CLUSTER_HOST, cluster_keys), (ASSURANCE_HOST, [k for _, k in ASSURANCE_ITEMS])):
        rows = api('item.get', {'hostids': [hosts[host]['hostid']],
                                'output': ['itemid', 'key_'], 'filter': {'key_': keys, 'status': 0}})
        found = {row['key_']: row['itemid'] for row in rows}
        missing = set(keys) - found.keys()
        if missing:
            raise ValueError(f'{host} has missing or disabled items: {", ".join(sorted(missing))}')
        ids.update({(host, k): found[k] for k in keys})
    return dashboard(ids, {host: row['hostid'] for host, row in hosts.items()}, hosts[CLUSTER_HOST]['name'])


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        return None


def api_client(url, token, *, allow_loopback_http=False):
    parsed = urlsplit(url)
    loopback_http = (allow_loopback_http and parsed.scheme == 'http'
                     and parsed.hostname == '127.0.0.1')
    if ((parsed.scheme != 'https' and not loopback_http)
            or not parsed.hostname or parsed.username is not None
            or parsed.query or parsed.fragment or not parsed.path.endswith('/api_jsonrpc.php')):
        raise ValueError('Use a trusted HTTPS Zabbix API URL ending in /api_jsonrpc.php '
                         'or use HTTP with 127.0.0.1 and --allow-loopback-http')
    handlers = [NoRedirect()]
    if loopback_http:
        handlers.append(ProxyHandler({}))
    opener = build_opener(*handlers)

    def call(method, params):
        body = json.dumps({'jsonrpc': '2.0', 'method': method, 'params': params, 'id': 1}).encode()
        headers = {'Content-Type': 'application/json-rpc'}
        if method != 'apiinfo.version':
            headers['Authorization'] = 'Bearer ' + token
        try:
            with opener.open(Request(url, data=body, headers=headers), timeout=15) as response:
                result = json.load(response)
        except (URLError, TimeoutError, ValueError) as error:
            if isinstance(error, HTTPError):
                error.close()
            raise ValueError(f'{method} transport or response failed') from None
        if 'result' not in result or result.get('id') != 1:
            raise ValueError(f'{method} rejected by Zabbix')
        return result['result']

    return call


def install(api, definition, dashboard_id):
    existing = api('dashboard.get', {'output': ['dashboardid', 'private'], 'filter': {'name': [NAME]}})
    if existing:
        if (len(existing) != 1 or existing[0]['dashboardid'] != dashboard_id
                or str(existing[0]['private']) != '1'):
            raise ValueError('Existing dashboard must be private and explicitly matched with --dashboard-id')
        return api('dashboard.update', {'dashboardid': dashboard_id, 'pages': definition['pages']})
    if dashboard_id:
        raise ValueError('Specified dashboard is missing or has a different name')
    return api('dashboard.create', definition)


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--api-url', required=True)
    parser.add_argument('--allow-loopback-http', action='store_true',
                        help='Allow direct HTTP to 127.0.0.1 for a local port-forward')
    parser.add_argument('--output', type=Path, required=True, help='Resolved, credential-free dashboard JSON')
    parser.add_argument('--apply', action='store_true', help='Create or update the private dashboard')
    parser.add_argument('--dashboard-id', help='ID of the existing private dashboard to update')
    args = parser.parse_args()
    if not sys.stdin.isatty():
        parser.error('Run from a terminal for the hidden token prompt')
    try:
        api = api_client(args.api_url, getpass('Zabbix API token: '),
                         allow_loopback_http=args.allow_loopback_http)
        if not re.fullmatch(r'8\.0\.\d+', api('apiinfo.version', {})):
            raise ValueError('Expected Zabbix 8.0')
        definition = resolve(api)
        args.output.write_text(json.dumps(definition, indent=2) + '\n', encoding='utf-8')
        if args.apply:
            print('Dashboard ID ' + install(api, definition, args.dashboard_id)['dashboardids'][0])
    except (OSError, ValueError) as error:
        parser.exit(1, str(error) + '\n')


if __name__ == '__main__':
    main()
