"""Run the #2644 commit benchmark against an approved, socket-only B2 restore."""
import argparse
from concurrent.futures import ThreadPoolExecutor, wait
import json
import math
from pathlib import Path
import re
import sys
import time
import uuid

from scripts.wotlk_mysql_migration import IMAGE, NEW, OLD, SOCKET_ONLY, Stop, require, run


CANDIDATE = "mysql:8.4.13.1@sha256:40cbe63f35f4ebcf8261d4bf3eceabce8a7d0043fef38b36315206a0c91a60ea"
NAMESPACE = "wotlk"
STAGING = "wotlk-mysql-staging"
LABEL = "homelab.cooked.beer/wotlk-mysql-staging"
RESTORE = r"wotlk-b2-2498-[0-9]{8}t[0-9]{6}z-[a-f0-9]{12}"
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


def verify_binding(get, claim_name, claim_uid):
    require(re.fullmatch(RESTORE, claim_name), "expected a unique B2 restore claim")
    claim = get("pvc", claim_name)
    prod = get("pvc", "wotlk-mysql-data")
    pv = get("pv", claim["spec"]["volumeName"], namespace=None)
    prod_pv = get("pv", prod["spec"]["volumeName"], namespace=None)
    ref = pv["spec"]["claimRef"]
    csi = pv["spec"]["csi"]
    handle = csi["volumeHandle"]
    require(not claim["metadata"].get("deletionTimestamp")
            and not pv["metadata"].get("deletionTimestamp")
            and claim["status"]["phase"] == pv["status"]["phase"] == "Bound"
            and claim["metadata"]["uid"] == ref["uid"] == claim_uid
            and ref["namespace"] == NAMESPACE and ref["name"] == claim_name
            and claim["spec"]["storageClassName"] == claim_name
            and pv["spec"]["persistentVolumeReclaimPolicy"] == "Retain"
            and csi["driver"] == "driver.longhorn.io"
            and handle == f"pvc-{claim_uid}" == pv["metadata"]["name"]
            and handle not in (OLD, NEW, prod_pv["spec"]["csi"]["volumeHandle"]),
            "restore binding is not independent")
    volume = get("volumes.longhorn.io", handle, namespace="longhorn-system")
    source = volume["spec"]
    storage_class = get("storageclass", claim_name, namespace=None)
    require(source["fromBackup"] and source["fromBackup"] == storage_class["parameters"]["fromBackup"]
            and storage_class["parameters"]["restoreVolumeRecurringJob"] == "disabled" and source["numberOfReplicas"] == 3
            and source["dataEngine"] == "v1" and volume["status"]["robustness"] == "healthy",
            "restore volume is not healthy with three replicas")
    return handle


class Staging:
    def __init__(self, context, pod, pod_uid, claim, claim_uid):
        self.kubectl = ["kubectl", f"--context={context}"]
        self.pod, self.uid = pod, pod_uid
        self.claim, self.claim_uid = claim, claim_uid

    def get(self, kind, *selection, namespace=NAMESPACE):
        options = ["-n", namespace] if namespace else []
        return json.loads(run([*self.kubectl, *options, "get", kind, *selection, "-o", "json"]))

    def verify(self):
        pod = self.get("pod", self.pod)
        meta, spec = pod["metadata"], pod["spec"]
        require(meta["uid"] == self.uid and meta["name"].startswith(STAGING + "-")
                and not meta.get("deletionTimestamp") and meta["labels"].get(LABEL) == "restore"
                and spec["automountServiceAccountToken"] is False and spec["enableServiceLinks"] is False
                and not spec.get("hostNetwork") and not spec.get("initContainers")
                and not spec.get("ephemeralContainers"), "expected the reviewed staging Pod")
        container, = spec["containers"]
        status, = pod["status"]["containerStatuses"]
        mounts = {m["mountPath"]: m for m in container["volumeMounts"]}
        volumes = {v["name"]: v for v in spec["volumes"]}
        data = mounts["/var/lib/mysql"]
        config = mounts["/etc/mysql/conf.d"]
        require(container["name"] == status["name"] == "mysql" and status["ready"]
                and container["image"] in (IMAGE, CANDIDATE)
                and data.get("subPath") == "mysql" and not data.get("subPathExpr")
                and volumes[data["name"]]["persistentVolumeClaim"]["claimName"] == self.claim
                and sum("persistentVolumeClaim" in v for v in volumes.values()) == 1
                and config["readOnly"]
                and volumes[config["name"]]["configMap"]["name"] == STAGING + "-config",
                "unexpected staging mounts or image")
        handle = verify_binding(self.get, self.claim, self.claim_uid)
        replicas = self.get("replicas.longhorn.io", "-l", f"longhornvolume={handle}",
                            namespace="longhorn-system")["items"]
        nodes = [replica["spec"]["nodeID"] for replica in replicas if replica["spec"]["active"]
                 and replica["status"]["currentState"] == "running" and replica["spec"]["healthyAt"]
                 and not replica["spec"]["failedAt"]]
        require(len(nodes) == len(set(nodes)) == 3 and all(nodes),
                "expected three healthy staging replicas on distinct nodes")
        return {"node": spec["nodeName"], "replica_nodes": sorted(nodes),
                "restore_handle": handle, "image": container["image"]}

    def exec(self, *args):
        return [*self.kubectl, "-n", NAMESPACE, "exec", "-i", self.pod, "-c", "mysql", "--", *args]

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
    for key in ("context", "pod", "pod-uid", "claim", "claim-uid"):
        parser.add_argument("--" + key, required=True)
    parser.add_argument("--clients", type=int, default=8)
    parser.add_argument("--transactions", type=int, default=2000, help="per client")
    parser.add_argument("--warmup", type=int, default=200, help="per client")
    parser.add_argument("--auction-exclusions", type=Path, help="private JSON array of auction bot GUIDs")
    args = parser.parse_args()
    try:
        require(1 <= args.clients <= 32 and 100 <= args.transactions <= 20000
                and 0 <= args.warmup <= 1000, "invalid workload size")
        target = Staging(args.context, args.pod, args.pod_uid, args.claim, args.claim_uid)
        report = (auction(target, json.loads(args.auction_exclusions.read_text()))
                  if args.auction_exclusions else benchmark(target, args.clients, args.transactions, args.warmup))
        print(json.dumps(report, indent=2))
    except (Stop, KeyError, ValueError, IndexError, TypeError, OSError) as error:
        sys.exit(str(error) if isinstance(error, Stop) else "Benchmark stopped on unexpected staging evidence")


if __name__ == "__main__":
    main()
