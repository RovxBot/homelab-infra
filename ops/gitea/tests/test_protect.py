import importlib.util
import pathlib
import base64
import datetime as dt
import http.server
import os
import subprocess
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
import json
from types import SimpleNamespace
from unittest.mock import Mock, patch

MODULE_PATH = pathlib.Path(__file__).resolve().parents[1] / "protect.py"
spec = importlib.util.spec_from_file_location("protect", MODULE_PATH)
protect = importlib.util.module_from_spec(spec)
spec.loader.exec_module(protect)


class BackupHealthTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = pathlib.Path(directory.name)

    def epoch(self, local_time):
        timezone = protect.ZoneInfo("Australia/Adelaide")
        return dt.datetime.fromisoformat(local_time).replace(tzinfo=timezone).timestamp()

    def probe(self, now, success=None, failed=False, space=2**31):
        marker = self.root / "backup-success.epoch"
        if success is not None:
            marker.write_text(success)
        else:
            marker.unlink(missing_ok=True)
        failure_marker = self.root / "backup-failure.epoch"
        if failed:
            failure_marker.touch()
        else:
            failure_marker.unlink(missing_ok=True)

        state = protect.Protection(self.root, {})
        request = object.__new__(protect.handler(state))
        request.path = "/backupz"
        request.reply = Mock()
        with patch.object(protect.time, "time", return_value=self.epoch(now)), patch.object(
            protect.os, "statvfs", return_value=SimpleNamespace(f_bavail=space, f_frsize=1)
        ):
            request.dispatch()
        return request.reply.call_args.args[0]

    def test_weekly_window_matches_cronjob(self):
        import yaml

        manifest = MODULE_PATH.parents[2] / "apps/gitea/backups.yaml"
        spec = next(doc["spec"] for doc in yaml.safe_load_all(manifest.read_text()) if doc["kind"] == "CronJob")
        start = protect.BACKUP_START
        weekday = (protect.BACKUP_WEEKDAY + 1) % 7
        self.assertEqual(spec["schedule"], f"{start.minute} {start.hour} * * {weekday}")
        self.assertEqual(spec["timeZone"], protect.BACKUP_TIMEZONE)
        self.assertEqual(protect.BACKUP_WINDOW_SECONDS,
                         spec["startingDeadlineSeconds"] + spec["jobTemplate"]["spec"]["activeDeadlineSeconds"])

    def test_weekly_success_expires_when_next_run_overruns_its_window(self):
        for previous, next_slot in (("2026-04-04", "2026-04-11"), ("2026-10-03", "2026-10-10"),
                                    ("2026-12-26", "2027-01-02")):
            with self.subTest(next_slot=next_slot):
                success = str(int(self.epoch(previous + "T02:28:00")))
                self.assertEqual(self.probe(next_slot + "T03:29:59", success), 200)
                self.assertEqual(self.probe(next_slot + "T03:30:00", success), 503)
                new_success = str(int(self.epoch(next_slot + "T02:28:00")))
                self.assertEqual(self.probe(next_slot + "T02:29:00", new_success), 200)

    def test_migration_off_schedule_marker_does_not_cover_missed_slot(self):
        success = str(int(self.epoch("2026-12-28T02:30:00")))
        self.assertEqual(self.probe("2026-12-30T19:30:00", success), 503)

    def test_missing_invalid_failed_and_low_space_markers_are_unhealthy(self):
        now = "2027-01-02T02:29:00"
        success = str(int(self.epoch("2027-01-02T02:28:00")))
        future = str(int(self.epoch("2027-01-02T02:30:00")))
        self.assertEqual(self.probe(now), 503)
        self.assertEqual(self.probe(now, "invalid"), 503)
        self.assertEqual(self.probe(now, future), 503)
        self.assertEqual(self.probe(now, success, failed=True), 503)
        self.assertEqual(self.probe(now, success, space=2**30), 503)


class ProtectionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = pathlib.Path(self.tmp.name)
        self.source = self.root / "source"
        self.source.mkdir()
        self.run_git("init", "-b", "main")
        self.run_git("config", "user.name", "Recovery test")
        self.run_git("config", "user.email", "test@example.invalid")
        self.commit("first")
        self.config = {"name": "example", "source": "owner/example", "default_branch": "main"}
        self.destination = self.root / "state"

    def run_git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.source), *args], stderr=subprocess.DEVNULL).decode().strip()

    def commit(self, message):
        (self.source / "file").write_text(message)
        self.run_git("add", "file")
        self.run_git("commit", "-m", message)
        return self.run_git("rev-parse", "HEAD")

    def sync(self):
        return protect.sync_repo(self.destination, self.config, str(self.source), fetch_lfs=False)

    def published(self):
        return protect.refs(self.destination / "git/example.git", "refs/heads/")

    def test_fast_forward_and_verified_independent_bundle(self):
        before = self.sync()["refs"]
        self.commit("second")
        self.sync()
        bundle = next((self.destination / "bundles/example").glob("*.bundle"))
        restored = self.root / "restored"
        subprocess.run(["git", "clone", "--branch", "main", str(bundle), str(restored)], check=True, capture_output=True)
        self.assertEqual(subprocess.check_output(["git", "-C", str(restored), "rev-parse", "HEAD"]).decode().strip(), before["refs/heads/main"])

    def test_force_push_blocks_and_retains_previous_tip(self):
        before = self.sync()["refs"]
        self.run_git("checkout", "--orphan", "replacement")
        self.commit("rewritten")
        self.run_git("branch", "-f", "main", "HEAD")
        with self.assertRaisesRegex(RuntimeError, "rewritten"):
            self.sync()
        self.assertEqual(self.published(), before)

    def test_deleted_branch_blocks(self):
        self.run_git("branch", "keep")
        before = self.sync()["refs"]
        self.run_git("branch", "-D", "keep")
        with self.assertRaisesRegex(RuntimeError, "deleted"):
            self.sync()
        self.assertEqual(self.published(), before)

    def test_retained_deleted_branch_allows_fast_forward_and_recovery(self):
        self.config["retain_deleted_branches"] = True
        self.run_git("checkout", "-b", "retired")
        retired_tip = self.commit("unmerged history")
        self.run_git("checkout", "main")
        before = self.sync()["refs"]
        self.run_git("branch", "-D", "retired")
        tip = self.commit("new main")
        result = self.sync()
        self.assertEqual(result["refs"]["refs/heads/main"], tip)
        self.assertEqual(result["refs"]["refs/heads/retired"], retired_tip)
        self.assertEqual(result["retained_deleted_branches"], {"refs/heads/retired": retired_tip})
        bundle = next((self.destination / "bundles/example").glob("*.bundle"))
        restored = self.root / "retained.git"
        subprocess.run(["git", "clone", "--mirror", str(bundle), str(restored)], check=True, capture_output=True)
        self.assertEqual(protect.refs(restored, "refs/heads/"), before)
        self.assertEqual(self.sync()["refs"], result["refs"])

    def test_retention_still_blocks_missing_default_branch(self):
        self.config["retain_deleted_branches"] = True
        before = self.sync()["refs"]
        self.run_git("checkout", "-b", "replacement")
        self.run_git("branch", "-D", "main")
        with self.assertRaisesRegex(RuntimeError, "default branch"):
            self.sync()
        self.assertEqual(self.published(), before)

    def test_retention_still_blocks_deleted_tag(self):
        self.config["retain_deleted_branches"] = True
        self.run_git("tag", "v1")
        before = self.sync()["refs"]
        self.run_git("tag", "-d", "v1")
        with self.assertRaisesRegex(RuntimeError, "deleted refs/tags/v1"):
            self.sync()
        self.assertEqual(protect.refs(self.destination / "git/example.git", "refs/tags/"),
                         {"refs/tags/v1": before["refs/tags/v1"]})

    def test_retained_branch_recreated_with_rewritten_history_blocks(self):
        self.config["retain_deleted_branches"] = True
        self.run_git("branch", "retired")
        before = self.sync()["refs"]
        self.run_git("branch", "-D", "retired")
        self.sync()
        self.run_git("checkout", "--orphan", "retired")
        self.commit("replacement history")
        with self.assertRaisesRegex(RuntimeError, "rewritten"):
            self.sync()
        self.assertEqual(self.published(), before)

    def test_changed_tag_blocks(self):
        self.run_git("tag", "v1")
        self.sync()
        self.commit("second")
        self.run_git("tag", "-f", "v1")
        with self.assertRaisesRegex(RuntimeError, "changed refs/tags/v1"):
            self.sync()

    def test_fetch_failure_preserves_refs(self):
        before = self.sync()["refs"]
        with self.assertRaises(RuntimeError):
            protect.sync_repo(self.destination, self.config, str(self.root / "missing"), fetch_lfs=False)
        self.assertEqual(self.published(), before)

    def test_failed_snapshot_prevents_publication(self):
        before = self.sync()["refs"]
        self.commit("second")
        real_git = protect.git
        def fail_bundle(repo, *args, **kwargs):
            if args[:2] == ("bundle", "verify"):
                raise RuntimeError("verification failed")
            return real_git(repo, *args, **kwargs)
        with patch.object(protect, "git", side_effect=fail_bundle):
            with self.assertRaisesRegex(RuntimeError, "verification failed"):
                self.sync()
        self.assertEqual(self.published(), before)

    def test_candidate_refs_are_not_advertised(self):
        self.sync()
        repo = self.destination / "git/example.git"
        visible = subprocess.check_output(["git", "ls-remote", str(repo)]).decode()
        self.assertNotIn("refs/candidate/", visible)

    def test_missing_required_commit_blocks_bootstrap(self):
        self.config["required_commit"] = "0" * 40
        with self.assertRaises(RuntimeError): self.sync()
        self.assertEqual(self.published(), {})

    def test_authenticated_http_clone_preserves_all_branches(self):
        for i in range(25): self.run_git("branch", "topic/branch-" + str(i))
        expected = self.sync()["refs"]
        config = {"repositories": [self.config], "owner": "owner"}
        state = protect.Protection(self.destination, config)
        with patch.dict(os.environ, {"GUARD_TOKEN": "test-token"}):
            server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), protect.handler(state))
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            self.addCleanup(server.server_close)
            try:
                header = "Authorization: Basic " + base64.b64encode(b"dr:test-token").decode()
                copy = self.root / "http-clone.git"
                result = subprocess.run(["git", "-c", "http.extraHeader=" + header,
                                         "clone", "--mirror", "http://127.0.0.1:" + str(server.server_port) + "/git/example.git", str(copy)],
                                        capture_output=True, timeout=20)
                self.assertEqual(result.returncode, 0, result.stderr.decode())
                self.assertEqual(protect.refs(copy, "refs/heads/"), expected)
            finally:
                server.shutdown()

    def test_destination_snapshot_clone_authentication_and_read_only_scope(self):
        expected = self.sync()["refs"]
        state = protect.Protection(self.destination, {"repositories": [self.config], "owner": "owner"})
        upstream_requests = []

        class Destination(protect.handler(state)):
            def authenticated(self):
                return self.headers.get("Authorization") == "Basic " + base64.b64encode(b"oauth2:test-token").decode()

            def dispatch(self):
                upstream_requests.append(self.path)
                self.path = self.path.replace("/owner/example.git/", "/git/example.git/", 1)
                return super().dispatch()

        upstream = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Destination)
        proxy = http.server.ThreadingHTTPServer(("127.0.0.1", 0), protect.handler(state))
        for server in (upstream, proxy):
            self.addCleanup(server.server_close)
            threading.Thread(target=server.serve_forever, daemon=True).start()
        base = "http://127.0.0.1:" + str(proxy.server_port)
        try:
            with patch.dict(os.environ, {"GITEA_URL": "http://127.0.0.1:" + str(upstream.server_port)}):
                with self.assertRaises(urllib.error.HTTPError) as unauthenticated:
                    urllib.request.urlopen(base + "/owner/example.git/info/refs?service=git-upload-pack")
                self.assertEqual(unauthenticated.exception.code, 401)
                self.assertIn("Basic", unauthenticated.exception.headers["WWW-Authenticate"])
                unauthenticated.exception.close()
                copy = self.root / "snapshot.git"
                clone_url = base.replace("http://", "http://oauth2:test-token@") + "/owner/example.git"
                result = subprocess.run(["git", "clone", "--mirror", clone_url, str(copy)],
                                        capture_output=True, timeout=20,
                                        env=dict(os.environ, GIT_TERMINAL_PROMPT="0"))
                self.assertEqual(result.returncode, 0, result.stderr.decode())
                self.assertEqual(protect.refs(copy, "refs/heads/"), expected)
                count = len(upstream_requests)
                for path, method, code in [
                    ("/owner/other.git/info/refs?service=git-upload-pack", "GET", 404),
                    ("/elsewhere/example.git/info/refs?service=git-upload-pack", "GET", 404),
                    ("/owner/example.git/info/refs?service=git-receive-pack", "GET", 403),
                    ("/owner/example.git/git-receive-pack", "POST", 403),
                    ("/owner/example.git/info/refs?service=git-upload-pack", "DELETE", 403),
                ]:
                    with self.subTest(path=path, method=method):
                        request = urllib.request.Request(base + path, method=method)
                        with self.assertRaises(urllib.error.HTTPError) as blocked:
                            urllib.request.urlopen(request)
                        self.assertEqual(blocked.exception.code, code)
                        blocked.exception.close()
                self.assertEqual(len(upstream_requests), count)
        finally:
            proxy.shutdown()
            upstream.shutdown()

    def test_disabled_sync_never_fetches_or_changes_saved_history(self):
        before = self.sync()
        config = {"repositories": [self.config], "owner": "owner", "sync_enabled": False}
        state = protect.Protection(self.destination, config)
        state.status = {"example": before}
        with patch.object(protect, "sync_repo") as sync:
            state.sync()
        sync.assert_not_called()
        self.assertEqual(state.status, {"example": before})
        self.assertEqual(self.published(), before["refs"])

    def test_disabled_metadata_job_needs_no_github_credentials(self):
        config = self.root / "repositories.json"
        config.write_text(json.dumps({"sync_enabled": False}))
        result = subprocess.run(["python3", str(MODULE_PATH.with_name("synchronize.py"))],
                                env={"PATH": os.environ["PATH"], "REPOSITORY_CONFIG": str(config)},
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("synchronization is disabled", result.stdout)

    def test_local_repository_health_and_disabled_write_paths(self):
        config = {"repositories": [self.config | {"writable": True}],
                  "owner": "owner", "sync_enabled": False}
        state = protect.Protection(self.destination, config)
        record = {"mirror": False, "empty": False, "mirror_updated": None}
        requests = []

        class Destination(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_): pass
            def do_GET(self):
                requests.append(self.path)
                data = {"commit": {"id": "1" * 40}} if "/branches/" in self.path else record
                body = json.dumps(data).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        upstream = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Destination)
        proxy = http.server.ThreadingHTTPServer(("127.0.0.1", 0), protect.handler(state))
        for server in (upstream, proxy):
            self.addCleanup(server.server_close)
            threading.Thread(target=server.serve_forever, daemon=True).start()
        base = "http://127.0.0.1:" + str(proxy.server_port)
        try:
            with patch.dict(os.environ, {"GITEA_URL": "http://127.0.0.1:" + str(upstream.server_port),
                                         "GITEA_TOKEN": "test", "GUARD_TOKEN": "test"}):
                for endpoint in ("/healthz", "/mirrorz"):
                    with urllib.request.urlopen(base + endpoint) as response:
                        self.assertEqual(response.status, 200)
                        self.assertFalse(json.load(response)["sync_enabled"])
                record["mirror"] = True
                with self.assertRaises(urllib.error.HTTPError) as wrong_role:
                    urllib.request.urlopen(base + "/mirrorz")
                self.assertEqual(wrong_role.exception.code, 503)
                wrong_role.exception.close()
                config["repositories"][0]["writable"] = False
                with urllib.request.urlopen(base + "/mirrorz") as response:
                    self.assertEqual(response.status, 200)
                count = len(requests)
                auth = "Basic " + base64.b64encode(b"dr:test").decode()
                for path, code in (("/sync", 409), ("/api/v1/repos/owner/example/issues", 403)):
                    request = urllib.request.Request(base + path, method="POST", headers={"Authorization": auth})
                    with self.assertRaises(urllib.error.HTTPError) as disabled:
                        urllib.request.urlopen(request)
                    self.assertEqual(disabled.exception.code, code)
                    disabled.exception.close()
                self.assertEqual(len(requests), count)
        finally:
            proxy.shutdown()
            upstream.shutdown()


if __name__ == "__main__": unittest.main()
