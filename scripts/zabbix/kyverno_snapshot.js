// Cumulative values for this scrape only. JS preprocessing has no prior sample.
var rows = JSON.parse(value), seen = Object.create(null), families = Object.create(null);
var outcomes = {pass: 0, fail: 0, warn: 0, error: 0, skip: 0};
var result = {requests: 0, denied: 0, started: 0, interval: 'unknown'};
var admission = 'kyverno_admission_review_duration_seconds';
var evaluation = 'kyverno_validating_policy_execution_duration_seconds';
var reportCircuit = 'admission reports';
function key(labels) {
    return JSON.stringify(Object.keys(labels).sort().map(function (k) { return [k, labels[k]]; }));
}
function sum(a, b) {
    var total = a + b;
    if (!isFinite(total) || total > 9007199254740991) throw 'Metric total exceeds safe precision';
    return total;
}
for (var i = 0; i < rows.length; i++) {
    var row = rows[i], name = row.name, labels = row.labels || {}, id = key(labels);
    var n = Number(row.value), series = name + id;
    if (seen[series]) throw 'Duplicate Kyverno series';
    seen[series] = true;
    if (!isFinite(n) || n < 0 || n > 9007199254740991 ||
        (/_total$|_count$/.test(name) && Math.floor(n) !== n)) throw 'Invalid Kyverno metric value';
    if (!families[name]) families[name] = {count: 0, total: 0, series: Object.create(null)};
    var family = families[name];
    family.count++;
    family.total = sum(family.total, n);
    family.series[id] = n;
    if (name === 'kyverno_info') {
        if (n !== 1 || !/^v?1\.20\.0$/.test(labels.version)) throw 'Unexpected Kyverno version';
    } else if (name === 'kyverno_admission_requests_total') {
        if (labels.request_allowed !== 'true' && labels.request_allowed !== 'false') throw 'Unknown admission decision';
        result.requests = sum(result.requests, n);
        if (labels.request_allowed === 'false') result.denied = sum(result.denied, n);
    } else if (name === 'kyverno_validating_policy_results_total') {
        if (!Object.prototype.hasOwnProperty.call(outcomes, labels.result)) throw 'Unknown validating policy outcome';
        outcomes[labels.result] = sum(outcomes[labels.result], n);
    } else if (name === 'kyverno_breaker_total' || name === 'kyverno_breaker_drops_total') {
        if (!labels.circuit_name) throw 'Missing breaker circuit name';
        if (labels.circuit_name === reportCircuit) {
            var field = name === 'kyverno_breaker_total' ? 'report_checks' : 'report_drops';
            if (result[field] !== undefined) throw 'Ambiguous admission report circuit';
            result[field] = n;
        }
    }
}
function exactlyOne(name) {
    if (!families[name] || families[name].count !== 1) throw 'Missing or ambiguous identity metric';
    return families[name].total;
}
function mean(name) {
    var s = families[name + '_sum'], c = families[name + '_count'];
    if (!s || !c || s.count !== c.count || c.total <= 0) throw 'Incomplete histogram summary';
    for (var series in s.series) {
        if (c.series[series] === undefined || (c.series[series] === 0 && s.series[series] !== 0)) {
            throw 'Histogram summary series do not match';
        }
    }
    return s.total / c.total;
}
exactlyOne('kyverno_info');
result.started = exactlyOne('process_start_time_seconds');
if (result.started < Number('{#CREATED}') || result.started > Date.now() / 1000 + 30) {
    throw 'Process start does not match the Pod lifetime';
}
if (!families.kyverno_admission_requests_total || !families.kyverno_validating_policy_results_total) {
    throw 'Missing required Kyverno counter family';
}
result.admission_mean = mean(admission);
result.evaluation_mean = mean(evaluation);
result.outcomes = outcomes;
result.events_dropped = families.kyverno_events_dropped_total ? families.kyverno_events_dropped_total.total : -1;
if (result.report_drops !== undefined && (result.report_checks === undefined || result.report_drops > result.report_checks)) {
    throw 'Invalid admission report drop counter';
}
if (result.report_checks === undefined) result.report_checks = -1;
if (result.report_drops === undefined) result.report_drops = -1;
return JSON.stringify(result);
