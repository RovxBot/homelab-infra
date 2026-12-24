"""Operator client for #2498. No workload, storage or cutover mutations."""
import argparse
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import stat
import subprocess as sp
import sys
import threading
import time
import uuid

SOURCE = "wotlk-mariadb-0"
STAGING = "wotlk-mysql-staging"
LABEL = "homelab.cooked.beer/wotlk-mysql-staging"
IMAGE = "mysql:8.0@sha256:7dcddc01f13bab2f15cde676d44d01f61fc9f99fe7785e86196dfc07d358ae2b"
OLD = "pvc-dbd384d3-426c-462c-bcba-4f6065a9ff9e"
NEW = "pvc-95171bd8-4907-4f53-8442-ea0ac206addc"
LH = "longhorn-system"
GIB = 1 << 30
SCHEMAS = ["acore_auth", "acore_characters", "acore_playerbots", "acore_world"]
SYSTEM = {"mysql", "sys", "information_schema", "performance_schema"}
IN_APP = " IN (" + ",".join(map(repr, SCHEMAS)) + ")"
WRITERS = {"grimguzzler-registration", "wotlk-authserver", "wotlk-worldserver"}
SCHEDULES = {"wotlk-weekly-restart", "wotlk-client-extract", "wotlk-client-extract-mmaps",
             "wotlk-realm-upsert", "wotlk-ahbot-cleanup", "wotlk-db-bootstrap"}
BACKUPS = {"longhorn-weekly-system-backup", "longhorn-latest-backup-retention"}
DUMP = ["mysqldump", "--no-defaults", "--protocol=socket", "-uroot", "--quick",
        "--lock-all-tables", "--set-gtid-purged=OFF", "--hex-blob", "--routines",
        "--events", "--triggers", "--skip-add-drop-table", "--databases", *SCHEMAS]


SOCKET_ONLY = """@@skip_networking=1
    AND NOT EXISTS (SELECT 1 FROM information_schema.plugins
                    WHERE plugin_name='mysqlx' AND plugin_status<>'DISABLED')
    AND NOT EXISTS (SELECT 1 FROM performance_schema.socket_instances
                    WHERE event_name LIKE 'wait/io/socket/%server%' AND port>0)"""


class Stop(Exception):
    """Only fixed, non-sensitive messages may reach stderr."""


def require(condition, message):
    if not condition:
        raise Stop(message)


def run(cmd, data=None):
    operation = ("MySQL socket query" if data is not None else
                 "Cilium agent readback" if "cilium-dbg" in cmd else "context or resource read")
    try:
        result = sp.run(cmd, input=data, capture_output=True, timeout=300 if data else 30)
    except sp.TimeoutExpired:
        raise Stop(operation + " timed out. Check connectivity and session state") from None
    except OSError:
        raise Stop(operation + " unavailable. Check executable and permissions") from None
    if result.returncode:
        # Never relay stderr, SQL, object content or command arguments.
        code = re.search(rb"(?m)^ERROR ([0-9]{4,5}) ", result.stderr)
        detail = f"MySQL {int(code[1])}" if code else f"exit {result.returncode}"
        raise Stop(f"{operation} failed ({detail}). Check access and readiness")
    return result.stdout.decode().strip()


def name(obj):
    return obj["metadata"]["name"]


def endpoint_slice_entries(get):
    response = get("endpointslices")
    require(isinstance(response, dict) and isinstance(response.get("items"), list),
            "malformed EndpointSlice list")
    for endpoint_slice in response["items"]:
        require(isinstance(endpoint_slice, dict) and "endpoints" in endpoint_slice,
                "missing or malformed EndpointSlice endpoints")
        endpoints = endpoint_slice["endpoints"]
        if endpoints is None:
            continue
        require(isinstance(endpoints, list), "malformed EndpointSlice endpoints")
        for endpoint in endpoints:
            require(isinstance(endpoint, dict), "malformed EndpointSlice endpoint")
            addresses = endpoint.get("addresses")
            ref = endpoint.get("targetRef", {})
            require(isinstance(addresses, list) and addresses
                    and all(isinstance(address, str) and address for address in addresses)
                    and isinstance(ref, dict)
                    and all(isinstance(ref[key], str) for key in ("name", "uid") if key in ref),
                    "malformed EndpointSlice addresses or targetRef")
            yield endpoint_slice, endpoint


def controller(obj, kind):
    ref, = [r for r in obj["metadata"]["ownerReferences"] if r.get("controller")]
    require(ref["kind"] == kind, "unexpected controller")
    return ref


def bound(ref, obj):
    require(ref["name"] == name(obj) and ref["uid"] == obj["metadata"]["uid"]
            and not obj["metadata"].get("deletionTimestamp"), "owner or binding changed")


def mount(pod, target):
    spec = pod["spec"]
    container, = spec["containers"]
    status, = pod["status"]["containerStatuses"]
    require(not pod["metadata"].get("deletionTimestamp") and status["ready"]
            and status["name"] == container["name"] == "mysql" and container["image"] == IMAGE
            and not spec.get("initContainers") and not spec.get("ephemeralContainers"),
            "unexpected database pod, readiness or image")
    volumes = {v["name"]: v for v in spec["volumes"]}
    claim = "wotlk-mysql-data" if target else "wotlk-mariadb-data"
    mounts = {m["mountPath"]: m for m in container["volumeMounts"]}
    data = mounts["/var/lib/mysql"]
    require(data["name"] == "data" and data.get("subPath", "") == ("mysql" if target else "")
            and not data.get("subPathExpr") and not data.get("readOnly")
            and volumes["data"]["persistentVolumeClaim"]["claimName"] == claim
            and volumes[mounts["/etc/mysql/conf.d"]["name"]]["configMap"]["name"] == "wotlk-mariadb-config"
            and len(mounts) == len(container["volumeMounts"]) == 2
            and sum("persistentVolumeClaim" in v for v in volumes.values()) == 1, "unexpected database mount")
    if target:
        require(name(pod).startswith(STAGING + "-") and pod["metadata"]["labels"][LABEL] == "restore"
                and container["args"] == ["--skip-networking", "--mysqlx=0"], "wrong staging pod")
    else:
        require(name(pod) == SOURCE, "wrong source pod")
    return claim


def timestamp(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def recovery(get, backup_name, now):
    """Correlate the native system-backup snapshot with its archive upload window."""
    jobs = get("jobs", "", LH)["items"]
    require(all(any(c["type"] in {"Complete", "Failed"} and c["status"] == "True"
                    for c in j["status"].get("conditions", [])) and not j["status"].get("active")
                for j in jobs), "wait for Longhorn jobs to finish")
    backups = get("backups.longhorn.io", "", LH)["items"]
    systems = get("systembackups.longhorn.io", "", LH)["items"]
    for items, terminal in [(backups, {"Completed", "Error"}), (systems, {"Ready", "Error"})]:
        require(all(not obj["metadata"].get("deletionTimestamp") and obj["status"]["state"] in terminal
                    for obj in items), "wait for Longhorn backup transfers or deletions")
    for engine in get("engines.longhorn.io", "", LH)["items"]:
        status = engine["status"]
        require(all(b["state"].lower() in {"complete", "completed", "error"}
                    for b in (status.get("backupStatus") or {}).values())
                and all(r["isRestoring"] is False for r in (status.get("restoreStatus") or {}).values()),
                "active Longhorn engine transfer")
    matches = [b for b in backups if name(b) == backup_name]
    require(len(matches) == 1 and backup_name.startswith("system-backup-"), "missing native source backup")
    b = matches[0]["status"]
    require(b["state"] == "Completed" and b["progress"] == 100 and b["volumeName"] == OLD
            and b["snapshotName"] == backup_name and b["url"] and not b.get("error"),
            "missing exact source recovery backup")
    snap = timestamp(b["snapshotCreatedAt"])
    require(timedelta(0) <= now - snap <= timedelta(hours=24), "source snapshot outside 24-hour window")
    # Longhorn names the Backup after its generated snapshot, not the SystemBackup CR.
    archives = [s for s in systems if s["status"]["state"] == "Ready"
                and s["spec"]["volumeBackupPolicy"] == "always"
                and timestamp(s["metadata"]["creationTimestamp"]) <= snap
                <= timestamp(b["backupCreatedAt"]) <= timestamp(s["status"]["createdAt"]) <= now]
    require(len(archives) == 1, "need one corresponding Ready SystemBackup archive")
    return {"backup_snapshot_time": b["snapshotCreatedAt"],
            "archive_time": archives[0]["status"]["createdAt"]}


def source_retention(pv):
    require(pv["metadata"]["uid"] == "d9b73256-cbd9-4221-845d-2cbb69a551c8"
            and pv["metadata"]["annotations"]["kustomize.toolkit.fluxcd.io/prune"] == "disabled",
            "original PV UID or Flux prune protection changed")


def realised(endpoint, cep, pod, table):
    status = endpoint["status"]
    policy = status["policy"]
    revision = policy["realized"]["policy-revision"]
    require(endpoint["id"] == cep["id"] and status["state"] == cep["state"] == "ready"
            and status["identity"]["id"] == cep["identity"]["id"]
            and status["external-identifiers"]["pod-name"] == "wotlk/" + name(pod)
            and revision > 0 and revision == policy["spec"]["policy-revision"]
            and pod["status"]["podIP"] in {a["ipv4"] for a in status["networking"]["addressing"]},
            "Cilium endpoint, address, identity or policy revision changed")
    denies = {fields[1] for line in table.splitlines() if len(fields := line.split()) >= 4
              and fields[0] == "Deny" and fields[2:4] == ["0", "ANY"]}
    require(denies == {"Ingress", "Egress"}, "missing realised wildcard ingress or egress deny")


def storage(get, pod, target, reserve):
    claim = mount(pod, target)
    volume, size = (NEW, 20) if target else (OLD, 80)
    pvc = get("pvc", claim)
    pv = get("pv", volume)
    bound(pv["spec"]["claimRef"], pvc)
    csi = pv["spec"]["csi"]
    require(not pv["metadata"].get("deletionTimestamp") and not pvc["metadata"].get("deletionTimestamp")
            and pvc["spec"]["volumeName"] == volume and pv["spec"]["claimRef"]["namespace"] == "wotlk"
            and pvc["status"]["phase"] == pv["status"]["phase"] == "Bound"
            and pvc["status"]["capacity"]["storage"] == f"{size}Gi"
            and pv["spec"]["persistentVolumeReclaimPolicy"] == "Retain"
            and csi["driver"] == "driver.longhorn.io" and csi["volumeHandle"] == volume
            and pvc["metadata"]["annotations"]["kustomize.toolkit.fluxcd.io/prune"] == "disabled",
            "PVC identity, capacity or retention mismatch")
    v = get("volumes.longhorn.io", volume, LH)
    s = v["status"]
    require(not v["metadata"].get("deletionTimestamp") and v["spec"]["dataEngine"] == "v1"
            and not v["spec"].get("migrationNodeID") and not v["spec"].get("dataSource")
            and s["state"] == "attached" and s["robustness"] == "healthy"
            and s["currentNodeID"] == pod["spec"]["nodeName"]
            and v["spec"]["numberOfReplicas"] == 3 and int(v["spec"]["size"]) == size * GIB
            and v["spec"]["backupTargetName"] == "default" and not s.get("restoreRequired"),
            "volume health or backup target mismatch")
    backup_info = {}
    if not target:
        source_retention(pv)
        backup_info = recovery(get, s["lastBackup"], datetime.now(timezone.utc))
    engine, = [e for e in get("engines.longhorn.io", "", LH)["items"]
               if e["spec"]["volumeName"] == volume and e["spec"]["active"]]
    st = engine["status"]
    modes = st["replicaModeMap"]
    require(st["currentState"] == "running" and len(modes) == 3 and set(modes.values()) == {"RW"}
            and not st.get("rebuildStatus") and all(r["isRestoring"] is False and not r.get("error")
            for r in (st.get("restoreStatus") or {}).values()), "engine rebuilding, restoring or degraded")
    free = {}
    for replica in modes:
        r = get("replicas.longhorn.io", replica, LH)
        spec = r["spec"]
        node = spec["nodeID"]
        require(spec["volumeName"] == volume and spec["active"] and spec["healthyAt"]
                and not spec.get("failedAt") and r["status"]["currentState"] == "running",
                "unhealthy replica")
        disks = get("nodes.longhorn.io", node, LH)["status"]["diskStatus"]
        disk, = [d for d in disks.values() if d["diskUUID"] == spec["diskID"]]
        free[node] = int(disk["storageAvailable"])
        require(any(c["type"] == "Ready" and c["status"] == "True" for c in disk["conditions"]),
                "replica disk not ready")
        require(free[node] >= reserve + (int(disk["storageMaximum"]) // 4 if target else 0),
                "insufficient physical disk headroom")
    require(len(free) == 3 and (not target or set(free) == {"metal0", "metal6", "metal7"}),
            "replica placement changed")
    require(int(s["actualSize"]) > 0, "missing physical allocation")
    return dict(actual_bytes=int(s["actualSize"]), min_disk_free_bytes=min(free.values()),
                rw_replicas=len(free), has_backup=bool(s.get("lastBackup")), **backup_info)


def workloads(get, strict):
    pods = get("pods")["items"]
    live = [p for p in pods if p["status"]["phase"] not in ("Succeeded", "Failed")]
    src, = [p for p in live if name(p) == SOURCE]
    dst, = [p for p in live if p["metadata"].get("labels", {}).get(LABEL) == "restore"]
    bound(controller(src, "StatefulSet"), get("statefulset", "wotlk-mariadb"))
    rs = controller(dst, "ReplicaSet")
    obj = get("replicaset", rs["name"])
    bound(rs, obj)
    deployments = {name(d): d for d in get("deployments")["items"]}
    bound(controller(obj, "Deployment"), deployments[STAGING])
    require(set(deployments) == WRITERS | {STAGING} and deployments[STAGING]["spec"]["replicas"] == 1, "writer inventory changed")
    policy = get("ciliumnetworkpolicies.cilium.io", STAGING + "-deny-all")["spec"]
    require(policy["endpointSelector"] == {"matchLabels": {LABEL: "restore"}}
            and policy["ingressDeny"] == [{"fromEntities": ["all"]}]
            and policy["egressDeny"] == [{"toEntities": ["all"]}], "isolation policy changed")
    production = set()
    for sl, ep in endpoint_slice_entries(get):
        ref = ep.get("targetRef", {})
        require(ref.get("name") != name(dst) and dst["status"]["podIP"] not in ep["addresses"],
                "staging endpoint exposed")
        if sl["metadata"]["labels"]["kubernetes.io/service-name"] == "wotlk-mariadb":
            production.add(ref["name"])
    require(production == {SOURCE}, "unexpected production endpoints")
    schedules = {name(c): c["spec"].get("suspend", False) for c in get("cronjobs")["items"]}
    require(set(schedules) == SCHEDULES, "schedule inventory changed")
    backup = get("backuptargets.longhorn.io", "default", LH)
    require(backup["status"]["available"] is True and
            backup["spec"]["backupTargetURL"] == "s3://cooked-k8s@us-east-005/longhorn",
            "default backup target unavailable or changed")
    for job in BACKUPS:
        require(get("cronjob", job, LH)["spec"]["suspend"] is True, "backup schedule enabled")
    jobs = [j for j in get("jobs")["items"] if not any(
        c["type"] in ("Complete", "Failed") and c["status"] == "True"
        for c in j["status"].get("conditions", []))]
    summary = dict(writer_replicas={w: deployments[w]["spec"]["replicas"] for w in sorted(WRITERS)},
                   other_pods=len(live)-2, unfinished_jobs=len(jobs),
                   enabled_schedules=sorted(k for k, suspended in schedules.items() if not suspended))
    if strict:
        require(not any(summary["writer_replicas"].values()) and len(live) == 2
                and not jobs and all(schedules.values()), "writers or schedules not quiesced")
    return src, dst, summary


class Cluster:
    def __init__(self, context):
        require(context and run(["kubectl", "config", "current-context"]) == context,
                "context mismatch")
        self.cmd = ["kubectl", "--context", context]

    def get(self, resource, obj="", namespace="wotlk"):
        try:
            return json.loads(run(self.cmd + ["-n", namespace, "get", resource]
                                  + ([obj] if obj else []) + ["-o", "json"]))
        except Stop as exc:
            raise Stop(f"reading {resource}: {exc}") from None

    def isolation(self, pod):
        # Read the local agent on each check. Never infer enforcement from the CNP.
        started = time.monotonic()
        cep = self.get("ciliumendpoints.cilium.io", name(pod))
        owners = [ref for ref in cep["metadata"]["ownerReferences"] if ref["kind"] == "Pod"]
        require(len(owners) == 1, "missing Cilium endpoint Pod owner")
        bound(owners[0], pod)
        agents = json.loads(run(self.cmd + ["-n", "kube-system", "get", "pods",
            "-l", "k8s-app=cilium", "--field-selector", "spec.nodeName=" + pod["spec"]["nodeName"],
            "-o", "json"]))["items"]
        require(len(agents) == 1 and not agents[0]["metadata"].get("deletionTimestamp"),
                "need one node-local Cilium agent")
        cmd = self.cmd + ["-n", "kube-system", "exec", name(agents[0]), "-c", "cilium-agent",
                          "--", "cilium-dbg"]
        number = str(int(cep["status"]["id"]))
        query = cmd + ["endpoint", "get", number, "-o", "json"]
        before, = json.loads(run(query))
        table = run(cmd + ["bpf", "policy", "get", number, "-n"])
        after, = json.loads(run(query))
        for endpoint in (before, after):
            realised(endpoint, cep["status"], pod, table)
        require(before["status"]["policy"]["realized"]["policy-revision"] ==
                after["status"]["policy"]["realized"]["policy-revision"]
                and self.get("ciliumendpoints.cilium.io", name(pod))["metadata"]["uid"] == cep["metadata"]["uid"]
                and time.monotonic() - started <= 60,
                "stale or changed Cilium endpoint during BPF readback")

    def remote(self, pod, command, app=False):
        # Never interpolate credentials or SQL into exec requests / audit logs.
        password = "MYSQL_PASSWORD" if app else "MYSQL_ROOT_PASSWORD"
        script = 'export MYSQL_PWD="${' + password + ':?}"; exec "$@"'
        return self.cmd + ["-n", "wotlk", "exec", "-i", pod, "-c", "mysql",
                           "--", "sh", "-ec", script, "sh", *command]

    def client(self, pod, app=False):
        return self.remote(pod, ["timeout", "-k", "5", str(STREAM_LIMIT), "mysql",
                                 "--no-defaults", "--unbuffered", "--protocol=socket",
                                 "--binary-mode", "--skip-reconnect", "-N", "-B",
                                 "-uwow" if app else "-uroot"], app)

    def sql(self, pod, query, app=False, raw=False):
        return run(self.client(pod, app) + (["--raw"] if raw else []), (query + ";\n").encode())

    def server(self, pod, target, strict):
        server, version, isolated, datadir, pool, gtid, log, expiry = self.sql(
            pod, "SELECT @@server_uuid,@@version,@@skip_networking,@@datadir,"
            "@@innodb_buffer_pool_size,@@gtid_mode,@@log_bin,@@binlog_expire_logs_seconds"
        ).split("\t")
        require(str(uuid.UUID(server)) == server and version == "8.0.46" and isolated == str(int(target))
                and datadir == "/var/lib/mysql/" and int(pool) == 3 * GIB
                and (gtid, log, expiry) == ("OFF", "1", "86400"), "unexpected MySQL configuration")
        sessions = int(self.sql(pod, "SELECT COUNT(*) FROM information_schema.processlist "
                                "WHERE ID<>CONNECTION_ID() AND USER<>'event_scheduler'"))
        require(not (target or strict) or sessions == 0, "other MySQL connections")
        require(self.sql(pod, "SELECT COUNT(*) FROM information_schema.events WHERE STATUS='ENABLED'") == "0",
                "enabled database events require separate review")
        if target:
            require(self.sql(pod, "SELECT " + SOCKET_ONLY) == "1", "X Plugin or TCP listener active")
        available = run(self.remote(pod, ["df", "-Pk", "/var/lib/mysql"])).splitlines()[-1]
        return server, sessions, int(available.split()[-3]) * 1024

    def account(self, pod):
        users = self.sql(pod, "SELECT CONCAT(user,'@',host) FROM mysql.user "
                         "WHERE user NOT IN ('mysql.sys','mysql.session','mysql.infoschema') "
                         "ORDER BY user,host").splitlines()
        require(users == ["root@%", "root@localhost", "wow@%"], "unexpected account inventory")
        require(self.sql(pod, "SELECT CURRENT_USER()", True) == "wow@%", "application login mismatch")
        grants = {}
        for user in users:
            account = "'%s'@'%s'" % tuple(user.split("@"))
            grants[user] = sorted(self.sql(pod, "SHOW GRANTS FOR " + account, raw=True).splitlines())
            require(grants[user], "missing grants")
        # SHOW CREATE can return a printable salt even in hex display mode.
        # Use explicit HEX for the authentication string and retain account options.
        auth = self.sql(pod, "SELECT HEX(authentication_string) FROM mysql.user "
                        "WHERE user='wow' AND host='%' AND plugin='caching_sha2_password'")
        ddl = self.sql(pod, "SHOW CREATE USER 'wow'@'%'")
        _, sep, options = ddl.rpartition(" REQUIRE NONE ")
        require(re.fullmatch("[0-9A-F]{140}", auth) and sep
                and re.search(r"\bACCOUNT UNLOCK\b", options) and ";" not in options, "unsupported application account")
        create = f"CREATE USER `wow`@`%` IDENTIFIED WITH 'caching_sha2_password' AS 0x{auth} REQUIRE NONE {options}"
        return dict(grants=grants, create=create)

    def position(self):
        fields = self.sql(SOURCE, "SHOW MASTER STATUS").split("\t")
        require(len(fields) >= 2 and int(fields[1]) > 0, "missing binlog position")
        return fields[:2]

    def inspect(self, strict, populated=False):
        src, dst, report = workloads(self.get, strict)
        self.isolation(dst)
        self.target = name(dst)
        identities = []
        accounts = []
        size = int(self.sql(SOURCE, "SELECT SUM(DATA_LENGTH+INDEX_LENGTH) FROM information_schema.tables "
                            "WHERE TABLE_SCHEMA" + IN_APP))
        require(size > 0, "empty application inventory")
        for target, obj in enumerate([src, dst]):
            pod = name(obj)
            mount(obj, target)
            server, sessions, free = self.server(pod, target, strict)
            identities.append([obj["metadata"]["uid"], server])
            schemas = set(self.sql(pod, "SHOW DATABASES").splitlines())
            expected = SYSTEM if target and not populated else SYSTEM.union(SCHEMAS)
            require(schemas == expected, "unexpected schemas or nonempty destination. Recovery review required")
            accounts.append(self.account(pod))
            reserve = 2 * GIB + (4 * size if target and not populated else 0)
            require(free >= reserve, "insufficient MySQL filesystem space")
            metrics = storage(self.get, obj, target, reserve)
            report["target" if target else "source"] = dict(metrics, sessions=sessions, free_bytes=free)
        require(identities[0][1] != identities[1][1], "duplicate MySQL server identity")
        a, b = accounts
        for user in ("root@%", "root@localhost"):
            require(a["grants"][user] == b["grants"][user], "administrative grants differ")
        if populated:
            require(a == b, "application authentication or grants differ")
        else:
            require(b["grants"]["wow@%"] == ["GRANT USAGE ON *.* TO `wow`@`%`"],
                    "unexpected staging privileges")
        if strict:
            # Storage reads can take time. Check again close to the operation.
            current = workloads(self.get, True)[:2]
            for i, obj in enumerate(current):
                require(obj["metadata"]["uid"] == identities[i][0]
                        and self.server(name(obj), i, True)[0] == identities[i][1],
                        "database identity changed during checks")
            self.isolation(current[1])
        report["allocated_app_bytes"] = size
        return identities, a, report

    def inventory(self, pod, check=False, summary=False):
        tables = self.sql(pod, "SELECT TABLE_SCHEMA,TABLE_NAME,IFNULL(ENGINE,'VIEW') "
                          "FROM information_schema.tables WHERE TABLE_SCHEMA" + IN_APP +
                          " ORDER BY TABLE_SCHEMA,TABLE_NAME").splitlines()
        engines = [line.split("\t")[2] for line in tables]
        require(engines.count("InnoDB") == 522 and engines.count("MyISAM") == 5
                and set(engines) <= {"InnoDB", "MyISAM", "VIEW"}, "table baseline changed")
        if summary:
            return {"tables": tables}
        definitions = [f"SHOW CREATE DATABASE `{db}`" for db in SCHEMAS]
        base = []
        for line in tables:
            db, table, engine = line.split("\t")
            identifier = qualified(db, table)
            definitions.append("SHOW CREATE TABLE " + identifier)
            if engine != "VIEW":
                base.append(identifier)
        for kind, column in [("ROUTINES", "ROUTINE"), ("TRIGGERS", "TRIGGER"), ("EVENTS", "EVENT")]:
            category = "ROUTINE_TYPE" if kind == "ROUTINES" else repr(column)
            rows = self.sql(pod, f"SELECT {category},{column}_SCHEMA,{column}_NAME "
                            f"FROM information_schema.{kind} WHERE {column}_SCHEMA" + IN_APP +
                            " ORDER BY 1,2,3")
            for row in rows.splitlines():
                typ, db, obj = row.split("\t")
                require(typ in {"FUNCTION", "PROCEDURE", "TRIGGER", "EVENT"}, "unknown object")
                definitions.append(f"SHOW CREATE {typ} " + qualified(db, obj))
        ddl = self.sql(pod, ";\n".join(definitions)).splitlines()
        require(len(ddl) == len(definitions), "incomplete definitions")
        # SHOW CREATE TRIGGER includes the local creation timestamp in its last column.
        for i, statement in enumerate(definitions):
            if statement.startswith("SHOW CREATE TRIGGER "):
                require(ddl[i].count("\t") == 6, "unexpected trigger definition")
                ddl[i] = ddl[i].rsplit("\t", 1)[0]
        counts = self.sql(pod, ";\n".join("SELECT COUNT(*) FROM " + t for t in base)).splitlines()
        require(len(counts) == len(base) and all(c.isdigit() for c in counts), "incomplete counts")
        if check:
            result = self.sql(pod, "CHECK TABLE " + ",".join(base)).splitlines()
            require(len(result) == len(base) and all(row.endswith("\tcheck\tstatus\tOK")
                    for row in result), "native table check failed")
        return dict(tables=tables, ddl=ddl, counts=counts)


def qualified(db, obj):
    require(db in SCHEMAS and re.fullmatch(r"[A-Za-z0-9_$]+", obj), "unexpected object name")
    return f"`{db}`.`{obj}`"


def digest(path):
    with path.open("rb") as f:
        h = hashlib.sha256()
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
        return h.hexdigest()


def validate(path, inventory):
    # Read through EOF (including gzip CRC/trailer), even after seeing the footer.
    found = set()
    schemas = set()
    db = last = None
    with gzip.open(path, "rb") as f:
        for line in f:
            if line.startswith(b"USE `"):
                db = line.split(b"`")[1].decode()
                schemas.add(db)
            if line.startswith(b"CREATE TABLE `"):
                found.add((db, line.split(b"`")[1].decode()))
            if line.strip():
                last = line
    expected = {tuple(row.split("\t")[:2]) for row in inventory["tables"] if not row.endswith("\tVIEW")}
    require(last and last.startswith(b"-- Dump completed on ") and schemas == set(SCHEMAS)
            and found == expected, "incomplete logical dump")


STREAM_LIMIT = 1800

# kubectl disconnect alone does not guarantee remote process termination. The
# watchdog also handles lost transport, local SIGKILL and blocked output.
DUMP_WATCH = """
set -u
exec 3<&0
"$@" </dev/null &
dump=$!
trap 'kill -KILL "$dump" 2>/dev/null || :' TERM HUP INT
(
    while read -r -t 15 tick <&3 && [ "$tick" = keepalive ]; do :; done
    kill -KILL "$dump" 2>/dev/null || :
) &
watch=$!
wait "$dump"
rc=$?
kill "$watch" 2>/dev/null || :
wait "$watch" 2>/dev/null || :
exit "$rc"
"""


def dump_command():
    return ["timeout", "-k", "5", str(STREAM_LIMIT), "bash", "-c", DUMP_WATCH, "dump", *DUMP]


def heartbeat(pipe, done):
    try:
        while not done.wait(2):
            os.write(pipe.fileno(), b"keepalive\n")
    except (OSError, ValueError):
        pass  # The stream exit status and dump footer are checked independently.


@contextmanager
def stream(cmd, operation, deadline=STREAM_LIMIT + 10):
    def expired(*_):
        raise Stop(operation + " timed out. Check session and lock release before recovery review")

    previous = signal.signal(signal.SIGALRM, expired)
    try:
        with sp.Popen(cmd, stdin=sp.PIPE, stdout=sp.PIPE, stderr=sp.DEVNULL) as proc:
            done = threading.Event()
            if operation == "export":
                threading.Thread(target=heartbeat, args=(proc.stdin, done), daemon=True).start()
            signal.setitimer(signal.ITIMER_REAL, deadline)
            try:
                yield proc
            finally:
                signal.setitimer(signal.ITIMER_REAL, 0)
                done.set()
                if proc.poll() is None:
                    # Close the control pipe first so the remote watchdog can reap the dump.
                    if operation == "export":
                        proc.stdin.close()
                    else:
                        proc.terminate()
                    try:
                        proc.wait(timeout=3)
                    except sp.TimeoutExpired:
                        proc.kill()
                        proc.wait(timeout=3)
    finally:
        signal.signal(signal.SIGALRM, previous)


def capture(cmd, path, inventory):
    with stream(cmd, "export") as p:
        with path.open("xb") as sink:
            with gzip.GzipFile(fileobj=sink, mode="wb") as f:
                shutil.copyfileobj(p.stdout, f, 1 << 20)
            sink.flush()
            os.fsync(sink.fileno())
        require(p.wait() == 0, "mysqldump or transport failed")
    checksum = digest(path)
    validate(path, inventory)
    require(digest(path) == checksum, "archive checksum changed")
    return checksum


def write(path, obj):
    with path.open("x") as f:
        json.dump(obj, f, sort_keys=True)
        f.flush()
        os.fsync(f.fileno())
    fd = os.open(path.parent, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def private(path):
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid()
            and not info.st_mode & 0o077 and info.st_nlink == 1, "unsafe artifact")


def restore(cluster, archive, state):
    # The server itself must pass the guard in the SAME session that consumes SQL.
    # PREPARE fails on invalid SQL. Batch mode aborts on error and never reconnects.
    server = str(uuid.UUID(state["ids"][1][1]))
    require(cluster.target.startswith(STAGING + "-") and server != state["ids"][0][1],
            "refusing production identity")
    # Use the first real schema as the durable target-side fence. Do not use
    # IF NOT EXISTS here. The dump itself emits CREATE DATABASE IF NOT EXISTS.
    first = state["inventory"]["ddl"][0].split("\t", 1)[1]
    require(first.startswith("CREATE DATABASE `acore_auth`") and ";" not in first,
            "missing original acore_auth definition")
    guard = f"""SET @gate=IF(@@server_uuid='{server}' AND {SOCKET_ONLY}
        AND GET_LOCK('wotlk-import-{server}',0)=1
        AND (SELECT COUNT(*) FROM information_schema.schemata
             WHERE schema_name NOT IN ('mysql','sys','performance_schema','information_schema'))=0,
        'DO 1','ABORT WRONG TARGET');
PREPARE gated FROM @gate;
EXECUTE gated;
{first};
SELECT 1;
"""
    account = state["account"]
    alter = account["create"].replace("CREATE USER ", "ALTER USER ", 1)
    grants = account["grants"]["wow@%"]
    require(all(re.fullmatch(r"GRANT .+ TO `wow`@`%`( WITH GRANT OPTION)?", g)
                and ";" not in g for g in grants), "unsupported grants")
    token = uuid.uuid4().hex
    suffix = ";\n".join([alter, *grants, f"SELECT '{token}'"]) + ";\n"
    with gzip.open(archive, "rb") as sql, stream(cluster.client(cluster.target), "import") as p:
        p.stdin.write(guard.encode())
        p.stdin.flush()
        require(p.stdout.readline() == b"1\n",
                "target identity, import lock or schema fence rejected. Recovery review required")
        shutil.copyfileobj(sql, p.stdin, 1 << 20)
        p.stdin.write(("\n" + suffix).encode())
        p.stdin.close()
        require(p.stdout.readline() == f"{token}\n".encode() and not p.stdout.read(1) and p.wait() == 0,
                "incomplete import. Preserve target and markers for explicit recovery review")


def migrate(args):
    os.umask(0o077)
    folder = args.directory.absolute()
    stage = args.stage
    if stage == "preflight":
        folder.mkdir(mode=0o700)
    mode = folder.lstat()
    require(stat.S_ISDIR(mode.st_mode) and not mode.st_mode & 0o077 and mode.st_uid == os.getuid()
            and not os.getenv("KUBERNETES_SERVICE_HOST")
            and not any((p / ".git").exists() for p in (folder.resolve(), *folder.resolve().parents)),
            "use a private off-cluster directory outside Git")
    review = folder / "grants.json"
    archive = folder / "schemas.sql.gz"
    manifest = folder / "export.json"
    started = folder / "import.started"
    complete = folder / "import.complete"
    cluster = Cluster(args.context)
    if stage == "preflight":
        _, account, report = cluster.inspect(False)
        report["tables"] = len(cluster.inventory(SOURCE, summary=True)["tables"])
        write(review, account["grants"])
        return report

    require(args.writers_confirmed, "independent writer confirmation required")
    private(review)
    require(args.grants_sha256 == digest(review), "review exact grants first")
    if stage == "export":
        require(not any(p.exists() for p in (started, complete, archive, manifest)), "use a fresh capture")
        position = cluster.position()
        ids, account, report = cluster.inspect(True)
        require(json.loads(review.read_text()) == account["grants"], "grants changed")
        inventory = cluster.inventory(SOURCE)
        require(shutil.disk_usage(folder).free >= 4 * report["allocated_app_bytes"] + GIB,
                "insufficient off-cluster space")
        require(cluster.inspect(True)[:2] == (ids, account) and cluster.position() == position,
                "capture prerequisites changed")
        partial = folder / "schemas.partial.gz"
        checksum = capture(cluster.remote(SOURCE, dump_command()), partial, inventory)
        require(cluster.inspect(True)[:2] == (ids, account) and cluster.position() == position,
                "source moved during export")
        partial.rename(archive)
        write(manifest, dict(ids=ids, account=account, context=args.context, position=position,
                             inventory=inventory, sha256=checksum))
        return dict(export_sha256=digest(manifest), archive_sha256=checksum)

    private(manifest)
    private(archive)
    require(digest(manifest) == args.export_sha256, "untrusted export manifest")
    state = json.loads(manifest.read_text())
    require(state["context"] == args.context and state["account"]["grants"] == json.loads(review.read_text())
            and digest(archive) == state["sha256"], "context, grants or archive mismatch")
    validate(archive, state["inventory"])
    if stage == "import":
        require(args.approve_import == NEW and not started.exists() and not complete.exists(),
                "approval missing or prior attempt. Explicit recovery review required")
    else:
        for marker in (started, complete):
            private(marker)
            require(json.loads(marker.read_text()) == args.export_sha256, "incomplete import")

    def unchanged(populated):
        ids, account, report = cluster.inspect(True, populated)
        require(ids == state["ids"] and account == state["account"] and cluster.position() == state["position"],
                "capture stale, server changed or writes resumed")
        return report

    unchanged(stage == "verify")
    if stage == "import":
        write(started, args.export_sha256)
        restore(cluster, archive, state)
        unchanged(True)
        write(complete, args.export_sha256)
        return {"import_acknowledged": True, "verification_pending": True}

    for pod in (SOURCE, cluster.target):
        require(cluster.inventory(pod, check=True) == state["inventory"], "definition or count mismatch")
    report = unchanged(True)
    report.update(verified_at=datetime.now(timezone.utc).isoformat(), verified_tables=527,
                  schemas=4, native_checks=True, grants_and_login=True,
                  definitions_and_exact_counts=True, archive_sha256=state["sha256"],
                  cutover_authorized=False)
    write(folder / "acceptance.json", report)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=["preflight", "export", "import", "verify"])
    parser.add_argument("directory", type=Path, help="new private directory on encrypted off-cluster storage")
    parser.add_argument("--context", required=True)
    parser.add_argument("--writers-confirmed", action="store_true",
                        help="independently verified all writers, external clients and jobs are stopped")
    parser.add_argument("--grants-sha256", help="SHA256 of privately reviewed grants.json")
    parser.add_argument("--export-sha256", help="trusted export.json SHA256 from capture")
    parser.add_argument("--approve-import", help="exact approved replacement PV")
    args = parser.parse_args()
    try:
        print(json.dumps(migrate(args), sort_keys=True))
    except Stop as exc:
        sys.exit(f"STOP during {args.stage}: {exc}")
    except KeyboardInterrupt:
        sys.exit("STOP: interrupted. Check lock release and preserve the target for recovery review")
    except Exception as exc:
        sys.exit(f"STOP: {type(exc).__name__} during {args.stage}. "
                 "Check evidence format and local storage. Preserve attempts for recovery review")


if __name__ == "__main__":
    main()
