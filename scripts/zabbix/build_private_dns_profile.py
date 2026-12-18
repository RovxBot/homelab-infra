#!/usr/bin/env python3
"""Export the additive native Zabbix 8.0 private DNS profile without API writes."""
import argparse
import json
from pathlib import Path
import uuid

from build_kubernetes_profile import serialize

NAME = 'Homelab Platform - Private DNS'
GROUP = 'Templates/Homelab'
PREFIX = 'platform.dns.'
STATE = PREFIX + 'inventory'
COVERAGE = PREFIX + 'coverage'
LLD = '[{#UID},{#IP}]'
POD = PREFIX + 'pod.'
RAW = POD + 'snapshot' + LLD
VOTE = POD + 'qualified' + LLD
SOURCE_PROBLEM = 'Private DNS: KSM discovery telemetry stale'
COVERAGE_PROBLEM = 'Private DNS: Resolver replica or endpoint telemetry incomplete'

KSM_FAMILIES = (
    'kube_replicaset_owner', 'kube_pod_info', 'kube_pod_status_ready',
    'kube_pod_created', 'kube_pod_deletion_timestamp', 'kube_deployment_spec_replicas',
    'kube_deployment_status_replicas_ready', 'kube_endpointslice_info',
    'kube_endpointslice_labels', 'kube_endpointslice_ports', 'kube_endpointslice_endpoints',
)
DNS_FAMILIES = (
    'coredns_build_info', 'process_start_time_seconds', 'coredns_dns_requests_total',
    'coredns_dns_responses_total', 'coredns_proxy_request_duration_seconds_sum',
    'coredns_proxy_request_duration_seconds_count', 'coredns_proxy_healthcheck_failures_total',
    'coredns_forward_healthcheck_broken_total', 'coredns_forward_max_concurrent_rejects_total',
    'coredns_panics_total',
)
MACROS = {
    'KSM.URL': ('https://zabbix-kube-state-metrics.zabbix.svc:8080/metrics',
                'Existing TLS KSM endpoint; preserve certificate and hostname verification.'),
    'MIN.REPLICAS': ('2', 'Minimum desired replicas; every ready Pod and endpoint must be covered.'),
    'FRESH': ('95', 'Maximum scrape age and adjacent recovery scrape gap in seconds.'),
    'STALE': ('3m', 'No-data warning threshold using strict server timing.'),
    'VOTE.AGE': ('95s', 'Maximum age of a per-Pod coverage evaluation.'),
}


def uid(key):
    return uuid.UUID(bytes=uuid.uuid5(uuid.NAMESPACE_URL, NAME + '/' + key).bytes, version=4).hex


def macro(name):
    return '{$PRIVATE.DNS.' + name + '}'


def step(kind, parameter):
    return {'type': kind, 'parameters': [parameter]}


def normalize(families, script, *, dns_namespace_only=False):
    # Bound parser work and pass only the selected sample lines to the native
    # Prometheus parser. Count lines independently to catch partial parses.
    selector = '|'.join(families)
    filter_namespace = (" && /[{,]namespace=\"internal-dns\"[,}]/.test(line)"
                        if dns_namespace_only else '')
    filter_samples = rf"""
if (value.length > 12000000) throw 'Metrics response exceeds size limit';
var lines = value.split('\n'), selected = [];
for (var i = 0; i < lines.length; i++) {{
    var line = lines[i].trim();
    if (/^(?:{selector})(?![a-zA-Z0-9_:])/.test(line){filter_namespace}) {{
        selected.push(line);
        if (selected.length > 16000) throw 'Too many selected metric samples';
    }}
}}
return selected.join('\n') + '\nsecops_selected_samples ' + selected.length + '\n';
""".strip()
    verify_count = """
var parsed = JSON.parse(value), count = parsed.filter(function (row) {
    return row.name === 'secops_selected_samples';
});
if (count.length !== 1 || Number(count[0].value) !== parsed.length - 1) throw 'Incomplete Prometheus parse';
value = JSON.stringify(parsed.filter(function (row) { return row.name !== 'secops_selected_samples'; }));
""".strip()
    javascript = Path(__file__).with_name(script).read_text()
    parser = step('PROMETHEUS_TO_JSON', '')
    parser.update(error_handler='CUSTOM_ERROR', error_handler_params='Malformed Prometheus sample')
    return [step('JAVASCRIPT', filter_samples), parser,
            step('JAVASCRIPT', verify_count + '\n' + javascript)]


def item(key, name, kind, *, value_type='UNSIGNED', history='1d', **fields):
    return {'uuid': uid(key), 'name': name, 'type': kind, 'key': key,
            'value_type': value_type, 'history': history, 'trends': '0', **fields,
            'tags': [{'tag': 'component', 'value': 'private-dns'}]}


def dependent(key, name, master, json_path, **fields):
    return item(key, name, 'DEPENDENT', master_item={'key': master},
                preprocessing=[step('JSONPATH', json_path)], **fields)


def http(key, name, url, preprocessing, *, tls=False, **fields):
    return item(key, name, 'HTTP_AGENT', value_type='TEXT', history='1h', delay='1m',
                url=url, status_codes='200', timeout='10s', follow_redirects='NO',
                **({'verify_peer': 'YES', 'verify_host': 'YES'} if tls else {}),
                preprocessing=preprocessing, **fields)


def calculated(key, name, formula):
    return item(key, name, 'CALCULATED', delay='1m', params=formula)


def path(key, host=''):
    return f'/{host}/{key}'


def recent(key, host=''):
    ref = path(key, host)
    limit = macro('FRESH')
    return f'now()-lastclock({ref})<={limit}'


def fresh(key, host=''):
    ref = path(key, host)
    limit = macro('FRESH')
    return (f'{recent(key, host)} and lastclock({ref})-lastclock({ref},#2)<={limit} and '
            f'lastclock({ref},#2)-lastclock({ref},#3)<={limit}')


def stale(key):
    return f'nodata({path(key, NAME)},{macro("STALE")},"strict")=1'


def trigger(name, expression, recovery, description, dependency=None):
    data = {'uuid': uid(name), 'name': name, 'expression': expression, 'priority': 'WARNING',
            'recovery_mode': 'RECOVERY_EXPRESSION', 'recovery_expression': recovery,
            'description': description, 'tags': [{'tag': 'scope', 'value': 'availability'}]}
    if dependency:
        data['dependencies'] = [{field: dependency[field] for field in ('name', 'expression', 'recovery_expression')}]
    return data


def discovery():
    prototypes = [http(
        RAW, 'Private DNS {#POD}: Validated metrics snapshot', 'http://{#IP}:9153/metrics',
        normalize(DNS_FAMILIES, 'private_dns_snapshot.js'),
        description='Compact direct resolver scrape; cumulative counters are not interval rates.',
    )]
    metrics = [
        ('started', 'Process start', 'FLOAT', 'unixtime'),
        ('interval', 'Counter interval confidence', 'CHAR', ''),
        ('requests', 'DNS requests, cumulative (-1 absent)', 'FLOAT', ''),
        ('udp', 'UDP requests, cumulative (-1 absent)', 'FLOAT', ''),
        ('tcp', 'TCP requests, cumulative (-1 absent)', 'FLOAT', ''),
        *(('responses.' + code, code + ' responses, cumulative (-1 absent)', 'FLOAT', '')
          for code in ('NOERROR', 'NXDOMAIN', 'SERVFAIL', 'REFUSED', 'other')),
        ('forward_count', 'Forward observations, cumulative (-1 absent)', 'FLOAT', ''),
        ('forward_mean', 'Forward cumulative mean duration (-1 unknown)', 'FLOAT', 's'),
        ('forward_failures', 'Forward healthcheck failures, cumulative (-1 absent)', 'FLOAT', ''),
        ('broken', 'All upstreams unhealthy events, cumulative', 'UNSIGNED', ''),
        ('rejects', 'Forward concurrency rejections, cumulative', 'UNSIGNED', ''),
        ('panics', 'Panics, cumulative', 'UNSIGNED', ''),
    ]
    for field, name, value_type, units in metrics:
        prototypes.append(dependent(
            POD + field + LLD, 'Private DNS {#POD}: ' + name, RAW, '$.' + field, value_type=value_type,
            **({'units': units} if units else {}),
        ))
    present = POD + 'present' + LLD
    prototypes.append(item(
        present, 'Private DNS {#POD}: Current ready Service endpoint membership', 'DEPENDENT',
        master_item={'key': STATE}, preprocessing=[step('JAVASCRIPT', """
var targets = JSON.parse(value).targets;
return targets.some(function (pod) {
    return pod.uid === '{#UID}' && pod.ip === '{#IP}' && pod.created === Number('{#CREATED}');
}) ? 1 : 0;
""".strip())],
    ))
    started = POD + 'started' + LLD
    # A vote is only valid after three adjacent observations of the same process.
    formula = (f'last({path(present)})=1 and {recent(present)} and {fresh(started)} and '
               f'last({path(started)})>={{#CREATED}}-30 and '
               f'changecount({path(started)},#3)=0')
    prototypes.append(calculated(VOTE, 'Private DNS {#POD}: Fresh replica coverage', formula))

    # Fixed singleton counters have stable labels. Detect new events only across
    # adjacent observations of the same process. Do not alert on cumulative
    # response-code totals or optional/multiple upstream series.
    event_prototypes = []
    for field, label in (('broken', 'All upstreams unhealthy'),
                         ('rejects', 'Forward concurrency rejection'), ('panics', 'Panic')):
        metric = path(POD + field + LLD, NAME)
        start_ref = path(started, NAME)
        membership = f'last({path(present, NAME)})=1 and {recent(present, NAME)}'
        expression = (f'{membership} and {recent(POD + field + LLD, NAME)} and '
                      f'{recent(started, NAME)} and changecount({start_ref},#2)=0 and '
                      f'lastclock({metric})=lastclock({start_ref}) and '
                      f'lastclock({metric},#2)=lastclock({start_ref},#2) and '
                      f'lastclock({metric})-lastclock({metric},#2)<={macro("FRESH")} and '
                      f'last({metric})>last({metric},#2)')
        recovery = (f'{membership} and {fresh(started, NAME)} and changecount({start_ref},#3)=0 and '
                    f'{fresh(POD + field + LLD, NAME)} and lastclock({metric})=lastclock({start_ref}) and '
                    f'changecount({metric},#3)=0')
        event_prototypes.append(trigger('Private DNS {#POD}: ' + label, expression, recovery,
                                        'A new fixed-label counter event on an observed resolver process; '
                                        'three fresh stable samples required for recovery.'))
    key = PREFIX + 'discovery'
    return {'uuid': uid(key), 'name': 'Private DNS ready Service endpoint Pods', 'type': 'DEPENDENT', 'key': key,
            'master_item': {'key': STATE}, 'lifetime_type': 'DELETE_AFTER', 'lifetime': '1d',
            'enabled_lifetime_type': 'DISABLE_IMMEDIATELY',
            'preprocessing': [step('JSONPATH', '$.targets')],
            'lld_macro_paths': [{'lld_macro': '{#' + name.upper() + '}', 'path': '$.' + name}
                                for name in ('uid', 'pod', 'ip', 'created')],
            'item_prototypes': prototypes, 'trigger_prototypes': event_prototypes}


def build():
    ksm = http(STATE, 'Private DNS: Validated KSM endpoint and Pod inventory', macro('KSM.URL'),
               normalize(KSM_FAMILIES, 'private_dns_discovery.js', dns_namespace_only=True), tls=True,
               query_fields=[{'name': 'resources', 'value': 'pods,replicasets,deployments,endpointslices'}])
    fields = [
        ('desired', 'Deployment desired replicas', 'UNSIGNED'),
        ('reported', 'Deployment reported ready replicas', 'UNSIGNED'),
        ('pods', 'Ready owned Pods', 'UNSIGNED'),
        ('endpoints', 'Ready Service endpoints', 'UNSIGNED'),
        ('count', 'Ready verified Pod/address targets', 'UNSIGNED'),
        ('topology', 'Ready Pod and endpoint topology consistent', 'UNSIGNED'),
        ('cohort', 'Ready Pod UID/address cohort', 'TEXT'),
    ]
    items = [ksm] + [dependent(PREFIX + field, 'Private DNS: ' + name, STATE, '$.' + field, value_type=kind)
                     for field, name, kind in fields]

    def read(field):
        return f'last({path(PREFIX + field)})'

    peers = f'sum(last_foreach(//{POD}qualified[*,*],{macro("VOTE.AGE")}))'
    coverage = (f'{peers}={read("count")} and {read("topology")}=1 and '
                f'{read("count")}={read("pods")} and {read("count")}={read("endpoints")} and '
                f'{read("count")}={read("reported")} and {read("count")}>={read("desired")} and '
                f'{read("desired")}>={macro("MIN.REPLICAS")} and {recent(PREFIX + "count")}')
    items.append(calculated(COVERAGE, 'Private DNS: Coverage of every ready resolver endpoint', coverage))
    source = trigger(SOURCE_PROBLEM, stale(STATE), fresh(STATE, NAME),
                     'Check TLS KSM collection and valid deployment, Pod and EndpointSlice inventory.')
    ref = path(COVERAGE, NAME)
    cover = trigger(
        COVERAGE_PROBLEM,
        f'{recent(STATE, NAME)} and '
        f'({stale(COVERAGE)} or ({recent(COVERAGE, NAME)} and count({ref},#3,"eq","0")=3))',
        f'{fresh(STATE, NAME)} and {fresh(COVERAGE, NAME)} and count({ref},#3,"eq","1")=3 '
        f'and changecount({path(PREFIX + "cohort", NAME)},#3)=0',
        'Check Deployment, exact Service endpoints, Pod identity and direct metrics. '
        'Three fresh evaluations and a stable cohort are required for recovery. '
        'Gatus independently checks actual DNS resolution.', source,
    )
    return {'zabbix_export': {
        'version': '8.0', 'template_groups': [{'uuid': uid(GROUP), 'name': GROUP}],
        'templates': [{'uuid': uid(NAME), 'template': NAME, 'name': NAME,
                       'description': 'Native per-endpoint CoreDNS telemetry and freshness. See #2554.',
                       'groups': [{'name': GROUP}], 'items': items, 'discovery_rules': [discovery()],
                       'macros': [{'macro': macro(key), 'value': val, 'description': desc}
                                  for key, (val, desc) in MACROS.items()]}],
        'triggers': [source, cover],
    }}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--format', choices=('yaml', 'json'), default='yaml')
    parser.add_argument('--output', required=True, type=Path)
    options = parser.parse_args()
    data = build()
    options.output.write_text(serialize(data) if options.format == 'yaml' else json.dumps(data, indent=2) + '\n')
