#!/usr/bin/env python3
"""Export the additive native Zabbix 8.0 Kyverno profile without API writes."""
import argparse
import json
from pathlib import Path
import uuid

from build_kubernetes_profile import serialize

NAME = 'Homelab Security - Kyverno'
GROUP = 'Templates/Homelab'
PREFIX = 'security.kyverno.'
STATE = PREFIX + 'inventory'
COVERAGE = PREFIX + 'coverage'
ASSURANCE = PREFIX + 'assurance.ok'
LLD = '[{#UID},{#IP}]'
POD = PREFIX + 'pod.'
RAW = POD + 'snapshot' + LLD
VOTE = POD + 'qualified' + LLD
SOURCE_PROBLEM = 'Kyverno: KSM discovery and assurance telemetry stale'
COVERAGE_PROBLEM = 'Kyverno: Admission replica telemetry incomplete'
ASSURANCE_PROBLEM = 'Kyverno: Hourly policy assurance missing, suspended or overdue'

KSM_FAMILIES = (
    'kube_replicaset_owner', 'kube_pod_info', 'kube_pod_status_ready',
    'kube_pod_created', 'kube_pod_deletion_timestamp', 'kube_deployment_spec_replicas',
    'kube_deployment_status_replicas_ready', 'kube_cronjob_info', 'kube_cronjob_created',
    'kube_cronjob_spec_suspend', 'kube_cronjob_status_last_schedule_time',
    'kube_cronjob_status_last_successful_time',
)
KYVERNO_FAMILIES = (
    'kyverno_info', 'process_start_time_seconds', 'kyverno_admission_requests_total',
    'kyverno_validating_policy_results_total', 'kyverno_breaker_total',
    'kyverno_breaker_drops_total', 'kyverno_events_dropped_total',
    'kyverno_admission_review_duration_seconds_sum', 'kyverno_admission_review_duration_seconds_count',
    'kyverno_validating_policy_execution_duration_seconds_sum',
    'kyverno_validating_policy_execution_duration_seconds_count',
)
MACROS = {
    'KSM.URL': ('https://zabbix-kube-state-metrics.zabbix.svc:8080/metrics',
                'Existing TLS KSM endpoint. Preserve the server CA and hostname verification.'),
    'MIN.REPLICAS': ('2', 'Minimum ready admission replicas, including during rollouts.'),
    'FRESH': ('95', 'Maximum scrape age and adjacent recovery scrape gap in seconds.'),
    'STALE': ('3m', 'No-data warning threshold, using strict Zabbix server timing.'),
    'VOTE.AGE': ('95s', 'Maximum age of a per-Pod coverage evaluation.'),
    'ASSURANCE.MAX.AGE': ('4500', 'Maximum successful completion age in seconds for hourly assurance.'),
    'ASSURANCE.RUN.GRACE': ('420', 'Seconds allowed for the most recently scheduled assurance run.'),
}


def uid(key):
    return uuid.UUID(bytes=uuid.uuid5(uuid.NAMESPACE_URL, NAME + '/' + key).bytes, version=4).hex


def macro(name):
    return '{$KYVERNO.' + name + '}'


def step(kind, parameter):
    return {'type': kind, 'parameters': [parameter]}


def normalize(families, script, *, kyverno_namespace_only=False):
    # Bound parser work and pass only the selected sample lines to the native
    # Prometheus parser. Count lines independently to catch partial parses.
    selector = '|'.join(families)
    filter_namespace = (" && /[{,]namespace=\"kyverno\"[,}]/.test(line)"
                        if kyverno_namespace_only else '')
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
            'tags': [{'tag': 'component', 'value': 'kyverno-security'}]}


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
            'description': description, 'tags': [{'tag': 'scope', 'value': 'security-operations'}]}
    if dependency:
        data['dependencies'] = [{field: dependency[field] for field in ('name', 'expression', 'recovery_expression')}]
    return data


def discovery():
    prototypes = [http(
        RAW, 'Kyverno {#POD}: Validated metrics snapshot', 'http://{#IP}:8000/metrics',
        normalize(KYVERNO_FAMILIES, 'kyverno_snapshot.js'),
        description='Compact summary of a successful direct Pod scrape. Raw metric labels are not stored.',
    )]
    metrics = [
        ('started', 'Process start', 'FLOAT', 'unixtime'),
        ('interval', 'Counter interval confidence', 'CHAR', ''),
        ('requests', 'Observed admission requests, cumulative', 'UNSIGNED', ''),
        ('denied', 'Observed admission denials, cumulative', 'UNSIGNED', ''),
        ('admission_mean', 'Admission review cumulative mean duration', 'FLOAT', 's'),
        ('evaluation_mean', 'Policy evaluation cumulative mean duration', 'FLOAT', 's'),
        ('report_checks', 'Admission report breaker checks, cumulative (-1 absent)', 'FLOAT', ''),
        ('report_drops', 'Admission reports dropped at breaker, cumulative (-1 absent)', 'FLOAT', ''),
        ('events_dropped', 'Kubernetes events dropped, cumulative (-1 absent)', 'FLOAT', ''),
        *(('outcomes.' + state, 'Validating policy ' + state + ' results, cumulative', 'UNSIGNED', '')
          for state in ('pass', 'fail', 'warn', 'error', 'skip')),
    ]
    for field, name, value_type, units in metrics:
        prototypes.append(dependent(
            POD + field + LLD, 'Kyverno {#POD}: ' + name, RAW, '$.' + field, value_type=value_type,
            **({'units': units} if units else {}),
        ))
    present = POD + 'present' + LLD
    prototypes.append(item(
        present, 'Kyverno {#POD}: Current ready UID/address membership', 'DEPENDENT',
        master_item={'key': STATE}, preprocessing=[step('JAVASCRIPT', """
var targets = JSON.parse(value).targets;
return targets.some(function (pod) {
    return pod.uid === '{#UID}' && pod.ip === '{#IP}' && pod.created === Number('{#CREATED}');
}) ? 1 : 0;
""".strip())],
    ))
    started = POD + 'started' + LLD
    # A vote needs three adjacent valid scrapes of the same running process.
    # Use the dependent process item for all history checks so they evaluate
    # the same scrape, even while the preprocessing queue is draining.
    formula = (f'last({path(present)})=1 and {recent(present)} and {fresh(started)} and '
               f'changecount({path(started)},#3)=0')
    prototypes.append(calculated(VOTE, 'Kyverno {#POD}: Fresh replica coverage', formula))
    key = PREFIX + 'discovery'
    return {'uuid': uid(key), 'name': 'Kyverno ready admission Pods', 'type': 'DEPENDENT', 'key': key,
            'master_item': {'key': STATE}, 'lifetime_type': 'DELETE_AFTER', 'lifetime': '1d',
            'enabled_lifetime_type': 'DISABLE_IMMEDIATELY',
            'preprocessing': [step('JSONPATH', '$.targets')],
            'lld_macro_paths': [{'lld_macro': '{#' + name.upper() + '}', 'path': '$.' + name}
                                for name in ('uid', 'pod', 'ip', 'created')],
            'item_prototypes': prototypes}


def build():
    ksm = http(STATE, 'Kyverno: Validated KSM discovery and assurance state', macro('KSM.URL'),
               normalize(KSM_FAMILIES, 'kyverno_discovery.js', kyverno_namespace_only=True), tls=True,
               query_fields=[{'name': 'resources', 'value': 'pods,replicasets,deployments,cronjobs'}])
    fields = [
        ('desired', 'Admission deployment desired replicas', 'UNSIGNED', ''),
        ('reported', 'Admission deployment reported ready replicas', 'UNSIGNED', ''),
        ('count', 'Ready admission Pods selected for scraping', 'UNSIGNED', ''),
        ('cohort', 'Admission Pod UID/address cohort', 'TEXT', ''),
        ('assurance.state', 'Assurance CronJob state (-1 missing, 0 active, 1 suspended)', 'FLOAT', ''),
        ('assurance.created', 'Assurance CronJob creation', 'UNSIGNED', 'unixtime'),
        ('assurance.scheduled', 'Assurance CronJob last schedule', 'UNSIGNED', 'unixtime'),
        ('assurance.success', 'Assurance CronJob last successful completion', 'UNSIGNED', 'unixtime'),
    ]
    items = [ksm] + [dependent(PREFIX + field, 'Kyverno: ' + name, STATE, '$.' + field,
                               value_type=kind, **({'units': units} if units else {}))
                     for field, name, kind, units in fields]

    def read(field, host=''):
        return f'last({path(PREFIX + field, host)})'

    peers = f'sum(last_foreach(//{POD}qualified[*,*],{macro("VOTE.AGE")}))'
    # Compare both the discovered and desired counts. A healthy surge Pod does
    # not cover for a different ready Pod whose scrape is missing.
    coverage = (f'{peers}={read("count")} and {read("count")}>={read("reported")} and '
                f'{read("count")}>={read("desired")} and {read("desired")}>={macro("MIN.REPLICAS")} '
                f'and {recent(PREFIX + "count")}')
    items.append(calculated(COVERAGE, 'Kyverno: Coverage of every ready admission replica', coverage))

    cron_state, born, scheduled, success = (read('assurance.' + field)
                                            for field in ('state', 'created', 'scheduled', 'success'))
    assurance = (f'{cron_state}=0 and {scheduled}>={born} and {success}>={born} and {born}>0 '
                 f'and {scheduled}<=now()+30 and {success}<=now()+30 and now()-{success}<={macro("ASSURANCE.MAX.AGE")} '
                 f'and ({success}>={scheduled} or now()-{scheduled}<={macro("ASSURANCE.RUN.GRACE")}) '
                 f'and {recent(PREFIX + "assurance.state")}')
    items.append(calculated(ASSURANCE, 'Kyverno: Hourly assurance schedule and success within policy', assurance))

    source = trigger(SOURCE_PROBLEM, stale(STATE), fresh(STATE, NAME),
                     'Inspect HTTPS collection and the KSM Pod, ReplicaSet and Deployment metric families.')
    cover_ref = path(COVERAGE, NAME)
    cover = trigger(
        COVERAGE_PROBLEM,
        f'{recent(STATE, NAME)} and '
        f'({stale(COVERAGE)} or ({recent(COVERAGE, NAME)} and count({cover_ref},#3,"eq","0")=3))',
        f'{fresh(STATE, NAME)} and {fresh(COVERAGE, NAME)} and count({cover_ref},#3,"eq","1")=3 '
        f'and changecount({path(PREFIX + "cohort", NAME)},#3)=0',
        'Check discovery, replica readiness and direct HTTP collection for every ready Pod. '
        'Three evaluations and a stable cohort are required for recovery.', source,
    )
    job_ref = path(ASSURANCE, NAME)
    job = trigger(
        ASSURANCE_PROBLEM,
        f'{recent(STATE, NAME)} and '
        f'({stale(ASSURANCE)} or ({recent(ASSURANCE, NAME)} and last({job_ref})=0))',
        f'{fresh(STATE, NAME)} and {fresh(ASSURANCE, NAME)} and count({job_ref},#3,"eq","1")=3 '
        f'and {read("assurance.success", NAME)}>={read("assurance.scheduled", NAME)}',
        'Inspect CronJob status and the independent assurance evidence. A completed run conveys execution health.', source,
    )
    return {'zabbix_export': {
        'version': '8.0', 'template_groups': [{'uuid': uid(GROUP), 'name': GROUP}],
        'templates': [{'uuid': uid(NAME), 'template': NAME, 'name': NAME,
                       'description': 'Direct per-Pod admission telemetry and hourly assurance execution health. See #2139.',
                       'groups': [{'name': GROUP}], 'items': items, 'discovery_rules': [discovery()],
                       'macros': [{'macro': macro(key), 'value': val, 'description': desc}
                                  for key, (val, desc) in MACROS.items()]}],
        'triggers': [source, cover, job],
    }}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--format', choices=('yaml', 'json'), default='yaml')
    parser.add_argument('--output', required=True, type=Path)
    options = parser.parse_args()
    data = build()
    options.output.write_text(serialize(data) if options.format == 'yaml' else json.dumps(data, indent=2) + '\n')
