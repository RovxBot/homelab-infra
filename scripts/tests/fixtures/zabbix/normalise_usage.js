// Zabbix 8.0 native JavaScript preprocessing (ES5 / Duktape).
// Input exists only in preprocessing memory; output contains no Pod specs,
// labels, annotations, environment, commands, volume or Secret references.
var s = JSON.parse(value), now = Date.now() / 1000, maxAge = 90;
if (!isFinite(s.started) || !isFinite(s.finished) || s.finished < s.started ||
        s.finished - s.started > 20 || now - s.finished > 30 || s.finished > now + 5) {
    throw 'Invalid or stale snapshot';
}
function list(key, kind) {
    var x = s[key];
    if (!x || x.kind !== kind || !Array.isArray(x.items) ||
            (x.metadata && x.metadata.continue) || x.items.length > 500) {
        throw 'Incomplete or oversized ' + key;
    }
    return x.items;
}
function name(x) {
    if (typeof x !== 'string' || !/^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,252}$/.test(x)) {
        throw 'Invalid identity';
    }
    return x;
}
function quantity(x) {
    var m = String(x).match(/^([+]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+))([eE][+-]?[0-9]+|[numkKMGTPE]|[KMGTPE]i)?$/), n;
    if (!m) { throw 'Invalid quantity'; }
    var scale = {n:1e-9, u:1e-6, m:1e-3, k:1e3, K:1e3, M:1e6, G:1e9,
        T:1e12, P:1e15, E:1e18, Ki:1024, Mi:1048576, Gi:1073741824,
        Ti:1099511627776, Pi:1125899906842624, Ei:1152921504606846976};
    n = Number(m[1]) * (!m[2] ? 1 : /^[eE][+-]?[0-9]+$/.test(m[2]) ?
        Math.pow(10, Number(m[2].substr(1))) : scale[m[2]]);
    if (!isFinite(n) || n < 0 || n > 9007199254740991) { throw 'Quantity out of range'; }
    return n;
}
function stamp(m, born) {
    if (!m) { return null; }
    var t = Date.parse(m.timestamp) / 1000,
        w = String(m.window).match(/^([0-9]+(?:\.[0-9]+)?)s$/);
    if (!w || !isFinite(t) || !isFinite(born) || t > now + 5 || now - t > maxAge ||
            Number(w[1]) <= 0 || Number(w[1]) > maxAge || t - Number(w[1]) < born) { return null; }
    return {sample: Math.floor(t), window: Number(w[1])};
}
function owner(m) {
    var refs = m.ownerReferences || [], found = null;
    refs.forEach(function(r) {
        if (r.controller === true) {
            if (found) { throw 'Ambiguous controller'; }
            found = {kind: name(r.kind), name: name(r.name), uid: name(r.uid)};
        }
    });
    return found;
}
function index(xs, ns) {
    var result = {};
    xs.forEach(function(x) {
        var k = (ns ? name(x.metadata.namespace) + '/' : '') + name(x.metadata.name);
        if (result[k]) { throw 'Duplicate identity'; }
        result[k] = x;
    });
    return result;
}
function row(id, label, namespace) {
    return {id:id, name:label, namespace:namespace || '-', expected:0, available:0, complete:1, cpu:0, memory:0};
}
function add(target, child) {
    target.expected += child.expected;
    target.available += child.available;
    target.complete = target.complete && child.complete ? 1 : 0;
    if (child.complete) { target.cpu += child.cpu; target.memory += child.memory; }
}
function finish(r) {
    if (!r.complete) { delete r.cpu; delete r.memory; }
    return r;
}
var nodes = list('nodes', 'NodeList'), pods = list('pods', 'PodList'),
    rs = index(list('replicasets', 'ReplicaSetList'), true), jobs = index(list('jobs', 'JobList'), true),
    nm = index(list('nodeMetrics', 'NodeMetricsList'), false),
    pm = index(list('podMetrics', 'PodMetricsList'), true),
    out = {observed:s.finished, node:[], pod:[], container:[], namespace:[], workload:[], unresolved:0},
    namespaces = {}, workloads = {}, nodeTotal = row('nodes', 'All nodes'),
    containerTotal = row('containers', 'All active containers');
if (!nodes.length) { throw 'Node inventory unavailable'; }
nodes.forEach(function(n) {
    var meta = n.metadata, r = row(name(meta.uid), name(meta.name)), metric = nm[meta.name],
        t = stamp(metric, Date.parse(meta.creationTimestamp) / 1000);
    r.expected = 1;
    try {
        r.capacity_cpu = quantity(n.status.capacity.cpu);
        r.allocatable_cpu = quantity(n.status.allocatable.cpu);
        r.capacity_memory = quantity(n.status.capacity.memory);
        r.allocatable_memory = quantity(n.status.allocatable.memory);
        if (!t || !r.capacity_cpu || !r.capacity_memory) { throw 'Missing metrics'; }
        r.cpu = quantity(metric.usage.cpu); r.memory = quantity(metric.usage.memory);
        r.cpu_percent = 100 * r.cpu / r.capacity_cpu;
        r.memory_percent = 100 * r.memory / r.capacity_memory;
        r.sample = t.sample; r.window = t.window; r.available = 1;
    } catch (e) { r.complete = 0; }
    add(nodeTotal, r); out.node.push(finish(r));
});
pods.forEach(function(p) {
    var meta = p.metadata, ns = name(meta.namespace), podName = name(meta.name),
        uid = name(meta.uid), status = p.status || {}, spec = p.spec || {},
        pod = row(uid, ns + '/' + podName, ns), metric = pm[ns + '/' + podName],
        t = stamp(metric, Date.parse(meta.creationTimestamp) / 1000),
        controller = owner(meta), attributed = true, wl, identity, states = {}, expected = {};
    if (!namespaces[ns]) { namespaces[ns] = row(ns, ns, ns); }
    if (status.phase === 'Succeeded' || status.phase === 'Failed') { return; }
    if (controller && (controller.kind === 'ReplicaSet' || controller.kind === 'Job')) {
        var parent = (controller.kind === 'ReplicaSet' ? rs : jobs)[ns + '/' + controller.name];
        if (parent && parent.metadata.uid === controller.uid) {
            controller = owner(parent.metadata) || controller;
        } else { attributed = false; out.unresolved++; }
    }
    // Logical workload names survive rollouts; bare Pods use UID to avoid name reuse.
    identity = controller ? controller.kind + '/' + controller.name : 'Pod/' + uid;
    wl = ns + '/' + identity;
    if (!workloads[wl]) { workloads[wl] = row(wl, wl, ns); }
    (status.containerStatuses || []).forEach(function(c) { states[name(c.name)] = c; });
    (spec.containers || []).forEach(function(c) {
        var state = states[name(c.name)];
        if (!state || !state.state || !state.state.terminated) { expected[c.name] = state || {}; }
    });
    // Include running init sidecars, init work and ephemeral containers. Exclude
    // completed init containers and terminated application containers.
    (status.initContainerStatuses || []).concat(status.ephemeralContainerStatuses || []).forEach(function(c) {
        if (c.state && c.state.running) { expected[name(c.name)] = c; }
    });
    var containerMetrics = {};
    if (metric && Array.isArray(metric.containers)) {
        metric.containers.forEach(function(c) {
            if (containerMetrics[c.name]) { throw 'Duplicate container metrics'; }
            containerMetrics[name(c.name)] = c;
        });
    }
    Object.keys(expected).forEach(function(c) {
        var r = row(uid + '/' + c, ns + '/' + podName + '/' + c, ns), state = expected[c],
            cm = containerMetrics[c], started = Date.parse(((state.state || {}).running || {}).startedAt) / 1000;
        r.expected = 1;
        try {
            if (!t || !isFinite(started) || t.sample - t.window < started || !cm) { throw 'Missing metrics'; }
            r.cpu = quantity(cm.usage.cpu); r.memory = quantity(cm.usage.memory);
            r.sample = t.sample; r.window = t.window; r.available = 1;
        } catch (e) { r.complete = 0; }
        add(pod, r); out.container.push(finish(r));
    });
    // A Pending Pod without a populated spec/status cannot prove zero consumption.
    if (!pod.expected && status.phase !== 'Running') { pod.complete = 0; }
    if (pod.complete && t) { pod.sample = t.sample; pod.window = t.window; }
    add(namespaces[ns], pod); add(containerTotal, pod);
    if (!attributed) { workloads[wl].complete = 0; }
    add(workloads[wl], pod); out.pod.push(finish(pod));
});
Object.keys(namespaces).sort().forEach(function(k) { out.namespace.push(finish(namespaces[k])); });
Object.keys(workloads).sort().forEach(function(k) { out.workload.push(finish(workloads[k])); });
out.cluster = [finish(nodeTotal), finish(containerTotal)];
out.missing_nodes = nodeTotal.expected - nodeTotal.available;
out.missing_containers = containerTotal.expected - containerTotal.available;
out.nodes = nodes.length;
return JSON.stringify(out);
