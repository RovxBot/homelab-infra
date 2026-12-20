#!/usr/bin/env python3
"""Build the additive StackRox operational health template for Zabbix 8.0."""

import argparse
from pathlib import Path

from build_infrastructure_profile import uid
from build_kubernetes_profile import serialize
import stackrox_security

TEMPLATE = 'Homelab Security - StackRox'
GROUP = 'Templates/Homelab'
URL = '{$STACKROX.URL}'
TOKEN = '{$STACKROX.TOKEN}'
ORIGIN = 'https://stackrox.internal.cooked.beer'
POLL = '1m'
FRESH = '150s'
ASSESSMENT_MAX_AGE = 900
# Tag unhealthy timestamps above every four-digit UTC year while keeping an
# exact integer in Zabbix trigger arithmetic. Healthy timestamps are untagged.
UNHEALTHY_OFFSET = 10**12

ENDPOINTS = {
    'ping': ('/v1/ping', 'Central ping', 'available', 'UNSIGNED'),
    'metadata': ('/v1/metadata', 'Central metadata', 'version', 'CHAR'),
    'database': ('/v1/database/status', 'Central database status', 'status', 'UNSIGNED'),
    'definitions': ('/v1/integrationhealth/vulndefinitions?component=SCANNER_V4',
                    'Scanner V4 definitions timestamp', 'timestamp', 'UNSIGNED'),
    'scanner': ('/v1/integrationhealth/imageintegrations',
                'Scanner V4 integration assessment', 'assessment', 'UNSIGNED'),
}

# Protobuf timestamps use UTC and can include up to nine fractional digits.
# Check the calendar explicitly because Date.parse accepts rolled-over dates.
TIMESTAMP = r"""
function timestamp(text) {
    if (typeof text !== 'string' ||
        !/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,9})?Z$/.test(text)) return 0;
    var ms = Date.parse(text.slice(0, 19) + 'Z');
    if (!(ms > 0) || new Date(ms).toISOString().slice(0, 19) !== text.slice(0, 19)) return 0;
    return ms <= Date.now() ? ms / 1000 : 0;
}
"""
PARSERS = {
    'ping': """return response.status === 'ok' ? 1 : 0;""",
    'metadata': r"""
var version = response.version;
if (typeof version !== 'string' || version.length > 64 ||
    !/^v?\d+\.\d+\.\d+(?:[-+][a-zA-Z0-9.+-]+)?$/.test(version) ||
    typeof response.releaseBuild !== 'boolean') version = 'unavailable';
var status = response.licenseStatus;
var license = status === 'VALID' ? 1 : status === 'INVALID' || status === 'EXPIRED' ? 2 : 0;
return JSON.stringify({version: version, license: license});
""",
    'database': """
if (typeof response.databaseAvailable !== 'boolean') return 0;
return response.databaseAvailable ? 1 : 2;
""",
    'definitions': 'return timestamp(response.lastUpdatedTimestamp);',
    'scanner': """
var rows = response.integrationHealth;
if (!Array.isArray(rows)) return 0;
var scanner = null;
for (var i = 0; i < rows.length; i++) {
    var row = rows[i];
    if (!row || typeof row.name !== 'string' || row.type !== 'IMAGE_INTEGRATION') return 0;
    if (row.name !== 'Scanner V4') continue;
    if (scanner) return 0;
    scanner = row;
}
if (!scanner) return 0;
var observed = timestamp(scanner.lastTimestamp);
if (!observed) return 0;
// Registration time is not an assessment timestamp.
if (scanner.status === 'UNINITIALIZED') return 1;
if (Math.floor(Date.now() / 1000) - observed >= __MAX_AGE__) return 0;
if (scanner.status === 'UNHEALTHY') return __UNHEALTHY_OFFSET__ + observed;
if (scanner.status === 'HEALTHY') return observed;
return 0;
""".replace('__MAX_AGE__', str(ASSESSMENT_MAX_AGE)).replace('__UNHEALTHY_OFFSET__', str(UNHEALTHY_OFFSET)),
}
UNKNOWN = {'metadata': '{"version":"unavailable","license":0}'}
EXTRA_ITEMS = {
    'license': ('metadata', 'Central reported license status', 'stackrox.metadata.license'),
    'assessment': ('scanner', 'Scanner V4 timestamp with assessment state', 'stackrox.scanner.assessment.sample'),
}
MAPS = {
    'ping': ('StackRox Central ping', ('Unavailable', 'Reachable')),
    'database': ('StackRox database status', ('Evidence unavailable', 'Available', 'Unavailable')),
    'license': ('StackRox Central reported license status', ('Unknown', 'Valid', 'Invalid or expired')),
    'scanner': ('StackRox Scanner V4 assessment', ('Evidence unavailable', 'Uninitialized', 'Unhealthy', 'Healthy')),
}


def key(source):
    if source in EXTRA_ITEMS:
        return EXTRA_ITEMS[source][2]
    return 'stackrox.' + source + '.' + ENDPOINTS[source][2]


def parser(source):
    unknown = repr(UNKNOWN.get(source, 0))
    prelude = """
if (value.length > 262144) return UNKNOWN;
var response;
try {
    response = JSON.parse(value);
} catch (error) {
    return UNKNOWN;
}
if (!response || typeof response !== 'object' || Array.isArray(response)) return UNKNOWN;
""".replace('UNKNOWN', unknown)
    timestamp = TIMESTAMP if source in ('definitions', 'scanner') else ''
    return (timestamp + prelude + PARSERS[source]).strip()


def items(source):
    endpoint, title, _, kind = ENDPOINTS[source]
    master = 'stackrox.' + source + '.http'
    headers = [{'name': 'Accept', 'value': 'application/json'}]
    # The anonymous ping keeps token failures separate from Central reachability.
    if source != 'ping':
        headers.append({'name': 'Authorization', 'value': 'Bearer ' + TOKEN})
    yield {
        'uuid': uid(master), 'name': title + ' HTTP poll', 'key': master,
        'type': 'HTTP_AGENT', 'value_type': 'TEXT', 'delay': POLL,
        'history': '0', 'trends': '0', 'url': URL + endpoint, 'headers': headers,
        'status_codes': '200', 'follow_redirects': 'NO', 'timeout': '10s',
        'verify_peer': 'YES', 'verify_host': 'YES',
        'preprocessing': [
            {'type': 'CHECK_NOT_SUPPORTED', 'parameters': ['-1'],
             'error_handler': 'CUSTOM_VALUE', 'error_handler_params': '{}'},
            {'type': 'JAVASCRIPT', 'parameters': [parser(source)],
             'error_handler': 'CUSTOM_VALUE', 'error_handler_params': str(UNKNOWN.get(source, 0))},
        ],
    }
    projections = {
        'metadata': ('Central version', '$.version'),
        'scanner': (title, f'var sample = Number(value); return sample >= {UNHEALTHY_OFFSET} ? 2 : sample > 1 ? 3 : sample;'),
    }
    title, projection = projections.get(source, (title, None))
    yield dependent(source, title, kind, master, projection)
    for extra, (parent, label, _) in EXTRA_ITEMS.items():
        if source == parent:
            yield dependent(extra, label, 'UNSIGNED', master, '$.license' if extra == 'license' else None)


def dependent(source, title, kind, master, projection):
    summary = key(source)
    item = {
        'uuid': uid(summary), 'name': title, 'key': summary, 'type': 'DEPENDENT',
        'value_type': kind, 'history': '7d', 'trends': '0', 'master_item': {'key': master},
    }
    if projection:
        step = 'JSONPATH' if projection.startswith('$.') else 'JAVASCRIPT'
        item['preprocessing'] = [{'type': step, 'parameters': [projection]}]
    if source in MAPS:
        item['valuemap'] = {'name': MAPS[source][0]}
    if source == 'definitions':
        item['units'] = 'unixtime'
    return item


def triggers():
    def path(source):
        return f'/{TEMPLATE}/{key(source)}'

    def missing(source, window):
        return f'nodata({path(source)},{window},"strict")=1'

    def fresh(source):
        return f'nodata({path(source)},{FRESH},"strict")=0'

    def last(source):
        return f'last({path(source)})'

    def sustained(source, value, duration, window, samples, operator="eq"):
        item = path(source)
        # Require both elapsed time and consecutive polls. Bound the sample span
        # so pre-gap history cannot establish a failure after collection resumes.
        return (f'{fresh(source)} and count({item},{window})>={samples}'
                f' and count({item},#{samples},"{operator}",{value})={samples}'
                f' and now()-lastclock({item},#{samples})>={duration}')

    def trigger(name, source, problem, recovery, priority):
        return {
            'uuid': uid('stackrox:' + name), 'name': 'StackRox: ' + name,
            'expression': problem, 'priority': priority,
            'recovery_mode': 'RECOVERY_EXPRESSION', 'recovery_expression': recovery,
            'tags': [{'tag': 'component', 'value': 'stackrox'}, {'tag': 'signal', 'value': source}],
        }

    for source, (name, duration, window, samples, failed, healthy, priority) in {
        'ping': ('Central unavailable', 300, '7m', 6, 0, 1, 'HIGH'),
        'database': ('Central database unavailable', 300, '7m', 6, 2, 1, 'HIGH'),
    }.items():
        problem = sustained(source, failed, duration, window, samples)
        if source == 'ping':
            problem = f'{missing(source, "5m")} or ({problem})'
        yield trigger(name, source, problem, f'{fresh(source)} and {last(source)}={healthy}', priority)

    # Any still-age-valid healthy timestamp older than an unhealthy assessment
    # must overlap its history: the unhealthy poll could only have arrived
    # at or after that assessment. Keep a minute of margin in the lookback.
    source = 'assessment'
    sample = last(source)
    yield trigger('Scanner V4 integration unhealthy', 'scanner',
                  sustained(source, UNHEALTHY_OFFSET, 600, '12m', 11, 'ge'),
                  f'{fresh(source)} and {sample}>1 and {sample}<{UNHEALTHY_OFFSET}'
                  f' and {sample}<=now() and now()-{sample}<{ASSESSMENT_MAX_AGE}'
                  f' and {sample}+{UNHEALTHY_OFFSET}>max({path(source)},{ASSESSMENT_MAX_AGE + 60}s)', 'HIGH')

    source = 'license'
    yield trigger('Central reports an invalid or expired license', source,
                  f'{fresh(source)} and {last(source)}=2',
                  f'{fresh(source)} and {last(source)}=1', 'WARNING')

    for source, label in {
        'metadata': 'Central metadata', 'license': 'Central license status', 'database': 'Central database',
        'definitions': 'Scanner V4 definitions', 'scanner': 'Scanner V4 assessment',
    }.items():
        unknown = '"unavailable"' if source == 'metadata' else 0
        item = path(source)
        # An older poll establishes the startup grace even if later polls were intermittent.
        invalid = (f'count({item},15m,"ne",{unknown})=0'
                   f' and count({item},1h:now-15m)>0')
        yield trigger(label + ' evidence unavailable', source, f'{missing(source, "15m")} or ({invalid})',
                      f'{fresh(source)} and {last(source)}<>{unknown}', 'WARNING')

    source = 'definitions'
    for hours, priority in ((24, 'WARNING'), (48, 'HIGH')):
        current = f'{fresh(source)} and {last(source)}>0 and {last(source)}<=now()'
        age = f'now()-{last(source)}'
        yield trigger(f'Scanner V4 definitions at least {hours}h old', source,
                      f'{current} and {age}>={hours * 3600}',
                      f'{current} and {age}<86400', priority)

    source = 'scanner'
    yield trigger('Scanner V4 assessment uninitialized', source,
                  f'{fresh(source)} and {last(source)}=1',
                  f'{fresh(source)} and {last(source)}>=2', 'INFO')


def build(*, security_operations=False):
    template = {
        'uuid': uid(TEMPLATE), 'template': TEMPLATE, 'name': TEMPLATE,
        'description': 'Operational health from Central. Use existing Kubernetes deployment telemetry alongside this template.',
        'groups': [{'name': GROUP}],
        'macros': [
            {'macro': URL, 'value': ORIGIN},
            {'macro': TOKEN, 'type': 'SECRET_TEXT', 'description': 'Host-level StackRox Zabbix-Monitoring bearer token'},
        ],
        'items': [item for source in ENDPOINTS for item in items(source)],
        'valuemaps': [
            {'uuid': uid(name), 'name': name,
             'mappings': [{'value': str(code), 'newvalue': label} for code, label in enumerate(labels)]}
            for name, labels in MAPS.values()
        ],
    }
    problems = list(triggers())
    if security_operations:
        template['macros'].append({
            'macro': stackrox_security.REPORT_TOKEN, 'type': 'SECRET_TEXT',
            'description': 'Dedicated scoped StackRox Security Operations token',
        })
        for source in stackrox_security.SOURCES:
            template['items'].extend(stackrox_security.items(source, URL, TIMESTAMP))
        for name, labels in stackrox_security.VALUE_MAPS.items():
            template['valuemaps'].append({
                'uuid': uid(name), 'name': name,
                'mappings': [{'value': str(code), 'newvalue': label}
                             for code, label in enumerate(labels)],
            })
        problems.extend(stackrox_security.triggers(TEMPLATE))
    return {'zabbix_export': {'version': '8.0',
                              'template_groups': [{'uuid': uid('group'), 'name': GROUP}],
                              'templates': [template], 'triggers': problems}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--security-operations', action='store_true',
                        help='Include the separately approved Security Operations reporting')
    args = parser.parse_args()
    args.output.write_text(serialize(build(security_operations=args.security_operations)), encoding='utf-8')


if __name__ == '__main__':
    main()
