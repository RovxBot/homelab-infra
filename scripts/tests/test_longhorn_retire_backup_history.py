import copy
import datetime as dt
import io
import unittest
from unittest import mock

from helpers.longhorn_retention import FakeClient, VOLUME, fixtures, retention

class RetentionGuards(unittest.TestCase):
    def test_current_and_legacy_csi_backup_references_block_retirement(self):
        _, backups = fixtures()
        for location, scheme in [("spec", "bak"), ("status", "bs")]:
            content = {"spec": {"driver": "driver.longhorn.io"}}
            handle = scheme + "://" + VOLUME + "/old"
            if location == "spec": content["spec"]["source"] = {"snapshotHandle": handle}
            else: content["status"] = {"snapshotHandle": handle}
            with self.assertRaises(retention.UnsafeRetention):
                retention.guard_backup_references(backups[:-1], [content])

    def test_foreign_volume_and_protected_latest_csi_backups_remain_allowed(self):
        _, backups = fixtures()
        for handle in ["bak://different-volume/old", "bak://" + VOLUME + "/newest", "snap://" + VOLUME + "/old"]:
            retention.guard_backup_references(backups[:-1], [{"spec": {"driver": "driver.longhorn.io", "source": {"snapshotHandle": handle}}}])

    def test_unresolved_csi_snapshot_stops_before_native_delete(self):
        class ReferencedClient(FakeClient):
            def csi_snapshot_contents(self):
                return [{"spec": {"driver": "driver.longhorn.io", "source": {"volumeHandle": VOLUME}}}]
        client = ReferencedClient()
        with self.assertRaises(retention.UnsafeRetention):
            retention.retire_volume(client, retention.load_guards(), VOLUME, "newest", True)
        self.assertEqual(client.deleted, [])

    def test_process_image_drift_blocks_retention_before_deletion(self):
        client = FakeClient()
        client.engine["status"]["currentImage"] = "docker.io/longhornio/longhorn-engine:v1.10.1"
        with self.assertRaises(retention.UnsafeRetention):
            retention.retire_volume(client, retention.load_guards(), VOLUME, "newest", True)
        self.assertEqual(client.deleted, [])

    def test_metadata_only_probe_cannot_authorize_retention(self):
        client = FakeClient()
        client.system["spec"]["volumeBackupPolicy"] = "disabled"
        with self.assertRaises(retention.UnsafeRetention):
            retention.retire_volume(client, retention.load_guards(), VOLUME, "newest", True)
        self.assertEqual(client.deleted, [])

    def test_bucket_or_local_cleanup_changes_block_retention(self):
        for change in ["destination", "unavailable", "local-cleanup"]:
            class ChangedClient(FakeClient):
                def get(self, resource, name=None, missing_ok=False):
                    obj = super().get(resource, name, missing_ok)
                    if resource == "backuptargets":
                        if change == "destination": obj["spec"]["backupTargetURL"] = "s3://foreign-bucket/longhorn"
                        if change == "unavailable": obj["status"]["available"] = False
                    if change == "local-cleanup" and resource == "settings" and name == "auto-cleanup-when-delete-backup":
                        obj["value"] = "true"
                    return obj
            client = ChangedClient()
            with self.assertRaises(retention.UnsafeRetention):
                retention.retire_volume(client, retention.load_guards(), VOLUME, "newest", True)
            self.assertEqual(client.deleted, [])

    def test_native_system_retention_preserves_latest_archive(self):
        class NativeSystems(FakeClient):
            def __init__(self):
                super().__init__()
                old = copy.deepcopy(self.system)
                old["metadata"].update(name="old-system", uid="old-system-uid", resourceVersion="2", creationTimestamp="2026-09-01T00:00:00Z")
                self.systems = [old, self.system]

            def get(self, resource, name=None, missing_ok=False):
                if resource == "systembackups":
                    if name: return next((s for s in self.systems if s["metadata"]["name"] == name), None)
                    return {"items": self.systems}
                return super().get(resource, name, missing_ok)

            def request(self, path, body=None, missing_ok=False):
                if body is None: return super().request(path, body, missing_ok)
                self.deleted.append((path, body))
                self.systems = [s for s in self.systems if s["metadata"]["name"] != path.rsplit("/", 1)[-1]]
                return {"kind": "Status", "status": "Success"}

        client = NativeSystems()
        retention.retire_systems(client, retention.load_guards(), "system", True)
        self.assertEqual([s["metadata"]["name"] for s in client.systems], ["system"])
        self.assertEqual(len(client.deleted), 1)
        self.assertEqual(client.deleted[0], (retention.BASE + "systembackups/old-system", {
            "apiVersion": "v1", "kind": "DeleteOptions", "preconditions": {"uid": "old-system-uid", "resourceVersion": "2"}}))
    def test_native_apply_deletes_only_old_point_with_exact_preconditions(self):
        class NativeClient(FakeClient):
            def request(self, path, body=None, missing_ok=False):
                if body is None:
                    return super().request(path, body, missing_ok)
                self.deleted.append((path, body))
                name = path.rsplit("/", 1)[-1]
                self.backups = [b for b in self.backups if b["metadata"]["name"] != name]
                return {"kind": "Status", "status": "Success"}

            def get(self, resource, name=None, missing_ok=False):
                if resource == "backups" and name:
                    return next((b for b in self.backups if b["metadata"]["name"] == name), None)
                return super().get(resource, name, missing_ok)
        client = NativeClient()
        retention.retire_volume(client, retention.load_guards(), VOLUME, "newest", True)
        self.assertEqual([b["metadata"]["name"] for b in client.backups], ["newest"])
        self.assertEqual(len(client.deleted), 1)
        path, body = client.deleted[0]
        self.assertEqual(path, retention.BASE + "backups/old")
        self.assertEqual(body["preconditions"], {"uid": "old-uid", "resourceVersion": "1"})

    def test_changed_retained_identity_stops_before_native_deletion(self):
        class ChangedClient(FakeClient):
            def get(self, resource, name=None, missing_ok=False):
                if resource == "backupvolumes" and name:
                    changed = copy.deepcopy(self.backup_volume)
                    changed["metadata"]["uid"] = "replacement-volume"
                    return changed
                return super().get(resource, name, missing_ok)
        client = ChangedClient()
        with self.assertRaises(retention.UnsafeRetention):
            retention.retire_volume(client, retention.load_guards(), VOLUME, "newest", True)
        self.assertEqual(client.deleted, [])

    def test_native_failure_stops_before_another_history_deletion(self):
        class ErrorClient(FakeClient):
            def request(self, path, body=None, missing_ok=False):
                if body is None:
                    return super().request(path, body, missing_ok)
                self.deleted.append((path, body))
                return {"kind": "Status", "status": "Success"}

            def get(self, resource, name=None, missing_ok=False):
                if resource == "backups" and name:
                    point = copy.deepcopy(next(b for b in self.backups if b["metadata"]["name"] == name))
                    if self.deleted:
                        point["status"].update(state="Error", error="native cleanup failed")
                    return point
                return super().get(resource, name, missing_ok)
        client = ErrorClient()
        older = copy.deepcopy(client.backups[0])
        older["metadata"].update(name="oldest", uid="oldest-uid")
        older["status"].update(backupCreatedAt="2026-01-01T00:00:00Z", snapshotCreatedAt="2026-01-01T00:00:00Z",
                              url=retention.DESTINATION + "?backup=oldest&volume=" + VOLUME)
        client.backups.insert(0, older)
        with self.assertRaises(retention.UnsafeRetention):
            retention.retire_volume(client, retention.load_guards(), VOLUME, "newest", True)
        self.assertEqual(len(client.deleted), 1)
        self.assertTrue(client.deleted[0][0].endswith("/oldest"))

    def test_weekly_retention_requires_this_run_to_capture_every_volume(self):
        client = FakeClient()
        client.system["metadata"]["labels"] = {retention.WEEKLY_CAPTURE_LABEL: "true"}
        guards = retention.load_guards()
        retention.after_weekly_backup(client, guards)
        self.assertEqual(client.deleted, [])
        client.backups[-1]["status"]["snapshotCreatedAt"] = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=2)).isoformat().replace("+00:00", "Z")
        with self.assertRaises(retention.UnsafeRetention): retention.after_weekly_backup(client, guards, True)
        self.assertEqual(client.deleted, [])
        client.system["status"]["state"] = "Error"
        with self.assertRaises(retention.UnsafeRetention): retention.after_weekly_backup(client, guards, True)
        self.assertEqual(client.deleted, [])

    def test_earlier_failed_archive_blocks_weekly_retention_before_volume_deletion(self):
        client = FakeClient()
        client.system["metadata"]["labels"] = {retention.WEEKLY_CAPTURE_LABEL: "true"}
        older = copy.deepcopy(client.system)
        older["metadata"].update(name="failed", uid="failed-uid", creationTimestamp="2026-01-01T00:00:00Z")
        older["status"]["state"] = "Error"
        original_get = client.get

        def get(resource, name=None, missing_ok=False):
            if resource == "systembackups":
                return {"items": [older, client.system]}
            return original_get(resource, name, missing_ok)

        with mock.patch.object(client, "get", side_effect=get), mock.patch.object(retention, "retire_volume") as retire:
            with self.assertRaisesRegex(retention.UnsafeRetention, "Finish system backup creation"):
                retention.after_weekly_backup(client, retention.load_guards(), True)
        retire.assert_not_called()
        self.assertEqual(client.deleted, [])

    def test_stale_or_previous_version_archive_blocks_retention(self):
        client = FakeClient()
        client.system["status"]["version"] = "v1.10.1"
        with self.assertRaises(retention.UnsafeRetention): retention.global_state(client, retention.load_guards())
        client.system["status"]["version"] = "v1.11.1"
        client.system["metadata"]["creationTimestamp"] = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=2)).isoformat().replace("+00:00", "Z")
        with self.assertRaises(retention.UnsafeRetention): retention.global_state(client, retention.load_guards())

    def test_keep_newest_and_exact_identity_preconditions(self):
        volume, backups = fixtures()
        keep, older = retention.retention_plan(backups, volume, "newest")
        self.assertEqual(keep["metadata"]["name"], "newest")
        self.assertEqual([b["metadata"]["name"] for b in older], ["old"])
        self.assertEqual(retention.delete_options(older[0])["preconditions"], {"uid": "old-uid", "resourceVersion": "1"})

    def test_refuse_incomplete_foreign_and_changed_recovery_identity(self):
        volume, backups = fixtures()
        for field, value in [("state", "InProgress"), ("progress", 90), ("error", "failed"), ("volumeName", "another")]:
            changed = copy.deepcopy(backups)
            changed[-1]["status"][field] = value
            with self.assertRaises(retention.UnsafeRetention): retention.retention_plan(changed, volume)
        for url in [retention.DESTINATION + "?backup=old&volume=" + VOLUME,
                    "s3://another-bucket/longhorn?backup=newest&volume=" + VOLUME]:
            changed = copy.deepcopy(backups)
            changed[-1]["status"]["url"] = url
            with self.assertRaises(retention.UnsafeRetention): retention.retention_plan(changed, volume)
        with self.assertRaises(retention.UnsafeRetention): retention.retention_plan(backups, volume, "old")
        backups[-1]["metadata"]["ownerReferences"][0]["uid"] = "foreign-uid"
        with self.assertRaises(retention.UnsafeRetention): retention.retention_plan(backups, volume)

    def test_legacy_import_still_requires_exact_remote_identity(self):
        volume, backups = fixtures()
        del backups[0]["metadata"]["ownerReferences"]
        retention.retention_plan(backups, volume)
        backups[0]["metadata"]["labels"]["backup-volume"] = "foreign"
        with self.assertRaises(retention.UnsafeRetention): retention.retention_plan(backups, volume)

    def test_system_archive_must_include_completed_volume_data(self):
        systems = [{"metadata": {"name": "old", "creationTimestamp": "2026-09-01T00:00:00Z"}, "spec": {"volumeBackupPolicy": "disabled"}, "status": {"state": "Ready"}}, FakeClient().system]
        self.assertEqual(retention.system_plan(systems)[0]["metadata"]["name"], "system")
        systems[-1]["status"]["state"] = "CreatingVolumeBackups"
        with self.assertRaises(retention.UnsafeRetention): retention.system_plan(systems)
        systems[-1]["status"]["state"] = "Ready"
        systems[-1]["spec"]["volumeBackupPolicy"] = "disabled"
        with self.assertRaises(retention.UnsafeRetention): retention.system_plan(systems)

    def test_dry_run_never_deletes_and_degraded_volume_blocks_retention(self):
        client = FakeClient()
        guards = retention.load_guards()
        retention.retire_volume(client, guards, VOLUME, "newest")
        self.assertEqual(client.deleted, [])
        client.volume["status"]["robustness"] = "degraded"
        with self.assertRaises(retention.UnsafeRetention): retention.retire_volume(client, guards, VOLUME, "newest", True)
        self.assertEqual(client.deleted, [])

class ReviewedPlanGuards(unittest.TestCase):
    def setUp(self):
        self.client = FakeClient()
        self.client.volume["metadata"]["uid"] = "volume-uid"
        self.plan = {"originalVolumes": {VOLUME: "volume-uid"}, "originalClaimsVerified": 2,
            "plans": [{"volume": VOLUME, "live": True, "backupVolumeName": "backup-volume",
                       "backupVolumeUID": "bv-uid", "keep": "newest", "keepUID": "newest-uid",
                       "older": {"old": "old-uid"}}], "system": {"name": "system", "uid": "system-uid"},
            "olderSystems": {}, "restoreVerification": {"verificationCopyRemoved": True,
                "cloneHealthyCopies": 3, "originalClaimsVerified": 2, "sqliteIntegrity": "SQLite integrity: ok",
                "sourceVolume": VOLUME, "sourceVolumeUID": "volume-uid", "sourceBackup": "newest",
                "sourceBackupUID": "newest-uid"}}
        self.guards = retention.load_guards()

    def check(self):
        return retention.check_reviewed_plan(self.client, self.guards, self.plan)

    def test_partial_progress_is_resumable_and_cannot_delete_protected_backup(self):
        self.assertEqual(self.check(), {retention.BASE + "backups/old": "old-uid"})
        self.client.backups.pop(0)
        self.assertEqual(self.check(), {})

    def test_unreviewed_history_and_changed_protected_identities_stop(self):
        for change in ["older", "keeper", "volume", "backup-volume", "system"]:
            with self.subTest(change=change):
                self.setUp()
                if change == "older": self.plan["plans"][0]["older"] = {}
                if change == "keeper": self.plan["plans"][0]["keepUID"] = "replacement"
                if change == "volume": self.plan["originalVolumes"][VOLUME] = "replacement"
                if change == "backup-volume": self.plan["plans"][0]["backupVolumeUID"] = "replacement"
                if change == "system": self.plan["system"]["uid"] = "replacement"
                with self.assertRaises(retention.UnsafeRetention): self.check()
                self.assertEqual(self.client.deleted, [])

    def test_restore_must_match_retained_source_and_claim_verification(self):
        for field, value in [("verificationCopyRemoved", False), ("cloneHealthyCopies", 2),
                             ("originalClaimsVerified", 1), ("sqliteIntegrity", "corrupt"),
                             ("sourceBackupUID", "replacement"), ("sourceVolumeUID", "replacement")]:
            with self.subTest(field=field):
                self.setUp()
                self.plan["restoreVerification"][field] = value
                with self.assertRaises(retention.UnsafeRetention): self.check()
                self.assertEqual(self.client.deleted, [])

    def test_duplicate_volume_inventory_and_foreign_backup_stop(self):
        self.plan["plans"].append(copy.deepcopy(self.plan["plans"][0]))
        with self.assertRaises(retention.UnsafeRetention): self.check()
        self.setUp()
        foreign = copy.deepcopy(self.client.backups[0])
        foreign["metadata"]["name"] = "foreign"
        foreign["status"]["volumeName"] = "unreviewed-volume"
        self.client.backups.append(foreign)
        with self.assertRaises(retention.UnsafeRetention): self.check()

    def test_full_dry_run_never_mutates(self):
        retention.retire_reviewed_plan(self.client, self.guards, self.plan)
        self.assertEqual(self.client.deleted, [])

    def test_apply_rechecks_reviewed_old_uid_immediately_before_delete(self):
        def fake_retire(client, guards, volume, expected_latest, apply):
            self.client.backups[0]["metadata"]["uid"] = "changed-after-preview"
            client.request(retention.BASE + "backups/old", retention.delete_options(self.client.backups[0]))
        with mock.patch.object(retention, "retire_volume", side_effect=fake_retire):
            with self.assertRaises(retention.UnsafeRetention):
                retention.retire_reviewed_plan(self.client, self.guards, self.plan, True)
        self.assertEqual(self.client.deleted, [])

    def test_apply_finishes_with_only_exact_keepers_and_restart_is_noop(self):
        original_get = self.client.get
        original_request = self.client.request
        def native_get(resource, name=None, missing_ok=False):
            if resource == "backups" and name:
                return next((b for b in self.client.backups if b["metadata"]["name"] == name), None)
            return original_get(resource, name, missing_ok)
        def native_request(path, body=None, missing_ok=False):
            if body is None: return original_request(path, body, missing_ok)
            self.client.deleted.append((path, body))
            self.client.backups = [b for b in self.client.backups if path != retention.BASE + "backups/" + b["metadata"]["name"]]
            return {"kind": "Status", "status": "Success"}
        self.client.get = native_get
        self.client.request = native_request
        retention.retire_reviewed_plan(self.client, self.guards, self.plan, True)
        retention.retire_reviewed_plan(self.client, self.guards, self.plan, True)
        self.assertEqual(len(self.client.deleted), 1)
        self.assertEqual(self.client.deleted[0][1]["preconditions"], {"uid": "old-uid", "resourceVersion": "1"})
        self.assertEqual([b["metadata"]["uid"] for b in self.client.backups], ["newest-uid"])

    def test_retired_volume_keeper_is_protected_from_inventory_changes(self):
        retired = "pvc-22222222-2222-2222-2222-222222222222"
        bv, points = fixtures()
        bv["spec"]["volumeName"] = retired
        bv["metadata"].update(name="retired-bv", uid="retired-bv-uid")
        for point in points:
            name = "retired-" + point["metadata"]["name"]
            point["metadata"].update(name=name, uid=name + "-uid")
            point["metadata"]["labels"]["backup-volume"] = retired
            point["metadata"]["ownerReferences"] = [{"kind": "BackupVolume", "name": "retired-bv", "uid": "retired-bv-uid"}]
            point["status"].update(volumeName=retired, url=retention.DESTINATION + "?backup=" + name + "&volume=" + retired)
        bv["status"]["lastBackupName"] = "retired-newest"
        self.client.backups.extend(points)
        original_get = self.client.get
        def get(resource, name=None, missing_ok=False):
            if resource == "backupvolumes" and not name: return {"items": [self.client.backup_volume, bv]}
            return original_get(resource, name, missing_ok)
        self.client.get = get
        self.plan["plans"].append({"volume": retired, "live": False, "backupVolumeName": "retired-bv",
            "backupVolumeUID": "retired-bv-uid", "keep": "retired-newest", "keepUID": "retired-newest-uid",
            "older": {"retired-old": "retired-old-uid"}})
        self.assertEqual(len(self.check()), 2)
        points[-1]["metadata"]["uid"] = "replaced-retired-keeper"
        with self.assertRaises(retention.UnsafeRetention): self.check()
        self.assertEqual(self.client.deleted, [])


class WeeklyCapture(unittest.TestCase):
    job_uid = "3db79887-d423-4159-81ac-edd89f04f3e7"
    name = "weekly-" + job_uid

    def setUp(self):
        self.client = mock.Mock()
        self.client.get.side_effect = self.get
        self.client.request.side_effect = self.request
        self.archive = None
        self.native = None
        self.jobs = []
        self.others = []
        self.writes = []

    def get(self, resource, name=None, missing_ok=False):
        if resource == "recurringjobs":
            return self.native
        if resource == "systembackups":
            if name is None:
                return {"items": self.others}
            self.assertEqual(name, self.name)
            return self.archive
        return FakeClient().get(resource, name, missing_ok)

    def request(self, path, body=None, **options):
        if path.startswith(retention.BATCH + "cronjobs/"):
            return None
        if path.startswith(retention.BATCH + "jobs?"):
            return {"items": self.jobs}
        self.assertEqual(path, retention.BASE + "systembackups")
        self.assertEqual(options, {"method": "POST", "conflict_ok": True})
        self.assertEqual(body["metadata"]["name"], self.name)
        self.assertNotIn("ownerReferences", body["metadata"])
        self.assertEqual(body["spec"]["volumeBackupPolicy"], "always")
        self.writes.append(body)
        self.archive = self.point("Ready")
        return self.archive

    def point(self, state):
        return {"metadata": {"name": self.name, "uid": "archive-uid",
                             "labels": {retention.WEEKLY_CAPTURE_LABEL: "true"}},
                "spec": {"volumeBackupPolicy": "always"}, "status": {"state": state}}

    @mock.patch("builtins.print")
    def test_create_and_reuse_ready_archive(self, output):
        retention.capture_weekly_backup(self.client, self.job_uid)
        retention.capture_weekly_backup(self.client, self.job_uid)
        self.assertEqual(len(self.writes), 1)
        self.assertIn("Ready", output.call_args.args[0])

    @mock.patch("builtins.print")
    def test_create_commits_before_response_is_lost(self, output):
        def request(path, body=None, **options):
            result = self.request(path, body, **options)
            if body is not None:
                raise retention.http.client.RemoteDisconnected("response lost")
            return result

        self.client.request.side_effect = request
        retention.capture_weekly_backup(self.client, self.job_uid)
        self.assertEqual(len(self.writes), 1)
        self.client.get.assert_called_with("systembackups", self.name, missing_ok=True)
        self.assertIn("Ready", output.call_args.args[0])

    def test_unconfirmed_create_fails_without_retrying(self):
        def request(path, body=None, **options):
            if body is not None:
                raise TimeoutError("create timed out")
            return self.request(path, **options)

        self.client.request.side_effect = request
        with self.assertRaisesRegex(retention.UnsafeRetention, "creation could not be confirmed"):
            retention.capture_weekly_backup(self.client, self.job_uid)
        post_calls = [call for call in self.client.request.call_args_list if call.kwargs.get("method") == "POST"]
        self.assertEqual(len(post_calls), 1)
        self.client.get.assert_called_with("systembackups", self.name, missing_ok=True)

    @mock.patch("builtins.print")
    def test_error_archive_fails_job_and_is_preserved(self, output):
        self.archive = self.point("Error")
        with self.assertRaisesRegex(retention.UnsafeRetention, "reached Error"):
            retention.capture_weekly_backup(self.client, self.job_uid)
        self.assertEqual(self.writes, [])
        self.assertEqual(self.archive["status"]["state"], "Error")

    def test_native_scheduler_or_unfinished_native_job_blocks_capture(self):
        self.native = {"metadata": {"name": retention.NATIVE_WEEKLY_JOB}}
        with self.assertRaisesRegex(retention.UnsafeRetention, "scheduler still exists"):
            retention.capture_weekly_backup(self.client, self.job_uid)
        self.native = None
        self.jobs = [{"status": {"active": 1}}]
        with self.assertRaisesRegex(retention.UnsafeRetention, "still running"):
            retention.capture_weekly_backup(self.client, self.job_uid)
        self.assertEqual(self.writes, [])

    @mock.patch("builtins.print")
    def test_timeout_fails_closed(self, output):
        self.archive = self.point("CreatingVolumeBackups")
        with mock.patch.object(retention.time, "monotonic", side_effect=[0, retention.WEEKLY_CAPTURE_TIMEOUT]):
            with self.assertRaisesRegex(retention.UnsafeRetention, "timed out"):
                retention.capture_weekly_backup(self.client, self.job_uid)
        self.assertEqual(self.writes, [])

    @mock.patch("builtins.print")
    def test_existing_archive_with_wrong_label_fails(self, output):
        self.archive = self.point("Ready")
        self.archive["metadata"]["labels"] = {}
        with self.assertRaisesRegex(retention.UnsafeRetention, "identity or policy changed"):
            retention.capture_weekly_backup(self.client, self.job_uid)
        self.assertEqual(self.writes, [])


class InClusterReadThrottling(unittest.TestCase):
    def client(self):
        client = retention.Client.__new__(retention.Client)
        client.in_cluster = True
        client.context = mock.sentinel.context
        client.token_path = mock.Mock()
        client.token_path.read_text.return_value = "test-token"
        client.next_request = 0.0
        return client

    def error(self, code, retry_after=None):
        headers = {} if retry_after is None else {"Retry-After": retry_after}
        return retention.urllib.error.HTTPError("https://kubernetes.default.svc", code, "test", headers, io.BytesIO())

    def test_throttled_read_honors_retry_after_then_succeeds(self):
        with mock.patch.object(retention.urllib.request, "urlopen", side_effect=[self.error(429, "2"), io.BytesIO(b'{"ok":true}')]) as request, \
                mock.patch.object(retention.time, "sleep") as sleep:
            self.assertEqual(self.client().request("/read"), {"ok": True})
            self.assertEqual(request.call_count, 2)
            self.assertIn(mock.call(2), sleep.call_args_list)

    def test_repeated_throttling_is_bounded(self):
        with mock.patch.object(retention.urllib.request, "urlopen", side_effect=self.error(429)) as request, \
                mock.patch.object(retention.time, "sleep"):
            with self.assertRaises(retention.UnsafeRetention): self.client().request("/read")
            self.assertEqual(request.call_count, 6)

    def test_delete_and_auth_failure_are_never_retried(self):
        for body, code in [({"preconditions": {"uid": "old-uid", "resourceVersion": "1"}}, 429), (None, 403)]:
            with mock.patch.object(retention.urllib.request, "urlopen", side_effect=self.error(code)) as request:
                with self.assertRaises(retention.UnsafeRetention): self.client().request("/resource", body)
                self.assertEqual(request.call_count, 1)

    def test_create_conflict_is_read_back_without_retrying_mutation(self):
        with mock.patch.object(retention.urllib.request, "urlopen", side_effect=self.error(409)) as request:
            self.assertIsNone(self.client().request("/resource", {}, method="POST", conflict_ok=True))
            self.assertEqual(request.call_count, 1)
            self.assertEqual(request.call_args.args[0].method, "POST")

    def test_missing_resource_and_long_server_pause_stop_without_retries(self):
        with mock.patch.object(retention.urllib.request, "urlopen", side_effect=self.error(404)) as request:
            self.assertIsNone(self.client().request("/resource", missing_ok=True))
            self.assertEqual(request.call_count, 1)
        with mock.patch.object(retention.urllib.request, "urlopen", side_effect=self.error(429, "60")) as request:
            with self.assertRaises(retention.UnsafeRetention): self.client().request("/read")
            self.assertEqual(request.call_count, 1)

    def test_consecutive_requests_are_paced_without_bursts(self):
        client = self.client()
        with mock.patch.object(retention.time, "monotonic", return_value=100), \
                mock.patch.object(retention.time, "sleep") as sleep, \
                mock.patch.object(retention.urllib.request, "urlopen", side_effect=[io.BytesIO(b'{}'), io.BytesIO(b'{}')]):
            client.request("/first")
            client.request("/second")
            self.assertEqual(sleep.call_count, 1)
            self.assertAlmostEqual(sleep.call_args.args[0], 0.2)

if __name__ == "__main__": unittest.main()
