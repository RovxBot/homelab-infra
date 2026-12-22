"""Run the #2644 commit benchmark against an approved, socket-only B2 restore."""
import argparse
from concurrent.futures import ThreadPoolExecutor, wait
import json
import math
from pathlib import Path
import re
import sys
import time
from traceback import walk_tb
import uuid
from urllib.parse import parse_qs, urlsplit

from scripts.wotlk_mysql_migration import (
    GIB, IMAGE, LH, NEW, OLD, SOCKET_ONLY, Cluster, Stop, bound, controller, endpoint_slice_entries,
    name, require, run,
)


CANDIDATE = "mysql:8.4.13.1@sha256:40cbe63f35f4ebcf8261d4bf3eceabce8a7d0043fef38b36315206a0c91a60ea"
NAMESPACE = "wotlk"
STAGING = "wotlk-mysql-staging"
LABEL = "homelab.cooked.beer/wotlk-mysql-staging"
RESTORE = r"wotlk-b2-2498-[0-9]{8}t[0-9]{6}z-[a-f0-9]{12}"
STATIC_VOLUME = "wotlk-mysql-staging-20261222"
STATIC_UID = "37e8926a-8395-4e0c-9fb3-caf3ff5cd866"
STATIC_CLAIM = STATIC_VOLUME
STATIC_PV = STATIC_VOLUME
BACKUP = "system-backup-3da929b2a7834ac5"
VERIFIER = STATIC_VOLUME + "-verify"
VERIFIER_LABEL = "homelab.cooked.beer/wotlk-mysql-verifier"
CONFIG = """SELECT VERSION(), @@innodb_redo_log_capacity, @@innodb_flush_method,
    @@innodb_io_capacity, @@innodb_io_capacity_max, @@innodb_buffer_pool_instances,
    @@innodb_log_writer_threads, @@innodb_buffer_pool_size"""
STATUS = """SELECT LOWER(VARIABLE_NAME), CAST(VARIABLE_VALUE AS UNSIGNED)
    FROM performance_schema.global_status WHERE VARIABLE_NAME IN (
      'Innodb_os_log_written', 'Innodb_log_waits', 'Innodb_buffer_pool_wait_free',
      'Innodb_redo_log_current_lsn', 'Innodb_redo_log_checkpoint_lsn',
      'Innodb_redo_log_capacity_resized', 'Innodb_buffer_pool_pages_dirty')"""
FILE_IO = """SELECT EVENT_NAME, COUNT_STAR, SUM_TIMER_WAIT
    FROM performance_schema.file_summary_by_event_name WHERE EVENT_NAME LIKE 'wait/io/file/%'
    ORDER BY EVENT_NAME"""
PROCESS = """test "$(cat /proc/1/comm)" = mysqld
read -ra stat </proc/1/stat
printf '%s\t%s\t%s\n' "$(getconf CLK_TCK)" "$((stat[13]+stat[14]))" "$(awk '/^VmRSS:/{print $2}' /proc/1/status)"
"""
CLIENT = """MYSQL_PWD="$MYSQL_ROOT_PASSWORD" exec mysql --no-defaults --skip-reconnect --protocol=socket -uroot -BN --raw "$@" """


def production_binding(get):
    claim = get("pvc", "wotlk-mysql-data")
    pv = get("pv", claim["spec"]["volumeName"], namespace=None)
    ref = pv["spec"]["claimRef"]
    bound(ref, claim)
    require(name(claim) == "wotlk-mysql-data" and ref["namespace"] == NAMESPACE
            and name(pv) == claim["spec"]["volumeName"] and not pv["metadata"].get("deletionTimestamp")
            and claim["status"]["phase"] == pv["status"]["phase"] == "Bound"
            and pv["spec"]["csi"]["driver"] == "driver.longhorn.io", "production binding changed")
    return claim, pv


def without_recurring_jobs(get, volume, claim=None):
    labels = volume["metadata"].get("labels", {})
    enabled = {label for label, value in labels.items()
               if value == "enabled" and label.startswith(("recurring-job.longhorn.io/",
                                                           "recurring-job-group.longhorn.io/"))}
    default = "recurring-job-group.longhorn.io/default"
    # Longhorn adds the default group when a volume has no job labels.
    require(not enabled - {default}
            and not volume["spec"].get("recurringJobSelector")
            and not (claim and any(key.startswith(("recurring-job.longhorn.io",
                                                   "recurring-job-group.longhorn.io"))
                                   for key in claim["metadata"].get("labels", {})))
            and not any("default" in (job["spec"].get("groups") or [])
                        for job in get("recurringjobs.longhorn.io", namespace=LH)["items"]),
            "restored volume can inherit recurring jobs")


def verify_static_volume(get, volume, claim=None):
    meta, spec, status = volume["metadata"], volume["spec"], volume["status"]
    require(name(volume) == STATIC_VOLUME and meta["uid"] == STATIC_UID
            and not meta.get("deletionTimestamp") and spec["backupTargetName"] == "default"
            and spec["dataEngine"] == "v1" and spec["numberOfReplicas"] == 3
            and int(spec["size"]) == 20 * GIB and spec["diskSelector"] == ["wotlk-mysql"]
            and spec["dataLocality"] == "disabled" and spec["encrypted"] is False
            and spec["accessMode"] == "rwo" and not spec.get("migrationNodeID")
            and status.get("restoreRequired") is False,
            "static Longhorn restore identity or configuration changed")
    backup = get("backups.longhorn.io", BACKUP, namespace=LH)
    saved = backup["status"]
    labels = backup["metadata"]["labels"]
    url = urlsplit(saved["url"])
    require(name(backup) == BACKUP and not backup["metadata"].get("deletionTimestamp")
            and labels.get("backup-target") == "default" and labels.get("backup-volume") == NEW
            and saved["volumeName"] == NEW and saved["snapshotName"] == BACKUP
            and saved["state"] == "Completed" and saved["progress"] == 100 and not saved.get("error")
            and saved["snapshotCreatedAt"] == "2026-12-20T04:17:48Z"
            and saved["backupCreatedAt"] == "2026-12-20T06:24:26Z"
            and (url.scheme, url.netloc, url.path) == ("s3", "cooked-k8s@us-east-005", "/longhorn")
            and parse_qs(url.query) == {"backup": [BACKUP], "volume": [NEW]}
            and spec["fromBackup"] == saved["url"], "approved B2 backup provenance changed")
    without_recurring_jobs(get, volume, claim)


def verify_static_production(get, prod, prod_pv):
    handle = prod_pv["spec"]["csi"]["volumeHandle"]
    require(handle == NEW and name(prod_pv) != STATIC_PV
            and prod["metadata"]["uid"] != STATIC_UID, "approved production identity changed")
    volume = get("volumes.longhorn.io", handle, namespace=LH)
    require(name(volume) == NEW and volume["metadata"]["uid"]
            and volume["metadata"]["uid"] != STATIC_UID
            and not volume["metadata"].get("deletionTimestamp"), "production Longhorn identity changed")
    workload = get("statefulset", "wotlk-mariadb")
    pod = get("pod", "wotlk-mariadb-0")
    bound(controller(pod, "StatefulSet"), workload)
    for spec in (workload["spec"]["template"]["spec"], pod["spec"]):
        require([v["persistentVolumeClaim"]["claimName"] for v in spec["volumes"]
                 if "persistentVolumeClaim" in v] == [name(prod)], "production workload claim changed")
    require(any(c["type"] == "Ready" and c["status"] == "True" for c in pod["status"]["conditions"]),
            "production MySQL is not Ready")


def verify_binding(get, claim_name, claim_uid, *, static=False):
    require(claim_uid and (claim_name == STATIC_CLAIM if static else re.fullmatch(RESTORE, claim_name)),
            "expected an explicitly approved static claim or unique B2 restore claim")
    claim = get("pvc", claim_name)
    prod, prod_pv = production_binding(get)
    pv = get("pv", claim["spec"]["volumeName"], namespace=None)
    ref = pv["spec"]["claimRef"]
    csi = pv["spec"]["csi"]
    handle = csi["volumeHandle"]
    require(name(claim) == claim_name and not claim["metadata"].get("deletionTimestamp")
            and not pv["metadata"].get("deletionTimestamp")
            and claim["status"]["phase"] == pv["status"]["phase"] == "Bound"
            and claim["metadata"]["uid"] == ref["uid"] == claim_uid != prod["metadata"]["uid"]
            and ref["namespace"] == NAMESPACE and ref["name"] == claim_name
            and name(pv) == claim["spec"]["volumeName"] != name(prod_pv)
            and pv["spec"]["persistentVolumeReclaimPolicy"] == "Retain"
            and csi["driver"] == "driver.longhorn.io"
            and handle not in (OLD, NEW, prod_pv["spec"]["csi"]["volumeHandle"]),
            "restore binding is not independent")
    if static:
        require(handle == STATIC_VOLUME and name(pv) == STATIC_PV and csi.get("fsType") == "ext4"
                and claim["spec"]["storageClassName"] == pv["spec"].get("storageClassName", "") == ""
                and claim["spec"]["accessModes"] == claim["status"]["accessModes"]
                == pv["spec"]["accessModes"] == ["ReadWriteOnce"]
                and claim["spec"]["volumeMode"] == pv["spec"]["volumeMode"] == "Filesystem"
                and claim["spec"]["resources"]["requests"]["storage"] == claim["status"]["capacity"]["storage"]
                == pv["spec"]["capacity"]["storage"] == "20Gi",
                "static PV/PVC identity, prebinding or geometry changed")
        verify_static_production(get, prod, prod_pv)
    else:
        require(claim["spec"]["storageClassName"] == claim_name
                and handle == f"pvc-{claim_uid}" == name(pv), "dynamic restore binding changed")
    volume = get("volumes.longhorn.io", handle, namespace=LH)
    if static:
        verify_static_volume(get, volume, claim)
    else:
        source = volume["spec"]
        storage_class = get("storageclass", claim_name, namespace=None)
        require(source["fromBackup"] and source["fromBackup"] == storage_class["parameters"]["fromBackup"]
                and storage_class["parameters"]["restoreVolumeRecurringJob"] == "disabled"
                and source["numberOfReplicas"] == 3 and source["dataEngine"] == "v1",
                "dynamic restore provenance or configuration changed")
    return pv, volume


def replicas_on_nodes(get, handle, state):
    replicas = [r for r in get("replicas.longhorn.io", "-l", f"longhornvolume={handle}",
                               namespace=LH)["items"] if r["spec"]["active"]]
    nodes = {r["spec"]["nodeID"] for r in replicas}
    require(len(replicas) == len(nodes) == 3 and all(nodes)
            and all(r["spec"]["volumeName"] == handle and r["spec"]["healthyAt"]
                    and not r["spec"].get("failedAt") and not r["metadata"].get("deletionTimestamp")
                    and r["status"]["currentState"] == state for r in replicas),
            "expected three healthy restore replicas on distinct nodes")
    return replicas


def disk_headroom(get, replicas):
    require(get("settings.longhorn.io", "storage-minimal-available-percentage", namespace=LH)["value"] == "25",
            "Longhorn free-space floor changed")
    free = {}
    for replica in replicas:
        spec = replica["spec"]
        node = get("nodes.longhorn.io", spec["nodeID"], namespace=LH)
        disk_name, = [key for key, disk in node["status"]["diskStatus"].items()
                      if disk["diskUUID"] == spec["diskID"]]
        disk = node["status"]["diskStatus"][disk_name]
        config = node["spec"]["disks"][disk_name]
        available, maximum = int(disk["storageAvailable"]), int(disk["storageMaximum"])
        require("wotlk-mysql" in config["tags"] and config["allowScheduling"]
                and not config.get("evictionRequested")
                and any(c["type"] == "Ready" and c["status"] == "True" for c in disk["conditions"])
                and maximum > 0 and (available - 20 * GIB) * 4 >= maximum,
                "replica disk requires a full 20 GiB growth reserve above the 25% floor")
        free[spec["nodeID"]] = available
    return free


def storage_consumers(get, pv_name, claim_name, handle, pod=None, *, unbound=False):
    aliases = [name(pv) for pv in get("pv", namespace=None)["items"]
               if pv["spec"].get("csi", {}).get("volumeHandle") == handle]
    consumers = [name(item) for item in get("pods")["items"]
                 if any(v.get("persistentVolumeClaim", {}).get("claimName") == claim_name
                        for v in item["spec"].get("volumes", []))]
    attachments = [a for a in get("volumeattachments", namespace=None)["items"]
                   if a["spec"]["source"].get("persistentVolumeName") == pv_name]
    require(aliases == ([] if unbound else [pv_name]) and consumers == ([name(pod)] if pod else []),
            "unexpected PV alias or claim consumer")
    if pod:
        require(len(attachments) == 1 and attachments[0]["status"]["attached"] is True
                and not attachments[0]["metadata"].get("deletionTimestamp")
                and attachments[0]["spec"]["attacher"] == "driver.longhorn.io"
                and attachments[0]["spec"]["nodeName"] == pod["spec"]["nodeName"],
                "expected a single live CSI attachment on the Pod node")
    else:
        require(not attachments, "restore still has a CSI attachment")


def verify_attached(get, pv, volume, pod, *, static=False):
    handle, node = name(volume), pod["spec"]["nodeName"]
    status = volume["status"]
    require(not volume["metadata"].get("deletionTimestamp") and status["state"] == "attached"
            and status["currentNodeID"] == node and status["robustness"] == "healthy"
            and status.get("restoreRequired") is False, "restore is not healthy on the Pod node")
    storage_consumers(get, name(pv), pv["spec"]["claimRef"]["name"], handle, pod)
    engine, = [e for e in get("engines.longhorn.io", "-l", f"longhornvolume={handle}",
                              namespace=LH)["items"] if e["spec"]["active"]]
    spec, status = engine["spec"], engine["status"]
    modes = status["replicaModeMap"]
    replicas = replicas_on_nodes(get, handle, "running")
    require(spec["volumeName"] == handle and spec["nodeID"] == node
            and status["currentState"] == "running" and not engine["metadata"].get("deletionTimestamp")
            and set(modes) == {name(r) for r in replicas} and set(modes.values()) == {"RW"}
            and all(r["isRebuilding"] is False and not r.get("error")
                    for r in (status.get("rebuildStatus") or {}).values())
            and all(r["isRestoring"] is False and not r.get("error")
                    for r in (status.get("restoreStatus") or {}).values())
            and all(b["state"].lower() in {"complete", "completed", "error"}
                    for b in (status.get("backupStatus") or {}).values())
            and (not static or status.get("lastRestoredBackup") in (None, "", BACKUP)),
            "restore engine is rebuilding, restoring or missing three RW replicas")
    if static:
        disk_headroom(get, replicas)
    return sorted(r["spec"]["nodeID"] for r in replicas)


def no_service(get, pod):
    labels = pod["metadata"]["labels"]
    addresses = {item["ip"] for item in pod["status"]["podIPs"]}
    require(addresses and all(not selector.items() <= labels.items()
                for svc in get("services")["items"] if (selector := svc["spec"].get("selector")))
            and all(not (addresses & set(ep["addresses"]))
                    and ep.get("targetRef", {}).get("name") != name(pod)
                    and ep.get("targetRef", {}).get("uid") != pod["metadata"]["uid"]
                    for _, ep in endpoint_slice_entries(get)),
            "a Service selects staging or an EndpointSlice exposes it")


class Staging(Cluster):
    def __init__(self, context, pod, pod_uid, claim, claim_uid, static=False):
        self.cmd = ["kubectl", f"--context={context}"]
        self.pod, self.uid = pod, pod_uid
        self.claim, self.claim_uid = claim, claim_uid
        self.static = static

    def get(self, kind, *selection, namespace=NAMESPACE):
        options = ["-n", namespace] if namespace else []
        return json.loads(run([*self.cmd, *options, "get", kind, *selection, "-o", "json"]))

    def check_detached(self, unbound):
        deployment = self.get("deployment", STAGING)
        require(deployment["spec"]["replicas"] == 0
                and deployment["status"].get("replicas", 0) == 0,
                "staging must be at zero before binding or verification")
        if unbound:
            verify_static_production(self.get, *production_binding(self.get))
            volume = self.get("volumes.longhorn.io", STATIC_VOLUME, namespace=LH)
            verify_static_volume(self.get, volume)
            association = volume["status"].get("kubernetesStatus") or {}
            require(not any(association.get(key) for key in ("pvName", "pvcName", "workloadsStatus"))
                    and not any(name(pv) == STATIC_PV for pv in self.get("pv", namespace=None)["items"])
                    and not any(name(pvc) == STATIC_CLAIM for pvc in self.get("pvc")["items"]),
                    "static storage already has a Kubernetes association")
        else:
            _, volume = verify_binding(self.get, self.claim, self.claim_uid, static=True)
        storage_consumers(self.get, STATIC_PV, STATIC_CLAIM, STATIC_VOLUME, unbound=unbound)
        require(volume["status"]["state"] == "detached" and not volume["status"].get("currentNodeID")
                and not volume["spec"].get("nodeID"), "restore volume has not detached")
        tickets = self.get("volumeattachments.longhorn.io", STATIC_VOLUME, namespace=LH)
        require(not tickets["spec"].get("attachmentTickets"), "restore has Longhorn attachment tickets")
        replicas = replicas_on_nodes(self.get, STATIC_VOLUME, "stopped")
        return {"restore_handle": STATIC_VOLUME, "free_bytes_by_replica_node": disk_headroom(self.get, replicas)}

    def verify(self, *, verifier=False):
        pod = self.get("pod", self.pod)
        meta, spec = pod["metadata"], pod["spec"]
        require(meta["uid"] == self.uid and name(pod) == self.pod
                and not meta.get("deletionTimestamp")
                and spec["automountServiceAccountToken"] is False and spec["enableServiceLinks"] is False
                and not spec.get("hostNetwork") and not spec.get("initContainers")
                and not spec.get("ephemeralContainers"), "unexpected staging Pod identity")
        deployment = self.get("deployment", STAGING)
        if verifier:
            require(self.static and name(pod) == VERIFIER and meta["labels"].get(VERIFIER_LABEL) == "restore"
                    and deployment["spec"]["replicas"] == 0 and deployment["status"].get("replicas", 0) == 0
                    and not meta.get("ownerReferences") and spec["restartPolicy"] == "Never",
                    "expected the standalone verifier with staging at zero")
            label, policy_name = VERIFIER_LABEL, VERIFIER + "-deny-all"
        else:
            rs_ref = controller(pod, "ReplicaSet")
            rs = self.get("replicaset", rs_ref["name"])
            bound(rs_ref, rs)
            bound(controller(rs, "Deployment"), deployment)
            require(name(deployment) == STAGING and deployment["spec"]["replicas"] == 1
                    and name(pod).startswith(STAGING + "-")
                    and meta["labels"].get(LABEL) == "restore", "expected the one-replica staging Deployment")
            label, policy_name = LABEL, STAGING + "-deny-all"
        policy = self.get("ciliumnetworkpolicies.cilium.io", policy_name)
        require(not policy["metadata"].get("deletionTimestamp")
                and policy["spec"] == {"endpointSelector": {"matchLabels": {label: "restore"}},
                                      "ingressDeny": [{"fromEntities": ["all"]}],
                                      "egressDeny": [{"toEntities": ["all"]}]},
                "staging deny-all policy changed")
        container, = spec["containers"]
        status, = pod["status"]["containerStatuses"]
        mounts = {m["mountPath"]: m for m in container["volumeMounts"]}
        volumes = {v["name"]: v for v in spec["volumes"]}
        data = mounts["/var/lib/mysql"]
        config = mounts["/etc/mysql/conf.d"]
        require(container["name"] == status["name"] == "mysql" and status["ready"]
                and container["image"] in ((IMAGE,) if self.static else (IMAGE, CANDIDATE))
                and not container.get("ports") and len(mounts) == len(container["volumeMounts"]) == 2
                and data.get("subPath") == "mysql" and not data.get("subPathExpr")
                and not data.get("readOnly") and not volumes[data["name"]]["persistentVolumeClaim"].get("readOnly")
                and volumes[data["name"]]["persistentVolumeClaim"]["claimName"] == self.claim
                and sum("persistentVolumeClaim" in v for v in volumes.values()) == 1
                and config["readOnly"]
                and volumes[config["name"]]["configMap"]["name"] == STAGING + "-config",
                "unexpected staging mounts or image")
        no_service(self.get, pod)
        self.isolation(pod)
        pv, volume = verify_binding(self.get, self.claim, self.claim_uid, static=self.static)
        nodes = verify_attached(self.get, pv, volume, pod, static=self.static)
        return {"node": spec["nodeName"], "replica_nodes": nodes,
                "restore_handle": name(volume), "image": container["image"]}

    def exec(self, *args):
        return [*self.cmd, "-n", NAMESPACE, "exec", "-i", self.pod, "-c", "mysql", "--", *args]

    def sql(self, statement, schema=None):
        options = [schema] if schema else []
        return run(self.exec("bash", "-ec", CLIENT, "mysql", *options), statement.encode())

    def process(self):
        return list(map(int, run(self.exec("bash", "-ec", PROCESS)).split()))


def require_server(db):
    require(db.sql(f"""SELECT ({SOCKET_ONLY})
        AND @@event_scheduler='DISABLED' AND @@innodb_flush_log_at_trx_commit=1
        AND @@sync_binlog=1 AND @@log_bin=1 AND @@innodb_doublewrite='ON'
        AND @@innodb_buffer_pool_size=3221225472 AND @@performance_schema=1
        AND NOT EXISTS (SELECT 1 FROM performance_schema.replication_connection_status
                        WHERE SERVICE_STATE='ON')
        AND NOT EXISTS (SELECT 1 FROM performance_schema.replication_applier_status
                        WHERE SERVICE_STATE='ON')
        AND EXISTS (SELECT 1 FROM performance_schema.setup_consumers
                    WHERE NAME='events_statements_history' AND ENABLED='YES')
        AND EXISTS (SELECT 1 FROM performance_schema.setup_instruments
                    WHERE NAME='statement/sql/commit' AND ENABLED='YES' AND TIMED='YES')""") == "1",
            "socket isolation, durability or instrumentation gate failed")


def seed(db, schema, clients):
    db.sql(f"CREATE DATABASE {schema}")
    db.sql("""CREATE TABLE character_state (
        id INT PRIMARY KEY, revision INT NOT NULL, payload VARBINARY(512) NOT NULL
        ) ENGINE=InnoDB;
        CREATE TABLE bot_state LIKE character_state;""", schema)
    values = ",".join(f"({i},0,REPEAT('a',512))" for i in range(clients * 64))
    db.sql(f"INSERT INTO character_state VALUES {values};"
           "INSERT INTO bot_state SELECT * FROM character_state", schema)


def workload(client, transactions):
    # Each connection cycles through its own keys to represent independent character saves.
    statements = []
    for i in range(transactions):
        key = client * 64 + i % 64
        table = "character_state" if i % 2 == 0 else "bot_state"
        statements.append(f"START TRANSACTION;"
                          f"UPDATE {table} SET revision=revision+1 WHERE id={key};"
                          f"UPDATE {table} SET payload=REPEAT(CHAR({65 + i % 26}),512)"
                          f" WHERE id={client * 64 + (i + 1) % 64};COMMIT;"
                          "SELECT EVENT_ID,TIMER_WAIT FROM performance_schema.events_statements_history"
                          " WHERE THREAD_ID=PS_CURRENT_THREAD_ID() AND EVENT_NAME='statement/sql/commit'"
                          " ORDER BY EVENT_ID DESC LIMIT 1;")
    return "\n".join(statements)


def snapshot(db):
    rows = dict(row.split("\t") for row in db.sql(STATUS).splitlines())
    return {name: int(value) for name, value in rows.items()}


def checkpoint(status):
    return status["innodb_redo_log_current_lsn"] - status["innodb_redo_log_checkpoint_lsn"]


def file_io(db):
    return {event: (int(count), int(timer)) for event, count, timer in
            (line.split("\t") for line in db.sql(FILE_IO).splitlines())}


def commit(results, expected):
    timings = []
    per_client = expected // len(results)
    for output in results:
        events = [tuple(map(int, line.split("\t"))) for line in output.splitlines()]
        require(len(events) == per_client, "COMMIT samples are missing")
        previous = 0
        for event_id, timer in events:
            require(event_id > previous and timer > 0, "invalid or duplicate COMMIT sample")
            previous = event_id
            timings.append(timer)
    timings.sort()
    return {"count": len(timings), "avg_ms": sum(timings) / len(timings) / 1e9,
            "p95_ms": timings[math.ceil(len(timings) * 0.95) - 1] / 1e9,
            "p99_ms": timings[math.ceil(len(timings) * 0.99) - 1] / 1e9}


def phase(db, schema, workloads, expected):
    before_io, before = file_io(db), snapshot(db)
    hz, cpu_start, rss = db.process()
    peak_rss, peak_age = rss, checkpoint(before)
    start = time.monotonic()
    results = []
    with ThreadPoolExecutor(max_workers=len(workloads)) as pool:
        pending = {pool.submit(db.sql, statement, schema) for statement in workloads}
        while pending:
            done, pending = wait(pending, timeout=1)
            for result in done:
                results.append(result.result())
            if pending:
                peak_age = max(peak_age, checkpoint(snapshot(db)))
                peak_rss = max(peak_rss, db.process()[2])
    elapsed = time.monotonic() - start
    _, cpu_end, rss = db.process()
    after, after_io = snapshot(db), file_io(db)
    require(before.keys() == after.keys() and before_io.keys() == after_io.keys()
            and after["innodb_redo_log_capacity_resized"] == before["innodb_redo_log_capacity_resized"],
            "instrumentation or redo capacity changed during the measurement")
    io = {}
    for event, (count, timer) in after_io.items():
        old_count, old_timer = before_io[event]
        require(count >= old_count and timer >= old_timer, "file I/O counters reset")
        if count > old_count:
            io[event] = {"count": count - old_count, "wait_ms": (timer - old_timer) / 1e9}
    generated = after["innodb_redo_log_current_lsn"] - before["innodb_redo_log_current_lsn"]
    require(generated >= 0 and cpu_end >= cpu_start, "server counters reset")
    return {"elapsed_seconds": elapsed, "transactions_per_second": expected / elapsed,
            "commit": commit(results, expected), "file_io": io, "status_before": before,
            "status_after": after, "redo_generated_bytes": generated,
            "peak_sampled_checkpoint_age_bytes": max(peak_age, checkpoint(after)),
            "mysqld_mean_cpu_cores": (cpu_end - cpu_start) / hz / elapsed,
            "mysqld_peak_sampled_rss_kib": max(peak_rss, rss)}


def benchmark(db, clients, transactions, warmup):
    schema = "wotlk_bench_" + uuid.uuid4().hex
    placement = db.verify()
    require_server(db)
    config = db.sql(CONFIG).split("\t")
    seed(db, schema, clients)
    if warmup:
        with ThreadPoolExecutor(max_workers=clients) as pool:
            list(pool.map(lambda client: db.sql(workload(client, warmup), schema), range(clients)))
    inputs = [workload(client, transactions) for client in range(clients)]
    result = phase(db, schema, inputs, clients * transactions)
    require(db.verify() == placement and db.sql(CONFIG).split("\t") == config,
            "staging identity or configuration changed")
    require_server(db)
    db.sql(f"DROP DATABASE {schema}")
    return {**placement, "config": dict(zip(("version", "redo_capacity_bytes", "flush_method",
            "io_capacity", "io_capacity_max", "buffer_pool_instances", "log_writer_threads",
            "buffer_pool_bytes"), config, strict=True)), "clients": clients,
            "transactions_per_client": transactions, "warmup_per_client": warmup, **result}


def auction(db, ids):
    require(isinstance(ids, list) and 0 < len(ids) <= 5000
            and all(type(value) is int and 0 < value < 2**32 for value in ids),
            "expected a private JSON array of auction bot character GUIDs")
    placement = db.verify()
    require_server(db)
    schema = "wotlk_bench_" + uuid.uuid4().hex
    db.sql(f"CREATE DATABASE {schema}")
    db.sql("""CREATE TABLE auctionhouse LIKE acore_characters.auctionhouse;
        INSERT INTO auctionhouse SELECT * FROM acore_characters.auctionhouse;""", schema)
    require(db.sql(f"""SELECT COUNT(*) FROM information_schema.statistics
        WHERE table_schema='{schema}' AND table_name='auctionhouse' AND index_name='PRIMARY'
        AND seq_in_index=1 AND column_name='id'""") == "1", "unexpected auctionhouse primary key")
    db.sql("ANALYZE TABLE auctionhouse", schema)
    excluded = ",".join(map(str, ids))
    query = (f"SELECT id FROM auctionhouse WHERE itemowner NOT IN ({excluded})"
             f" AND buyguid NOT IN ({excluded}) AND lastbid = 0")
    counts = db.sql("SELECT COUNT(*), SUM(lastbid=0) FROM auctionhouse", schema).split()
    baseline = sorted(db.sql(query, schema).splitlines())
    plans = {"before": [db.sql("EXPLAIN ANALYZE " + query, schema) for _ in range(5)]}
    db.sql("""ALTER TABLE auctionhouse ADD INDEX qualification_cover
           (lastbid, itemowner, buyguid) INVISIBLE""", schema)
    db.sql("ANALYZE TABLE auctionhouse", schema)
    enabled = "SET SESSION optimizer_switch='use_invisible_indexes=on';"
    require(sorted(db.sql(enabled + query, schema).splitlines()) == baseline,
            "auction results changed after adding the index")
    for name, prefix, statement in (
        ("disabled", "", query), ("optimizer", enabled, query),
        ("forced", enabled, query.replace("FROM auctionhouse", "FROM auctionhouse FORCE INDEX (qualification_cover)")),
    ):
        plans[name] = [db.sql(prefix + "EXPLAIN ANALYZE " + statement, schema) for _ in range(5)]
    require(db.verify() == placement, "staging identity changed")
    db.sql(f"DROP DATABASE {schema}")
    # Plans can contain real GUIDs. Only publish a redacted summary from the private report.
    return {**placement, "rows": int(counts[0]), "no_bid_rows": int(counts[1]),
            "matching_rows": len(baseline), "explain_analyze": plans}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--context", required=True)
    for key in ("pod", "pod-uid", "claim", "claim-uid"):
        parser.add_argument("--" + key)
    parser.add_argument("--static", action="store_true", help="use the approved #2644 static restore")
    parser.add_argument("--check-storage", choices=("unbound", "detached", "verifier", "staging"),
                        help="read-only preflight or runtime check for the static restore")
    parser.add_argument("--clients", type=int, default=8)
    parser.add_argument("--transactions", type=int, default=2000, help="per client")
    parser.add_argument("--warmup", type=int, default=200, help="per client")
    parser.add_argument("--auction-exclusions", type=Path, help="private JSON array of auction bot GUIDs")
    args = parser.parse_args()
    try:
        require(1 <= args.clients <= 32 and 100 <= args.transactions <= 20000
                and 0 <= args.warmup <= 1000, "invalid workload size")
        require(not args.check_storage or (args.static and not args.auction_exclusions),
                "storage checks require the approved static restore")
        if args.check_storage != "unbound":
            require(args.claim and args.claim_uid, "approved claim name and UID required")
        if args.check_storage not in ("unbound", "detached"):
            require(args.pod and args.pod_uid, "approved Pod name and UID required")
        target = Staging(args.context, args.pod, args.pod_uid, args.claim, args.claim_uid, args.static)
        if args.check_storage in ("unbound", "detached"):
            report = target.check_detached(unbound=args.check_storage == "unbound")
        elif args.check_storage == "verifier":
            report = target.verify(verifier=True)
        elif args.check_storage == "staging":
            report = target.verify()
            require_server(target)
        elif args.auction_exclusions:
            report = auction(target, json.loads(args.auction_exclusions.read_text()))
        else:
            report = benchmark(target, args.clients, args.transactions, args.warmup)
        print(json.dumps(report, indent=2))
    except Stop as error:
        sys.exit(str(error))
    except (AttributeError, KeyError, ValueError, IndexError, TypeError, OSError) as error:
        check, line = [(frame.f_code.co_name, line) for frame, line in walk_tb(error.__traceback__)
                       if frame.f_globals is globals() and not frame.f_code.co_name.startswith("<")][-1]
        sys.exit(f"Benchmark stopped on unexpected staging evidence in {check} (line {line}, "
                 f"{type(error).__name__})")


if __name__ == "__main__":
    main()
