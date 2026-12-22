// Zabbix JavaScript preprocessing. Only numeric values and discovery identities
// leave this step. Inventory and both raw Metrics API bodies have no history.
var now = Date.now() / 1000;
var maxAge = 90;
var expectedNodes = 8;
function dictionary() { return Object.create(null); }
function identity(value) {
    if (typeof value !== 'string' || !/^[A-Za-z0-9][A-Za-z0-9_.-]{0,252}$/.test(value)) {
        throw 'Invalid inventory identity';
    }
    return value;
}
function unique(target, key, value) {
    if (key in target) { throw 'Duplicate inventory or metrics identity'; }
    target[key] = value;
}
function quantity(value, memory) {
    var parts = typeof value === 'string' &&
        /^([+]?(?:\d+(?:\.\d*)?|\.\d+))([eE][+-]?\d+|[numkMGTPE]|[KMGTPE]i)?$/.exec(value);
    if (!parts || parts[0] !== value) { throw 'Invalid Kubernetes quantity'; }
    var scale = {n:1e-9, u:1e-6, m:1e-3, k:1e3, M:1e6, G:1e9, T:1e12, P:1e15, E:1e18,
        Ki:1024, Mi:1048576, Gi:1073741824, Ti:1099511627776, Pi:1125899906842624, Ei:1152921504606846976};
    var suffix = parts[2];
    var base = Number(parts[1]);
    var number = base * (!suffix ? 1 : suffix.length > 1 && /^[eE]/.test(suffix) ?
        Math.pow(10, Number(suffix.slice(1))) : scale[suffix]);
    if (!isFinite(number) || number > 9007199254740991 ||
            (number === 0 && /[1-9]/.test(parts[1])) || (memory && Math.floor(number) !== number)) {
        throw 'Kubernetes quantity out of range';
    }
    return number;
}
function startOfWindow(metric, born) {
    var stamp = typeof metric.timestamp === 'string' &&
        /^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.(\d{1,9}))?Z$/.exec(metric.timestamp);
    if (!stamp || stamp[0] !== metric.timestamp) { throw 'Invalid source timestamp'; }
    var whole = new Date(stamp[1] + 'Z');
    if (!isFinite(whole.getTime()) || whole.toISOString().slice(0, 19) !== stamp[1]) {
        throw 'Invalid source timestamp';
    }
    var time = whole.getTime() / 1000 + (stamp[2] ? Number('0.' + stamp[2]) : 0);
    // Kubernetes serializes windows as Go durations.
    var duration = typeof metric.window === 'string' &&
        /^(?:(\d+)m)?(?:(\d+(?:\.\d+)?)(ms|us|µs|μs|ns|s))?$/.exec(metric.window);
    var unit = {s:1, ms:1e-3, us:1e-6, 'µs':1e-6, 'μs':1e-6, ns:1e-9};
    var seconds = duration && duration[0] === metric.window ?
        Number(duration[1] || 0) * 60 + (duration[2] ? Number(duration[2]) * unit[duration[3]] : 0) : 0;
    if (!seconds || seconds > maxAge || time > now + 5 || time < now - maxAge ||
            !(born > 0) || time - seconds < born) {
        throw 'Unusable sample interval';
    }
    return time - seconds;
}
function metricList(body, kind, namespaced) {
    try {
        var list = JSON.parse(body);
        if (list.apiVersion !== 'metrics.k8s.io/v1beta1' || list.kind !== kind ||
                (list.metadata && list.metadata.continue) || !Array.isArray(list.items) ||
                list.items.length > 1000) { return null; }
        var result = dictionary();
        list.items.forEach(function (metric) {
            var meta = metric.metadata;
            var key = (namespaced ? identity(meta.namespace) + '/' : '') + identity(meta.name);
            unique(result, key, metric);
        });
        return result;
    } catch (error) {
        return null;
    }
}
function parseInventory(body) {
    var inventory = dictionary();
    body.split('\n').forEach(function (line) {
        if (!line) { return; }
        var sample = /^(kube_[a-z_]+)\{(.*)\} ([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)$/.exec(line);
        if (!sample) { throw 'Invalid inventory sample'; }
        var labels = dictionary();
        var pattern = /([a-zA-Z_][a-zA-Z_0-9]*)="((?:[^"\\]|\\.)*)"(?:,|$)/g;
        var label;
        var offset = 0;
        while ((label = pattern.exec(sample[2])) !== null) {
            if (label.index !== offset) { throw 'Invalid inventory labels'; }
            unique(labels, label[1], label[2]);
            offset = pattern.lastIndex;
        }
        if (offset !== sample[2].length) { throw 'Invalid inventory labels'; }
        if (!inventory[sample[1]]) { inventory[sample[1]] = []; }
        inventory[sample[1]].push({labels: labels, value: Number(sample[3])});
    });
    return inventory;
}
function row() { return {expected:0, available:0, cpu:0, memory:0}; }
function add(target, sample) {
    target.expected++;
    if (sample) {
        target.available++;
        target.cpu += sample.cpu;
        target.memory += sample.memory;
    }
}
function finish(row, cpu, memory, complete) {
    row.complete = complete && row.expected > 0 && row.expected === row.available ? 1 : 0;
    if (!row.complete) {
        delete row.cpu;
        delete row.memory;
    } else if (cpu > 0 && memory > 0) {
        row.cpu_percent = 100 * row.cpu / cpu;
        row.memory_percent = 100 * row.memory / memory;
    }
    return row;
}
function usage(resource) {
    return {cpu: quantity(resource.cpu, false), memory: quantity(resource.memory, true)};
}

var parts = /^--nodes--\n([\s\S]*?)\n--pods--\n([\s\S]*?)\n--inventory--\n([\s\S]*)$/.exec(value);
if (!parts || value.length > 1600000) { throw 'Invalid Kubernetes utilisation snapshot'; }
var nodeMetrics = metricList(parts[1], 'NodeMetricsList', false);
var podMetrics = metricList(parts[2], 'PodMetricsList', true);
var inventory = parseInventory(parts[3]);
function each(metric, fn) { (inventory['kube_' + metric] || []).forEach(fn); }

var nodes = dictionary(), namespaces = dictionary(), pods = dictionary();
each('node_info', function (s) { unique(nodes, identity(s.labels.node), {capacity:dictionary()}); });
each('node_created', function (s) {
    var node = nodes[s.labels.node];
    if (node) { unique(node, 'born', s.value); }
});
each('node_status_allocatable', function (s) {
    var labels = s.labels, node = nodes[labels.node];
    if (node && ((labels.resource === 'cpu' && labels.unit === 'core') ||
            (labels.resource === 'memory' && labels.unit === 'byte'))) {
        unique(node.capacity, labels.resource, s.value);
    }
});
each('namespace_created', function (s) { unique(namespaces, identity(s.labels.namespace), row()); });
each('pod_info', function (s) {
    var labels = s.labels, key = identity(labels.namespace) + '/' + identity(labels.pod);
    unique(pods, key, {namespace:labels.namespace, uid:identity(labels.uid),
        scheduled:!!labels.node, running:dictionary(), started:dictionary()});
});
if (!Object.keys(nodes).length || !Object.keys(namespaces).length || !Object.keys(pods).length) {
    throw 'Required state inventory unavailable';
}
function podFor(labels) {
    var pod = pods[labels.namespace + '/' + labels.pod];
    return pod && pod.uid === labels.uid ? pod : null;
}
each('pod_created', function (s) {
    var pod = podFor(s.labels);
    if (pod) { unique(pod, 'born', s.value); }
});
each('pod_status_phase', function (s) {
    var pod = podFor(s.labels);
    if (pod && s.value === 1) { unique(pod, 'phase', s.labels.phase); }
});
['pod_container_', 'pod_init_container_'].forEach(function (prefix) {
    each(prefix + 'status_running', function (s) {
        var pod = podFor(s.labels);
        if (pod && s.value === 1) { unique(pod.running, identity(s.labels.container), true); }
    });
    each(prefix + 'state_started', function (s) {
        var pod = podFor(s.labels);
        if (pod) { unique(pod.started, identity(s.labels.container), s.value); }
    });
});
function recordOwner(target, labels) {
    target.seen = true;
    if (labels.owner_is_controller === 'true') {
        unique(target, 'owner', identity(labels.owner_kind) + '/' + identity(labels.owner_name));
    }
}
each('pod_owner', function (s) {
    var pod = podFor(s.labels);
    if (pod && s.value === 1) { recordOwner(pod, s.labels); }
});
var parents = dictionary();
[['replicaset', 'replicaset', 'ReplicaSet'], ['job', 'job_name', 'Job']].forEach(function (type) {
    each(type[0] + '_owner', function (s) {
        if (s.value !== 1) { return; }
        var labels = s.labels;
        var id = identity(labels.namespace) + '/' + type[2] + '/' + identity(labels[type[1]]);
        if (!parents[id]) { parents[id] = {}; }
        recordOwner(parents[id], labels);
    });
});

var out = {node:dictionary(), namespace:namespaces, workload:dictionary()};
var cluster = row(), cpu = 0, memory = 0, usableCapacity = true;
Object.keys(nodes).forEach(function (name) {
    var node = nodes[name], capacity = node.capacity, metrics = null;
    try {
        var metric = nodeMetrics[name];
        startOfWindow(metric, node.born);
        metrics = usage(metric.usage);
    } catch (error) {
        // One bad node leaves the other node samples available.
    }
    var result = row();
    add(cluster, metrics);
    add(result, metrics);
    if (!(capacity.cpu > 0 && capacity.memory > 0 && isFinite(capacity.cpu) && isFinite(capacity.memory))) {
        usableCapacity = false;
    } else {
        cpu += capacity.cpu;
        memory += capacity.memory;
    }
    out.node[name] = finish(result, capacity.cpu, capacity.memory, true);
});
var unexpectedNodes = nodeMetrics ? Object.keys(nodeMetrics).filter(function (name) {
    return !nodes[name];
}).length : 0;
var completeNodeInventory = cluster.expected === expectedNodes && !unexpectedNodes;
usableCapacity = usableCapacity && completeNodeInventory;
if (!usableCapacity) { cpu = memory = 0; }
out.cluster = finish(cluster, cpu, memory, completeNodeInventory);

function podUsage(pod, metric) {
    var window = startOfWindow(metric, pod.born);
    var expected = Object.keys(pod.running).length;
    if (!Array.isArray(metric.containers) || !expected || metric.containers.length !== expected) {
        throw 'Incomplete container coverage';
    }
    var seen = dictionary(), result = {cpu:0, memory:0};
    metric.containers.forEach(function (container) {
        var name = identity(container.name);
        if (!pod.running[name] || !(pod.started[name] > 0) || window < pod.started[name]) {
            throw 'Container inventory differs from source window';
        }
        unique(seen, name, true);
        var sample = usage(container.usage);
        result.cpu += sample.cpu;
        result.memory += sample.memory;
    });
    return result;
}
var badNamespaces = dictionary(), badWorkloadNamespaces = dictionary(), podCoverage = row();
var unmatchedPods = 0, unattributedPods = 0;
Object.keys(podMetrics || {}).forEach(function (key) {
    if (!pods[key]) {
        badNamespaces[key.split('/')[0]] = true;
        unmatchedPods++;
    }
});
Object.keys(pods).forEach(function (key) {
    var pod = pods[key], sample = null;
    if (pod.phase === 'Succeeded' || pod.phase === 'Failed' ||
            (pod.phase === 'Pending' && !pod.scheduled)) { return; }
    if (!namespaces[pod.namespace]) { throw 'Missing Pod namespace inventory'; }
    if (pod.phase === 'Running' || pod.phase === 'Pending') {
        try { sample = podUsage(pod, podMetrics[key]); } catch (error) {
            // Coverage counts the expected Pod even if its metrics cannot be used.
        }
    }
    add(podCoverage, sample);
    add(namespaces[pod.namespace], sample);

    var owner = pod.owner || 'Pod/' + pod.uid;
    var parent = parents[pod.namespace + '/' + owner];
    if (!pod.seen || (/^(ReplicaSet|Job)\//.test(owner) && !parent)) {
        badWorkloadNamespaces[pod.namespace] = true;
        unattributedPods++;
        return;
    }
    var workload = pod.namespace + '/' + (parent && parent.owner || owner);
    if (!out.workload[workload]) { out.workload[workload] = row(); }
    add(out.workload[workload], sample);
});
Object.keys(namespaces).forEach(function (namespace) {
    finish(namespaces[namespace], cpu, memory, !!podMetrics && !badNamespaces[namespace]);
});
Object.keys(out.workload).forEach(function (id) {
    var namespace = id.split('/')[0];
    finish(out.workload[id], cpu, memory, !!podMetrics && !badNamespaces[namespace] && !badWorkloadNamespaces[namespace]);
});
out.nodeDiscovery = Object.keys(out.node).sort().map(function (id) { return {id:id}; });
out.workloadDiscovery = Object.keys(out.workload).sort().map(function (id) { return {id:id}; });
out.nodeMissing = cluster.expected - cluster.available;
out.podMissing = podCoverage.expected - podCoverage.available;
out.unmatchedPods = unmatchedPods;
out.unattributedPods = unattributedPods;
out.healthy = out.cluster.complete && usableCapacity && podMetrics &&
    podCoverage.expected && !out.podMissing && !unmatchedPods && !unattributedPods ? 1 : 0;
return JSON.stringify(out);
