// Cumulative observations ONLY. A DNS response code is not by itself
// an outage; in particular NXDOMAIN is expected for unmapped private names.
var rows = JSON.parse(value), families = Object.create(null), seen = Object.create(null);
var responses = {NOERROR: 0, NXDOMAIN: 0, SERVFAIL: 0, REFUSED: 0, other: 0};
var result = {started: 0, requests: 0, udp: 0, tcp: 0, responses: responses,
    forward_count: 0, forward_mean: -1, forward_failures: -1, interval: 'unknown'};
var stem = 'coredns_proxy_request_duration_seconds';
function key(labels) {
    return JSON.stringify(Object.keys(labels).sort().map(function (k) { return [k, labels[k]]; }));
}
function add(a, b) {
    var n = a + b;
    if (!isFinite(n) || n > 9007199254740991) throw 'Metric exceeds safe precision';
    return n;
}
for (var i = 0; i < rows.length; i++) {
    var row = rows[i], name = row.name, l = row.labels || {}, n = Number(row.value), id = key(l);
    if (seen[name + id]) throw 'Duplicate CoreDNS series';
    seen[name + id] = true;
    if (!isFinite(n) || n < 0 || n > 9007199254740991 ||
        (/_total$|_count$/.test(name) && Math.floor(n) !== n)) throw 'Invalid CoreDNS sample';
    if (!families[name]) families[name] = {count: 0, total: 0, series: Object.create(null)};
    var f = families[name];
    f.count++; f.total = add(f.total, n); f.series[id] = n;
    if (name === 'coredns_build_info' && (l.version !== '1.15.0' || n !== 1))
        throw 'Unexpected CoreDNS build';
    if (name === 'coredns_dns_requests_total') {
        if (l.proto !== 'udp' && l.proto !== 'tcp') throw 'Unexpected DNS transport';
        result.requests = add(result.requests, n);
        result[l.proto] = add(result[l.proto], n);
    }
    if (name === 'coredns_dns_responses_total') {
        if (!l.rcode) throw 'Missing DNS response code';
        var code = Object.prototype.hasOwnProperty.call(responses, l.rcode) ? l.rcode : 'other';
        responses[code] = add(responses[code], n);
    }
    if (name.indexOf(stem) === 0 || name === 'coredns_proxy_healthcheck_failures_total') {
        if (l.proxy_name !== 'forward' || l.to !== '10.96.0.10:53')
            throw 'Unexpected DNS forward target';
    }
}
function singleton(name) {
    if (!families[name] || families[name].count !== 1 || !Object.prototype.hasOwnProperty.call(families[name].series, '[]'))
        throw 'Missing or ambiguous singleton ' + name;
    return families[name].total;
}
if (!families.coredns_build_info || families.coredns_build_info.count !== 1)
    throw 'Missing or ambiguous CoreDNS build';
result.started = singleton('process_start_time_seconds');
if (result.started <= 0 || result.started > Date.now() / 1000 + 30)
    throw 'Invalid process start';
result.broken = singleton('coredns_forward_healthcheck_broken_total');
result.rejects = singleton('coredns_forward_max_concurrent_rejects_total');
result.panics = singleton('coredns_panics_total');
// Request/response and histogram families may not exist before first use.
// Mark absent telemetry explicitly instead of reporting fabricated zero.
if (!families.coredns_dns_requests_total) result.requests = result.udp = result.tcp = -1;
if (!families.coredns_dns_responses_total)
    Object.keys(responses).forEach(function (code) { responses[code] = -1; });
var sums = families[stem + '_sum'], counts = families[stem + '_count'];
if (!!sums !== !!counts) throw 'Incomplete forward histogram';
if (sums) {
    if (sums.count !== counts.count || Object.keys(sums.series).some(function (id) {
        return !Object.prototype.hasOwnProperty.call(counts.series, id) ||
            (counts.series[id] === 0 && sums.series[id] !== 0);
    })) throw 'Mismatched forward histogram series';
    result.forward_count = counts.total;
    if (counts.total) result.forward_mean = sums.total / counts.total;
} else result.forward_count = -1;
if (families.coredns_proxy_healthcheck_failures_total)
    result.forward_failures = families.coredns_proxy_healthcheck_failures_total.total;
return JSON.stringify(result);
