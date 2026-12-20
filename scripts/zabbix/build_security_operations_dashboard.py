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
from stackrox_security import SEVERITIES, key

NAME = 'Homelab Security Operations'
CLUSTER_HOST = 'cooked-k8s'
CLUSTER_HOST_ID = '10821'
INT, STRING, HOST, ITEM = 0, 1, 3, 4
COLORS = ('CE312B', 'F18B17', '4578BD', '29A78D', '835EB2', '7C8B98')

HEALTH = (
    ('Central ping', 'stackrox.ping.available'),
    ('Central database', 'stackrox.database.status'),
    ('Scanner V4 assessment', 'stackrox.scanner.assessment'),
    ('Scanner V4 definitions timestamp', 'stackrox.definitions.timestamp'),
    ('Central Sensor health', key('sensor', 'state')),
    ('Last Sensor contact', key('sensor', 'contact')),
    ('Sensor API response', key('sensor', 'ok')),
    ('Kyverno admission scrape coverage', KYVERNO_COVERAGE),
)
KUBE = (
    ('Collector Ready', 'kube.stackrox.collector.ready'),
    ('Collector desired', 'kube.stackrox.collector.desired'),
    ('Sensor available replicas', 'kube.stackrox.sensor.available'),
    ('Admission-control replicas', 'kube.stackrox.admission.available'),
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


def dashboard(items, hosts, visible_cluster):
    def card(title, item_key, x, y, host=CLUSTER_HOST, width=18):
        return widget('item', title, x, y, width, 4, [
            field(ITEM, 'itemid.0', items[host, item_key]),
            field(INT, 'show.0', 2), field(INT, 'show.1', 3),
        ])

    def cards(fields, y, host=CLUSTER_HOST):
        return [card(title, k, x % 4 * 18, y + x // 4 * 4, host)
                for x, (title, k) in enumerate(fields)]

    def graph(title, series, x, y, width):
        fields = [field(INT, 'ds.0.dataset_type', 0), field(INT, 'source', 1)]
        for i, item_key in enumerate(series):
            fields.extend([
                field(ITEM, f'ds.0.itemids.{i}', items[CLUSTER_HOST, item_key]),
                field(STRING, f'ds.0.color.{i}', COLORS[i]),
            ])
        return widget('svggraph', title, x, y, width, 8, fields)

    def problems(title, y, tags, text=''):
        fields = [field(INT, 'show', 3), field(INT, 'evaltype', 2),
                  field(INT, 'show_suppressed', 1)]
        fields.extend(field(HOST, f'hostids.{i}', hosts[name])
                      for i, name in enumerate((CLUSTER_HOST, ASSURANCE_HOST)))
        for i, (tag, value) in enumerate(tags):
            fields.extend([field(STRING, f'tags.{i}.tag', tag),
                           field(INT, f'tags.{i}.operator', 1),
                           field(STRING, f'tags.{i}.value', value)])
        if text:
            fields.append(field(STRING, 'problem', text))
        return widget('problems', title, 0, y, 72, 8, fields)

    health = cards(HEALTH, 0) + cards(KUBE, 8) + [
        problems('Open security and evidence problems', 12,
                 (('scope', 'security-operations'), ('component', 'stackrox'))),
        problems('Open StackRox Kubernetes coverage problems', 20,
                 (('scope', 'availability'),), 'StackRox'),
    ]
    vulns = cards((
        ('Vulnerability and scan API response', key('vulnerability', 'ok')),
        ('Images with critical or important CVEs', key('vulnerability', 'affectedImages')),
        ('Deployments with critical or important CVEs', key('vulnerability', 'affectedDeployments')),
        ('Oldest reported image scan', key('vulnerability', 'oldest')),
        ('Images in scope', key('vulnerability', 'images')),
        ('Images with a scan timestamp', key('vulnerability', 'scanned')),
        ('Images without a scan timestamp', key('vulnerability', 'unscanned')),
        ('Images with scans at least 7 days old', key('vulnerability', 'stale')),
    ), 0)
    vuln_counts = tuple((title, key('vulnerability', metric)) for title, metric in (
        ('Critical CVEs', 'critical'), ('Important CVEs', 'important'),
        ('Fixable critical CVEs', 'criticalFixable'), ('Fixable important CVEs', 'importantFixable'),
    ))
    vulns += cards(vuln_counts, 8)
    vulns += [graph('Observed workload CVEs by severity and fixability',
                    [item_key for _, item_key in vuln_counts], 0, 12, 72)]
    violations = cards((
        ('Violation API response', key('violation', 'ok')),
        ('Critical deploy violations with activity in 24h', key('violation', 'deployCriticalRecent')),
        ('High or critical runtime violations with activity in 24h', key('violation', 'runtimeHighRecent')),
    ), 0)
    for i, stage in enumerate(('deploy', 'runtime')):
        violations.append(graph(f'Active {stage} policy violations',
                                [key('violation', stage + level.title()) for level in SEVERITIES],
                                36 * i, 4, 36))
    kyverno = cards(ASSURANCE_ITEMS, 0, ASSURANCE_HOST)
    kyverno.append(widget('svggraph', 'Observed admission denials per Pod (cumulative)', 0, 4, 72, 8, [
        field(INT, 'source', 1), field(STRING, 'ds.0.hosts.0', visible_cluster),
        field(STRING, 'ds.0.items.0', 'Kyverno *: Observed admission denials, cumulative'),
        field(STRING, 'ds.0.color', COLORS[0]),
    ]))
    return {'name': NAME, 'private': 1, 'auto_start': 0, 'pages': [
        {'name': title, 'widgets': widgets}
        for title, widgets in (('Health and problems', health), ('Workload CVEs and scans', vulns),
                               ('Deploy and runtime violations', violations), ('Kyverno', kyverno))
    ]}


def resolve(api):
    hosts = {}
    inventory = api('host.get', {'output': ['hostid', 'host', 'name'],
                                 'filter': {'host': [CLUSTER_HOST, ASSURANCE_HOST]}})
    for row in inventory:
        hosts[row['host']] = row
    if set(hosts) != {CLUSTER_HOST, ASSURANCE_HOST} or hosts[CLUSTER_HOST]['hostid'] != CLUSTER_HOST_ID:
        raise ValueError('Required Zabbix hosts are missing or cooked-k8s does not match host 10821')
    cluster_keys = [k for _, k in HEALTH + KUBE] + [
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
        # Omit sharing and owner fields on update. Replace only generated configuration.
        definition = {k: v for k, v in definition.items() if k != 'private'}
        return api('dashboard.update', {'dashboardid': dashboard_id, **definition})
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
