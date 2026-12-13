// Normalize only Kyverno-owned KSM objects. LLD keys use Pod UID and address.
var rows = JSON.parse(value), jobs = Object.create(null), sets = Object.create(null);
var pods = Object.create(null), ready = Object.create(null), created = Object.create(null);
var deleting = Object.create(null), deployment = Object.create(null), targets = [];
var controller = 'kyverno-admission-controller', cronjob = 'kyverno-policy-assurance';
var addresses = Object.create(null), names = Object.create(null);
// Match the reviewed Cilium cluster-pool CIDR in infra/cilium/helmrelease.yaml.
var podIP = /^10\.245(?:\.(?:0|[1-9][0-9]{0,2})){2}$/;
var uid = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/;
var dns = /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/;
function put(map, key, data) {
    if (!key || Object.prototype.hasOwnProperty.call(map, key)) throw 'Missing or duplicate KSM identity';
    map[key] = data;
}
function integer(row) {
    var n = Number(row.value);
    if (!isFinite(n) || n < 0 || Math.floor(n) !== n || n > 9007199254740991) throw 'Invalid KSM value';
    return n;
}
function one(row) {
    if (integer(row) !== 1) throw 'Invalid KSM info gauge';
}
for (var i = 0; i < rows.length; i++) {
    var row = rows[i], l = row.labels || {};
    if (l.namespace !== 'kyverno') continue;
    if (l.deployment === controller) put(deployment, row.name, integer(row));
    if (l.cronjob === cronjob) put(jobs, row.name, integer(row));
    if (row.name === 'kube_replicaset_owner' && l.owner_kind === 'Deployment' &&
        l.owner_name === controller && l.owner_is_controller === 'true') {
        one(row);
        put(sets, l.replicaset, true);
    }
    if (row.name === 'kube_pod_info' && l.created_by_kind === 'ReplicaSet') {
        one(row);
        put(pods, l.uid, l);
    }
    if (row.name === 'kube_pod_status_ready' && l.condition === 'true') put(ready, l.uid, integer(row));
    if (row.name === 'kube_pod_created') put(created, l.uid, integer(row));
    if (row.name === 'kube_pod_deletion_timestamp') put(deleting, l.uid, integer(row));
}
var desired = deployment.kube_deployment_spec_replicas;
var reported = deployment.kube_deployment_status_replicas_ready;
if (desired === undefined || reported === undefined) throw 'Missing admission deployment gauges';
for (var id in pods) {
    var p = pods[id];
    if (!sets[p.created_by_name]) continue;
    if (!uid.test(id) || typeof p.pod !== 'string' || !dns.test(p.pod) || !created[id] ||
        (ready[id] !== 0 && ready[id] !== 1)) throw 'Incomplete admission Pod state';
    if (ready[id] === 0 || deleting[id]) continue;
    var ip = p.pod_ip;
    if (p.host_network !== 'false' || ip === p.host_ip || !podIP.test(ip) ||
        ip.split('.').some(function (part) { return Number(part) > 255; })) throw 'Invalid admission Pod address';
    put(names, p.pod, true);
    put(addresses, ip, true);
    targets.push({uid: id, pod: p.pod, ip: ip, created: created[id]});
}
// Fail closed instead of silently dropping Pods or expanding LLD on malformed state.
if (targets.length > 4 || desired > 4) throw 'Admission discovery exceeds four Pods';
targets.sort(function (a, b) { return a.uid < b.uid ? -1 : 1; });
var present = jobs.kube_cronjob_info;
var suspend = jobs.kube_cronjob_spec_suspend;
var creation = jobs.kube_cronjob_created;
// Kubernetes omits unset status timestamps. Zero means no recorded run;
// a missing/invalid CronJob or spec is represented separately.
var scheduled = jobs.kube_cronjob_status_last_schedule_time || 0;
var success = jobs.kube_cronjob_status_last_successful_time || 0;
var assurance = {created: 0, scheduled: 0, success: 0, state: -1};
if (present === 1 && (suspend === 0 || suspend === 1) && creation > 0 &&
    (!scheduled || scheduled >= creation) && (!success || (scheduled && success >= creation))) {
    assurance = {created: creation, scheduled: scheduled, success: success, state: suspend};
}
return JSON.stringify({
    targets: targets, cohort: targets.map(function (t) { return t.uid + '@' + t.ip; }).join(','),
    desired: desired, reported: reported, count: targets.length, assurance: assurance
});
