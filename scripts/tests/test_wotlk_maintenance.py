"""Guard application restoration and the remaining maintenance holds for issue #2498."""

from pathlib import Path
import unittest

import yaml


ROOT = Path(__file__).resolve().parents[2]


def documents(path):
    return list(yaml.safe_load_all((ROOT / path).read_text()))


def resources(path, kind):
    bundle, = documents(path / "kustomization.yaml")
    return {
        doc["metadata"]["name"]: doc["spec"]
        for resource in bundle["resources"]
        for doc in documents(path / resource)
        if doc["kind"] == kind
    }


class WotLKMaintenanceTests(unittest.TestCase):
    def test_application_writers_are_restored_with_production_mysql_running_and_staging_offline(self):
        for path, kind, expected in (
            ("apps/wotlk", "Deployment", {"wotlk-authserver": 1, "wotlk-worldserver": 1}),
            ("apps/grimguzzler-registration", "Deployment", {"grimguzzler-registration": 1}),
            ("apps/wotlk", "StatefulSet", {"wotlk-mariadb": 1}),
            ("apps/wotlk/mysql-staging", "Deployment", {"wotlk-mysql-staging": 0}),
        ):
            with self.subTest(path=path, kind=kind):
                specs = resources(Path(path), kind)
                self.assertEqual({name: spec["replicas"] for name, spec in specs.items()}, expected)

    def test_database_services_select_only_production_mysql(self):
        app = Path("apps/wotlk")
        services = resources(app, "Service")
        workloads = {
            **resources(app, "StatefulSet"),
            **resources(app, "Deployment"),
            **resources(app / "mysql-staging", "Deployment"),
            **resources(Path("apps/grimguzzler-registration"), "Deployment"),
        }
        for name in ("wotlk-mariadb", "wotlk-mariadb-headless"):
            selector = services[name]["selector"]
            self.assertEqual(selector, {"app": "wotlk-mariadb"})
            matches = [workload for workload, spec in workloads.items()
                       if selector.items() <= spec["template"]["metadata"]["labels"].items()]
            self.assertEqual(matches, ["wotlk-mariadb"], name)

    def test_no_standalone_jobs_during_maintenance(self):
        for path in ("apps/wotlk", "apps/wotlk/mysql-staging", "apps/grimguzzler-registration"):
            self.assertFalse(resources(Path(path), "Job"), path)

    def test_all_six_wotlk_schedules_stay_suspended(self):
        cronjobs = resources(Path("apps/wotlk"), "CronJob")
        self.assertEqual({name: spec["suspend"] for name, spec in cronjobs.items()}, {
            "wotlk-weekly-restart": True,
            "wotlk-ahbot-cleanup": True,
            "wotlk-client-extract": True,
            "wotlk-client-extract-mmaps": True,
            "wotlk-db-bootstrap": True,
            "wotlk-realm-upsert": True,
        })
        self.assertEqual(cronjobs["wotlk-weekly-restart"]["schedule"], "30 23 * * 2")
        self.assertEqual(cronjobs["wotlk-weekly-restart"]["timeZone"], "Australia/Adelaide")

    def test_longhorn_capture_resumed_without_remote_retention(self):
        path = Path("infra/longhorn")
        bundle, = documents(path / "kustomization.yaml")
        for filename, name in (
            ("weekly-system-backup.yaml", "longhorn-weekly-system-backup"),
            ("weekly-backup-retention.yaml", "longhorn-latest-backup-retention"),
        ):
            with self.subTest(name=name):
                self.assertIn(filename, bundle["resources"])
                cronjob, = (doc for doc in documents(path / filename) if doc["kind"] == "CronJob")
                self.assertEqual(cronjob["metadata"]["name"], name)
                self.assertIs(cronjob["spec"]["suspend"], name == "longhorn-latest-backup-retention")
                if name == "longhorn-weekly-system-backup":
                    self.assertEqual(cronjob["spec"]["startingDeadlineSeconds"], 900)
