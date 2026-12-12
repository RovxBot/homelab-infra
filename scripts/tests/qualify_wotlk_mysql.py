"""Opt-in Linux qualification. python3 -m scripts.tests.qualify_wotlk_mysql OCI_BLOB_DIRECTORY

Use the flat sha256 blob directory for IMAGE (index, linux/amd64 manifest and
gzip layers). No Docker socket, cluster configuration, network or host DB.
"""
from contextlib import contextmanager, ExitStack
import json
import os
from pathlib import Path
import secrets
import subprocess as sp
import sys
from tempfile import TemporaryDirectory
import time
from unittest.mock import patch

from scripts import wotlk_mysql_migration as m


def unpack(cache, root):
    def blob(digest):
        path = cache / digest.removeprefix("sha256:")
        m.require("sha256:" + m.digest(path) == digest, "OCI digest mismatch")
        return path

    index = json.loads(blob(m.IMAGE.split("@")[1]).read_bytes())
    entry, = [x for x in index["manifests"] if x["platform"]["architecture"] == "amd64"
              and x["platform"]["os"] == "linux"]
    manifest = json.loads(blob(entry["digest"]).read_bytes())
    root.mkdir()
    for layer in manifest["layers"]:
        path = blob(layer["digest"])
        sp.run(["chmod", "-R", "u+w", root], check=True)
        sp.run(["tar", "--no-same-owner", "--exclude=dev/*", "-xf", path, "-C", root], check=True)


class Local(m.Cluster):
    def __init__(self, root):
        self.cmd = []
        self.root = root
        self.target = m.STAGING + "-synthetic"

    def container(self, pod):
        return ["bwrap", "--unshare-all", "--die-with-parent", "--ro-bind", str(self.root), "/",
                "--dev", "/dev", "--proc", "/proc", "--tmpfs", "/tmp", "--bind",
                str(self.root.parent / pod), "/var/lib/mysql",
                "--setenv", "PATH", "/usr/bin:/usr/sbin"]

    def remote(self, pod, command, app=False):
        cmd = super().remote(pod, command, app)
        return self.container(pod) + cmd[cmd.index("--") + 1:]

    @contextmanager
    def server_container(self, pod):
        directory = self.root.parent / pod
        directory.mkdir()
        cmd = self.container(pod) + ["mysqld", "--no-defaults", "--datadir=/var/lib/mysql",
              "--socket=/var/lib/mysql/mysql.sock", "--pid-file=/var/lib/mysql/test.pid",
              "--secure-file-priv=NULL", "--innodb-buffer-pool-size=3G",
              "--binlog-expire-logs-seconds=86400", "--skip-name-resolve"]
        if pod != m.SOURCE:
            cmd += ["--skip-networking", "--mysqlx=0"]
        sp.run(cmd + ["--initialize-insecure"], check=True, timeout=90, stderr=sp.DEVNULL)
        proc = sp.Popen(cmd, stderr=sp.DEVNULL)
        try:
            for _ in range(300):
                if (directory / "mysql.sock").exists():
                    break
                m.require(proc.poll() is None, "disposable MySQL startup failed")
                time.sleep(.1)
            bootstrap = f"""ALTER USER 'root'@'localhost' IDENTIFIED BY '{self.admin}';
                CREATE USER 'root'@'%' IDENTIFIED BY '{self.admin}';
                CREATE USER 'wow'@'%' IDENTIFIED BY '{self.app}';"""
            m.run(self.container(pod) + ["mysql", "--no-defaults", "--protocol=socket", "-uroot"],
                  bootstrap.encode())
            yield
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except sp.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)


def rejected(action):
    try:
        action()
    except m.Stop:
        return
    raise AssertionError("unsafe restore accepted")


def qualify(db, folder):
    src, dst = m.SOURCE, db.target
    ids = [[pod, db.server(pod, pod != src, True)[0]] for pod in (src, dst)]
    seed = []
    for schema in m.SCHEMAS:
        seed += [f"CREATE DATABASE {schema}", f"GRANT SELECT,INSERT ON {schema}.* TO 'wow'@'%'"]
    for i in range(527):
        table = f"{m.SCHEMAS[i % 4]}.fixture_{i}"
        engine = "MyISAM" if i < 5 else "InnoDB"
        seed += [f"CREATE TABLE {table} (n INT PRIMARY KEY, value BLOB) ENGINE={engine}",
                 f"INSERT INTO {table} VALUES (1,0x0001FF),(2,0xCAFE)"]
    db.sql(src, ";\n".join(seed))
    db.sql(src, "ALTER TABLE acore_auth.fixture_0 MODIFY value LONGBLOB;"
           "UPDATE acore_auth.fixture_0 SET value=REPEAT('A',1048576) WHERE n=1")
    # Fill the output pipe without consuming it, then disconnect the control
    # channel while the remote client still owns its global read lock.
    locks = ("SELECT COUNT(*) FROM performance_schema.metadata_locks WHERE OBJECT_TYPE='GLOBAL' "
             "AND LOCK_TYPE='SHARED' AND LOCK_STATUS='GRANTED'")
    with sp.Popen(db.remote(src, m.dump_command()), stdin=sp.PIPE, stdout=sp.PIPE,
                  stderr=sp.DEVNULL) as stalled:
        try:
            for _ in range(50):
                if int(db.sql(src, locks)):
                    break
                time.sleep(.05)
            else:
                raise AssertionError("no global read lock observed")
            stalled.stdin.close()
            m.require(stalled.wait(timeout=5) != 0, "stalled dump did not abort")
        finally:
            if stalled.poll() is None:
                stalled.kill()
    m.require(db.sql(src, locks) == "0", "lingering global read lock")
    print("PASS interrupted stalled mysqldump released the observed global read lock")
    account = db.account(src)
    m.require(db.account(dst)["create"] != account["create"], "expected distinct synthetic salts")
    inventory = db.inventory(src, check=True)
    archive = folder / "logical.gz"
    state = dict(ids=ids, inventory=inventory, account=account)
    m.capture(db.remote(src, m.dump_command()), archive, inventory)
    print("PASS pinned MySQL 8.0.46, 522 InnoDB + 5 MyISAM, locked capture and native source checks")

    def restore():
        m.restore(db, archive, state)

    def unchanged():
        return db.sql(dst, "SHOW DATABASES"), db.account(dst), db.sql(dst, "SHOW MASTER STATUS")

    before = unchanged()
    with patch.dict(state, ids=[ids[0], [dst, str(m.uuid.uuid4())]]):
        rejected(restore)
    m.require(unchanged() == before, "wrong-target mutation")
    print("PASS unexpected server UUID refused before schema, grant or binlog changes")

    with m.stream(db.client(dst), "import", deadline=15) as holder:
        holder.stdin.write(f"SELECT GET_LOCK('wotlk-import-{ids[1][1]}',0);\n".encode())
        holder.stdin.flush()
        m.require(holder.stdout.readline() == b"1\n", "could not hold import lock")
        rejected(restore)
        holder.stdin.close()
        m.require(holder.wait(timeout=5) == 0, "lock session failed")
    m.require(unchanged() == before, "concurrent import mutated an empty target")
    print("PASS same-server import lock refused competing restore on empty target")

    def interrupt(*_):
        # At the handshake the first schema must already be durable.
        m.require("acore_auth" in db.sql(dst, "SHOW DATABASES"), "missing target fence")
        rejected(restore)
        raise KeyboardInterrupt

    with patch.object(m.shutil, "copyfileobj", interrupt):
        try:
            restore()
        except KeyboardInterrupt:
            pass
        else:
            raise AssertionError("interrupt missed")
    other = folder / "different-directory"
    other.mkdir()
    m.shutil.copyfile(archive, other / archive.name)
    rejected(lambda: m.restore(db, other / archive.name, state))
    print("PASS interrupted import blocked concurrent and subsequent independent streams")
    db.target = m.STAGING + "-clean"
    with db.server_container(db.target):
        state["ids"][1] = [db.target, db.server(db.target, True, True)[0]]
        restore()
        m.require(db.account(db.target) == account, "hash, login or grant mismatch")
        m.require(db.inventory(db.target, check=True) == inventory, "definition or exact count mismatch")
        print("PASS clean restore, account hash, authentication, grants, DDL, exact counts and CHECK TABLE")


if __name__ == "__main__":
    os.umask(0o077)
    with TemporaryDirectory() as tmp, ExitStack() as stack:
        base = Path(tmp)
        unpack(Path(sys.argv[1]), base / "root")
        local = Local(base / "root")
        local.admin, local.app = secrets.token_hex(16), secrets.token_hex(16)
        stack.enter_context(patch.dict(os.environ, {"PATH": "/usr/bin:/bin",
                            "MYSQL_ROOT_PASSWORD": local.admin, "MYSQL_PASSWORD": local.app}, clear=True))
        for name in [m.SOURCE, local.target]:
            stack.enter_context(local.server_container(name))
        qualify(local, base)
