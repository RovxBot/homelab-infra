"""Offline renderer for #2498. No cluster access. Keep all output private."""
import json
import os
from pathlib import Path
import re
import runpy
import sys

import yaml

from wotlk_mysql_migration import IMAGE, NEW

STAGING = Path(__file__).resolve().parents[1] / "apps/wotlk/mysql-staging"
complete_backup = runpy.run_path(str(Path(__file__).with_name("longhorn-retire-backup-history.py")))["complete_backup"]
PROBE = "busybox:1.38.0@sha256:a46257e06c82ad85242d0d38077d0a52d9896389ca60a1a59d3463db586e5fa4"
START = """cd /var/lib/mysql
test -s auto.cnf && test -s ibdata1 && test -d mysql || exit 1
exec mysqld --user=mysql --datadir=/var/lib/mysql --socket=/tmp/verify.sock \\
  --pid-file=/tmp/verify.pid --skip-networking --mysqlx=0 \\
  --event-scheduler=DISABLED --skip-replica-start --super-read-only=ON
"""


def render(run, backup, snapshot, backup_uid, snapshot_uid):
    if not re.fullmatch(r"wotlk-b2-2498-[0-9]{8}t[0-9]{6}z-[a-f0-9]{12}", run):
        raise ValueError("invalid run")
    status = complete_backup(backup, NEW)
    for obj, uid in ((backup, backup_uid), (snapshot, snapshot_uid)):
        meta = obj["metadata"]
        if not uid or meta["uid"] != uid or meta.get("deletionTimestamp") or meta["namespace"] != "longhorn-system":
            raise ValueError("identity mismatch")
    if (snapshot["metadata"]["name"] != status["snapshotName"] or snapshot["spec"]["volume"] != NEW
            or snapshot["status"]["readyToUse"] is not True or snapshot["status"].get("markRemoved")
            or snapshot["status"]["creationTime"] != status["snapshotCreatedAt"]
            or int(status["volumeSize"]) != 20 << 30):
        raise ValueError("invalid capture")
    labels = {"homelab.cooked.beer/b2-run": run}
    policy = yaml.safe_load((STAGING / "networkpolicy.yaml").read_text())
    policy["spec"]["endpointSelector"]["matchLabels"] = labels
    sc, pvc = yaml.safe_load_all((STAGING / "storage.yaml").read_text())
    sc["parameters"].update(fromBackup=status["url"], backupTargetName="default",
                            restoreVolumeRecurringJob="disabled")
    pvc["spec"]["storageClassName"] = run
    spec = yaml.safe_load((STAGING / "mysql.yaml").read_text())["spec"]["template"]["spec"]
    container, = spec["containers"]
    if container["image"] != IMAGE:
        raise ValueError("image changed")
    for key in ("startupProbe", "readinessProbe", "livenessProbe"):
        del container[key]
    container["env"] = [entry for entry in container["env"] if "valueFrom" in entry]
    container.update(command=["/bin/bash", "-ec"], args=[START])
    spec["volumes"][1]["persistentVolumeClaim"]["claimName"] = run
    spec.update(restartPolicy="Never", terminationGracePeriodSeconds=300)
    verifier = dict(apiVersion="v1", kind="Pod", spec=spec)
    probe = dict(apiVersion="v1", kind="Pod", spec=dict(
        automountServiceAccountToken=False, enableServiceLinks=False, restartPolicy="Never",
        containers=[dict(name="probe", image=PROBE, command=["httpd", "-f", "-p", "8080"],
                         resources=dict(requests=dict(cpu="10m", memory="16Mi"),
                                        limits=dict(cpu="100m", memory="32Mi")))]))
    objects = dict(policy=policy, probe=probe, sc=sc, pvc=pvc, verifier=verifier)
    for key, obj in objects.items():
        obj["metadata"] = dict(name=run + ("-probe" if key == "probe" else ""), labels=labels)
        if key != "sc":
            obj["metadata"]["namespace"] = "wotlk"
    return objects


if __name__ == "__main__":
    os.umask(0o077)
    try:
        directory, run, backup_uid, snapshot_uid = sys.argv[1:]
        root = Path(directory)
        objects = render(run, *(json.loads((root / f"{key}.json").read_text())
                                for key in ("backup", "snapshot")), backup_uid, snapshot_uid)
        for key, obj in objects.items():
            with (root / f"{key}.json").open("x") as output:
                json.dump(obj, output)
    except Exception:
        sys.exit("Restore rendering refused. Check private inputs and unused output paths.")
