// Only Ready, nonterminating Pods of the internal-dns Deployment and
// exact Service EndpointSlices may become HTTP targets. No dynamic ports/URLs.
var rows = JSON.parse(value), sets = Object.create(null), pods = Object.create(null);
var ready = Object.create(null), created = Object.create(null), deleting = Object.create(null);
var deployment = Object.create(null), slices = Object.create(null), info = Object.create(null);
var ports = Object.create(null), endpoints = [], candidates = Object.create(null);
var selected = Object.create(null), nodes = Object.create(null), ips = Object.create(null), targets = [];
var dns = /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/;
var uid = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/;
var podIP = /^10\.245(?:\.(?:0|[1-9][0-9]{0,2})){2}$/;
function put(map, key, data) {
    if (!key || Object.prototype.hasOwnProperty.call(map, key)) throw 'Missing or duplicate inventory identity';
    map[key] = data;
}
function integer(row) {
    var n = Number(row.value);
    if (!isFinite(n) || n < 0 || Math.floor(n) !== n || n > 9007199254740991) throw 'Invalid inventory value';
    return n;
}
function one(row) {
    if (integer(row) !== 1) throw 'Invalid inventory info gauge';
}
function validIP(ip) {
    return typeof ip === 'string' && podIP.test(ip) &&
        !ip.split('.').some(function (part) { return Number(part) > 255; });
}
for (var i = 0; i < rows.length; i++) {
    var row = rows[i], l = row.labels || {};
    if (l.namespace !== 'internal-dns') continue;
    if (l.deployment === 'internal-dns') put(deployment, row.name, integer(row));
    if (row.name === 'kube_replicaset_owner' && l.owner_kind === 'Deployment' &&
        l.owner_name === 'internal-dns' && l.owner_is_controller === 'true') {
        one(row); put(sets, l.replicaset, true);
    }
    if (row.name === 'kube_pod_info' && l.created_by_kind === 'ReplicaSet') {
        one(row); put(pods, l.uid, l);
    }
    if (row.name === 'kube_pod_status_ready' && l.condition === 'true') put(ready, l.uid, integer(row));
    if (row.name === 'kube_pod_created') put(created, l.uid, integer(row));
    if (row.name === 'kube_pod_deletion_timestamp') put(deleting, l.uid, integer(row));
    if (row.name === 'kube_endpointslice_labels' && l.label_kubernetes_io_service_name === 'internal-dns') {
        one(row); put(slices, l.endpointslice, true);
    }
    if (row.name === 'kube_endpointslice_info') {
        one(row); put(info, l.endpointslice, l.addresstype);
    }
    if (row.name === 'kube_endpointslice_ports') {
        one(row);
        if (!ports[l.endpointslice]) ports[l.endpointslice] = Object.create(null);
        put(ports[l.endpointslice], l.port_name, l.port_protocol + ':' + l.port_number);
    }
    if (row.name === 'kube_endpointslice_endpoints') {
        one(row); endpoints.push(l);
    }
}
var desired = deployment.kube_deployment_spec_replicas;
var reported = deployment.kube_deployment_status_replicas_ready;
if (desired === undefined || reported === undefined) throw 'Missing DNS deployment gauges';
if (desired > 4 || reported > 4 || Object.keys(slices).length > 4) throw 'DNS discovery exceeds reviewed bound';
for (var id in pods) {
    var p = pods[id];
    if (!sets[p.created_by_name]) continue;
    if (!uid.test(id) || typeof p.pod !== 'string' || !dns.test(p.pod) || !created[id] ||
        (ready[id] !== 0 && ready[id] !== 1)) throw 'Incomplete DNS Pod state';
    if (ready[id] === 0 || deleting[id]) continue;
    if (p.host_network !== 'false' || p.pod_ip === p.host_ip || !validIP(p.pod_ip) ||
        typeof p.node !== 'string' || !dns.test(p.node)) throw 'Invalid DNS Pod address or node';
    put(candidates, p.pod, {uid: id, pod: p.pod, ip: p.pod_ip, created: created[id], node: p.node});
    put(ips, p.pod_ip, true);
}
var topology = 1, endpointCount = 0;
for (var slice in slices) {
    var port = ports[slice] || {};
    if (info[slice] !== 'IPv4' || port.metrics !== 'TCP:9153' ||
        port['dns-udp'] !== 'UDP:53' || port['dns-tcp'] !== 'TCP:53' ||
        Object.keys(port).length !== 3) topology = 0;
}
for (var j = 0; j < endpoints.length; j++) {
    var e = endpoints[j];
    if (!slices[e.endpointslice] || e.ready !== 'true' || e.terminating === 'true') continue;
    endpointCount++;
    if (endpointCount > 4) throw 'Too many ready DNS endpoints';
    var target = candidates[e.targetref_name], epPorts = ports[e.endpointslice] || {};
    if (e.serving !== 'true' || e.terminating !== 'false' || e.targetref_kind !== 'Pod' ||
        e.targetref_namespace !== 'internal-dns' || !target || e.address !== target.ip ||
        e.endpoint_nodename !== target.node || info[e.endpointslice] !== 'IPv4' ||
        epPorts.metrics !== 'TCP:9153' || epPorts['dns-udp'] !== 'UDP:53' ||
        epPorts['dns-tcp'] !== 'TCP:53' || Object.keys(epPorts).length !== 3) {
        topology = 0; continue;
    }
    put(selected, target.uid, true);
    if (nodes[target.node]) topology = 0;
    nodes[target.node] = true;
    targets.push(target);
}
var podCount = Object.keys(candidates).length;
if (podCount > 4 || targets.length > 4) throw 'Too many DNS Pod targets';
if (podCount !== targets.length || endpointCount !== targets.length ||
    reported !== podCount || !Object.keys(slices).length) topology = 0;
targets.sort(function (a, b) { return a.uid < b.uid ? -1 : 1; });
return JSON.stringify({
    desired: desired, reported: reported, pods: podCount, endpoints: endpointCount,
    count: targets.length, topology: topology, targets: targets,
    cohort: targets.map(function (t) { return t.uid + '@' + t.ip; }).join(',')
});
