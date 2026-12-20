"""Opt-in StackRox 5.0.1 Security Operations items and aggregate triggers."""

import json

from build_infrastructure_profile import uid

REPORT_TOKEN = '{$STACKROX.REPORTING.TOKEN}'
SCOPE = 'Cluster:r/^cooked-k8s$'
IMAGE_LIMIT = 250
MAX_SCAN_AGE = 7 * 86400
MAX_CONTACT_AGE = 300
CONSOLE = 'https://stackrox.cooked.beer/main/'
PREFIX = 'stackrox.security.'
SOURCES = {
    'vulnerability': ('Workload vulnerability and scan', '15m', 1080),
    'violation': ('Active policy violation', '5m', 390),
    'sensor': ('Central Sensor health', '2m', 180),
}

OBSERVED = SCOPE + '+Vulnerability State:OBSERVED'
ACTIVE = SCOPE + '+Violation State:ACTIVE'
VULN_FILTERS = {
    level: OBSERVED + '+Severity:' + level.upper() + '_VULNERABILITY_SEVERITY'
    for level in ('critical', 'important')
}
TOP_VULNS = OBSERVED + '+Severity:CRITICAL_VULNERABILITY_SEVERITY,IMPORTANT_VULNERABILITY_SEVERITY'
VULNERABILITY = {
    **{level: ('imageCVECount', query) for level, query in VULN_FILTERS.items()},
    **{level + 'Fixable': ('imageCVECount', query + '+Fixable:true')
       for level, query in VULN_FILTERS.items()},
    'affectedImages': ('imageCount', TOP_VULNS),
    'affectedDeployments': ('deploymentCount', TOP_VULNS),
    'images': ('imageCount', SCOPE),
}

SEVERITIES = ('low', 'medium', 'high', 'critical')
VIOLATION = {
    stage + level.title(): ('violationCount', ACTIVE + '+Lifecycle Stage:' + stage.upper()
                            + '+Severity:' + level.upper() + '_SEVERITY')
    for stage in ('deploy', 'runtime') for level in SEVERITIES
}
VIOLATION.update({
    'deployCriticalRecent': ('violationCount', VIOLATION['deployCritical'][1] + '+Violation Time:<24h'),
    'runtimeHighRecent': ('violationCount', ACTIVE + '+Lifecycle Stage:RUNTIME'
                          '+Severity:HIGH_SEVERITY,CRITICAL_SEVERITY+Violation Time:<24h'),
})

FIELDS = {
    'vulnerability': {
        'critical': 'Critical observed workload CVEs',
        'important': 'Important observed workload CVEs',
        'criticalFixable': 'Fixable critical observed workload CVEs',
        'importantFixable': 'Fixable important observed workload CVEs',
        'affectedImages': 'Images with critical or important observed CVEs',
        'affectedDeployments': 'Deployments with critical or important observed CVEs',
        'images': 'Image records in workload scope',
        'scanned': 'Images with a scan timestamp',
        'unscanned': 'Images without a scan timestamp',
        'stale': 'Images with scans at least 7 days old',
        'oldest': 'Oldest available image scan',
    },
    'violation': {
        **{stage + level.title(): f'Active {stage} violations ({level})'
           for stage in ('deploy', 'runtime') for level in SEVERITIES},
        'deployCriticalRecent': 'Active critical deploy violations with activity in 24h',
        'runtimeHighRecent': 'Active high or critical runtime violations with activity in 24h',
    },
    'sensor': {'state': 'Central-reported Sensor health', 'contact': 'Last Sensor contact'},
}
EVIDENCE_MAP = 'StackRox reporting evidence'
SENSOR_MAP = 'StackRox Sensor health'
VALUE_MAPS = {
    EVIDENCE_MAP: ('Unknown: invalid or failed poll', 'Validated response'),
    SENSOR_MAP: ('Uninitialized', 'Unavailable', 'Unhealthy', 'Degraded', 'Healthy'),
}
UNKNOWN = '{"ok":0}'


def key(source, field='snapshot'):
    return PREFIX + source + '.' + field


def graphql_body(source):
    if source == 'sensor':
        query = (f'query ZabbixSecurityOperations {{ clusters(query: {json.dumps(SCOPE)}, '
                 'pagination: {limit: 2}) { name healthStatus { sensorHealthStatus lastContact } } }')
        return json.dumps({'query': query})
    counts = VULNERABILITY if source == 'vulnerability' else VIOLATION
    fields = [f'{alias}: {resolver}(query: {json.dumps(query)})'
              for alias, (resolver, query) in counts.items()]
    if source == 'vulnerability':
        fields.append(f'rows: images(query: {json.dumps(SCOPE)}, '
                      f'pagination: {{limit: {IMAGE_LIMIT}, offset: 0}}) {{ id scanTime }}')
    return json.dumps({'query': 'query ZabbixSecurityOperations { ' + ' '.join(fields) + ' }'})


def parser(source, timestamp):
    counts = VULNERABILITY if source == 'vulnerability' else VIOLATION
    prelude = f"""
if (value.length > 131072) return '{UNKNOWN}';
var response = JSON.parse(value);
if (!response || typeof response !== 'object' || Array.isArray(response) ||
    Object.prototype.hasOwnProperty.call(response, 'errors')) return '{UNKNOWN}';
"""
    if source == 'sensor':
        return timestamp + prelude + f"""
var rows = response.data && response.data.clusters;
if (!Array.isArray(rows) || rows.length !== 1 || !rows[0] ||
    rows[0].name !== 'cooked-k8s' || !rows[0].healthStatus) return '{UNKNOWN}';
var health = rows[0].healthStatus;
var states = {json.dumps([name.upper() for name in VALUE_MAPS[SENSOR_MAP]])};
var state = states.indexOf(health.sensorHealthStatus);
var contact = timestamp(health.lastContact);
if (state < 0 || (!contact && (state === 4 || health.lastContact !== null))) return '{UNKNOWN}';
return JSON.stringify({{ok: 1, state: state, contact: contact}});
"""
    script = prelude + f"""
var data = response.data, fields = {json.dumps(list(counts))}, out = {{ok: 1}};
if (!data || typeof data !== 'object' || Array.isArray(data)) return '{UNKNOWN}';
for (var i = 0; i < fields.length; i++) {{
    var name = fields[i], count = data[name];
    if (typeof count !== 'number' || count < 0 || count > 2147483647 ||
        Math.floor(count) !== count) return '{UNKNOWN}';
    out[name] = count;
}}
"""
    if source == 'violation':
        return script + f"""
if (out.deployCriticalRecent > out.deployCritical ||
    out.runtimeHighRecent > out.runtimeCritical + out.runtimeHigh) return '{UNKNOWN}';
return JSON.stringify(out);
"""
    return timestamp + script + f"""
var rows = data.rows, seen = Object.create(null);
if (!Array.isArray(rows) || rows.length !== out.images || rows.length > {IMAGE_LIMIT} ||
    out.affectedImages > out.images || out.criticalFixable > out.critical ||
    out.importantFixable > out.important) return '{UNKNOWN}';
out.scanned = 0;
out.unscanned = 0;
out.stale = 0;
var oldest = null, now = Math.floor(Date.now() / 1000);
for (var j = 0; j < rows.length; j++) {{
    var row = rows[j];
    if (!row || typeof row.id !== 'string' || row.id.length === 0 ||
        row.id.length > 256 || seen[row.id]) return '{UNKNOWN}';
    seen[row.id] = true;
    if (row.scanTime === null) {{
        out.unscanned++;
        continue;
    }}
    var scan = timestamp(row.scanTime);
    if (!scan) return '{UNKNOWN}';
    out.scanned++;
    if (now - scan >= {MAX_SCAN_AGE}) out.stale++;
    if (oldest === null || scan < oldest) oldest = scan;
}}
if (oldest !== null) out.oldest = oldest;
out.scanComplete = out.images > 0 && out.unscanned === 0 && out.stale === 0 ? 1 : 0;
return JSON.stringify(out);
"""


def items(source, url, timestamp):
    title, delay, _ = SOURCES[source]
    master = key(source)
    headers = [{'name': 'Accept', 'value': 'application/json'},
               {'name': 'Authorization', 'value': 'Bearer ' + REPORT_TOKEN},
               {'name': 'Content-Type', 'value': 'application/json'}]
    yield {
        'uuid': uid(master), 'name': f'StackRox: {title} reporting snapshot', 'key': master,
        'type': 'HTTP_AGENT', 'value_type': 'TEXT', 'delay': delay, 'history': '1d', 'trends': '0',
        'url': url + '/api/graphql', 'headers': headers, 'request_method': 'POST',
        'post_type': 'JSON', 'posts': graphql_body(source),
        'status_codes': '200', 'follow_redirects': 'NO', 'timeout': '10s',
        'verify_peer': 'YES', 'verify_host': 'YES',
        'preprocessing': [
            {'type': 'CHECK_NOT_SUPPORTED', 'parameters': ['-1'], 'error_handler': 'CUSTOM_VALUE',
             'error_handler_params': '{}'},
            {'type': 'JAVASCRIPT', 'parameters': [parser(source, timestamp)],
             'error_handler': 'CUSTOM_VALUE', 'error_handler_params': UNKNOWN},
        ],
    }
    labels = {'ok': title + ' API response status', **FIELDS[source]}
    for field, label in labels.items():
        item_key = key(source, field)
        item = {
            'uuid': uid(item_key), 'name': 'StackRox: ' + label, 'key': item_key, 'type': 'DEPENDENT',
            'value_type': 'UNSIGNED', 'history': '30d', 'trends': '90d',
            'master_item': {'key': master},
            'preprocessing': [{'type': 'JSONPATH', 'parameters': ['$.' + field],
                               'error_handler': 'DISCARD_VALUE'}],
            'description': 'Check the reporting response status and sample time before interpreting this value.',
        }
        if field in ('ok', 'state'):
            item.update(valuemap={'name': EVIDENCE_MAP if field == 'ok' else SENSOR_MAP}, trends='0')
        if field in ('contact', 'oldest'):
            item.update(units='unixtime', trends='0')
        yield item


def triggers(template):
    def ref(source):
        return f'/{template}/{key(source)}'

    def read(source, field, sample):
        return f'max(jsonpath({ref(source)},#{sample},"$.{field}"))'

    def recent(source, window):
        return f'nodata({ref(source)},{window}s,"strict")=0'

    def two(source, check):
        window = SOURCES[source][2]
        path = ref(source)
        return (f'{recent(source, window)} and count({path},{window}s)>=2 and '
                + ' and '.join(f'({check(index)})' for index in (1, 2)))

    def valid(source, sample):
        return f'{read(source, "ok", sample)}=1'

    def trigger(source, name, problem, recovery, priority, page, dependency=None):
        result = {
            'uuid': uid(PREFIX + name), 'name': 'StackRox: ' + name, 'priority': priority,
            'expression': problem, 'recovery_mode': 'RECOVERY_EXPRESSION',
            'recovery_expression': recovery, 'type': 'SINGLE', 'url': CONSOLE + page,
            'url_name': 'Investigate in StackRox',
            'tags': [{'tag': 'scope', 'value': 'security-operations'},
                     {'tag': 'component', 'value': 'stackrox'}, {'tag': 'signal', 'value': source}],
        }
        if dependency:
            result['dependencies'] = [{'name': dependency['name'], 'expression': dependency['expression'],
                                       'recovery_expression': dependency['recovery_expression']}]
        return result

    api_problems = {}
    for source, (label, _, window) in SOURCES.items():
        problem = trigger(source, label + ' reporting unavailable',
                          f'not ({recent(source, window)}) or ({two(source, lambda n: read(source, "ok", n) + "=0")})',
                          two(source, lambda n: valid(source, n)), 'WARNING', 'system-health')
        api_problems[source] = problem
        yield problem

    def evaluate(source, condition):
        return two(source, lambda n: valid(source, n) + ' and ' + condition(n))

    def sensor_current(n):
        return (f'{read("sensor", "state", n)}=4 and '
                f'now()-{read("sensor", "contact", n)}<{MAX_CONTACT_AGE}')

    sensor = trigger('sensor', 'Sensor unhealthy or contact stale',
                     evaluate('sensor', lambda n: f'not ({sensor_current(n)})'),
                     evaluate('sensor', lambda n: f'{read("sensor", "state", n)}=4')
                     + ' and ' + sensor_current(1), 'HIGH', 'clusters-pf', api_problems['sensor'])
    yield sensor

    sensor_fresh = (f'{recent("sensor", SOURCES["sensor"][2])} and {valid("sensor", 1)}'
                    f' and {sensor_current(1)}')
    definitions = f'/{template}/stackrox.definitions.timestamp'
    definitions_fresh = (f'nodata({definitions},150s,"strict")=0 and last({definitions})>0'
                         f' and last({definitions})<=now() and now()-last({definitions})<86400')

    def findings(source, name, fields, priority, page, recovery_gate):
        def count(n):
            return '(' + '+'.join(read(source, field, n) for field in fields) + ')'

        return trigger(source, name, evaluate(source, lambda n: count(n) + '>0'),
                       evaluate(source, lambda n: count(n) + '=0') + ' and ' + recovery_gate,
                       priority, page, api_problems[source])

    scan_complete = evaluate('vulnerability', lambda n: read('vulnerability', 'scanComplete', n) + '=1')
    yield findings('vulnerability', 'Fixable critical workload CVEs active', ('criticalFixable',),
                   'HIGH', 'vulnerabilities/user-workloads',
                   f'{scan_complete} and {definitions_fresh} and {sensor_fresh}')
    yield findings('violation', 'Critical deploy violations active', ('deployCritical',),
                   'HIGH', 'violations', sensor_fresh)
    yield findings('violation', 'High or critical runtime violations active',
                   ('runtimeHigh', 'runtimeCritical'), 'HIGH', 'violations', sensor_fresh)
    yield trigger('vulnerability', 'Image scan coverage incomplete or stale',
                  evaluate('vulnerability', lambda n: read('vulnerability', 'scanComplete', n) + '=0'),
                  f'{scan_complete} and {sensor_fresh}', 'WARNING', 'vulnerabilities/all-images',
                  api_problems['vulnerability'])
