"""Guard WotLK MySQL 8.4 game writer restoration (#2644) and existing maintenance holds (#2498)."""

from datetime import datetime, timedelta
from pathlib import Path
import json
import os
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import yaml

from apps.wotlk.scripts import weekly_restart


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


def config_values(path):
    result = {}
    for line in path.read_text().splitlines():
        line = line.strip()
        if line.startswith(("#", "[")) or "=" not in line:
            continue
        key, value = (part.strip() for part in line.split("=", 1))
        if key in result:
            raise AssertionError(f"Duplicate config key: {key}")
        result[key] = value
    return result


class WotLKAutonomyTests(unittest.TestCase):
    app = ROOT / "apps/wotlk"

    def test_catalog_gates_and_bounded_runs(self):
        dc = config_values(self.app / "config/mod_dungeon-clear.conf")
        autonomy = config_values(self.app / "config/mod-playerbot-autonomy.conf")
        prefix = "PlayerbotAutonomy.Operations."
        # The kill switch and disabling admission must remain usable for drain.
        if autonomy[prefix + "CatalogDungeons"] != "1" or autonomy[prefix + "Enable"] != "1":
            return
        for key in ("AssembleGroups", "TrustedDungeon", "AutoEntry", "AutoExit", "InnRendezvous"):
            self.assertEqual(autonomy[prefix + key], "1", key)
        self.assertEqual(dc["DungeonClear.Enable"], "1")
        self.assertEqual(dc["DungeonClear.Autonomy.Enable"], "1")
        self.assertEqual(dc["DungeonClear.Autonomy.MaxExpansion"], autonomy[prefix + "RealmMaxExpansion"])
        self.assertIn(autonomy[prefix + "RealmMaxExpansion"], ("0", "1"))
        self.assertEqual(autonomy[prefix + "MaxReal"], "1")
        self.assertEqual(autonomy[prefix + "CrossGuild"], "0")
        for key, lo, hi in (("AssemblySeconds", 30, 1800), ("RunSeconds", 30, 7200),
                            ("ProgressSeconds", 30, 1800), ("MapCooldownSeconds", 0, 7200)):
            self.assertTrue(lo <= int(autonomy[prefix + key]) <= hi, key)

    def test_guild_target_and_roster_refresh_budget(self):
        autonomy = config_values(self.app / "config/mod-playerbot-autonomy.conf")
        guild = "PlayerbotAutonomy.GuildDirector."
        ops = "PlayerbotAutonomy.Operations."
        count = int(autonomy[guild + "GuildCount"])
        members = int(autonomy[guild + "MaxMembers"])
        refresh = int(autonomy[ops + "RefreshPerSecond"])
        self.assertEqual(count, 8)
        self.assertEqual(autonomy[guild + "AlliancePercent"], "50")
        self.assertIn(autonomy[guild + "ResumeTransientQuarantine"], ("0", "1"))
        self.assertTrue(1 <= refresh <= 16)
        self.assertGreaterEqual(int(autonomy[ops + "MaxCandidates"]), count * members)
        # One guild per pass; allow rounding up, not merely total / budget.
        self.assertLess(count * ((members + refresh - 1) // refresh),
                        int(autonomy[ops + "MaxSnapshotAgeSeconds"]))

    def test_configmap_renderer_and_module_log(self):
        deployment, = documents(self.app / "worldserver-deployment.yaml")
        init = deployment["spec"]["template"]["spec"]["initContainers"]
        names = [container["name"] for container in init]
        self.assertLess(names.index("db-import"), names.index("render-config"))
        self.assertLess(names.index("render-config"), names.index("seed-module-config"))
        render = init[names.index("render-config")]["command"][-1]
        bundle, = documents(self.app / "kustomization.yaml")
        generator = next(g for g in bundle["configMapGenerator"] if g["name"] == "wotlk-worldserver-config")
        inputs = dict(value.split("=", 1) for value in generator["files"])
        relevant = {
            "mod-dungeon-clear.conf": "config/mod_dungeon-clear.conf",
            "mod_playerbot_autonomy.conf": "config/mod-playerbot-autonomy.conf",
            "worldserver.conf": "config/worldserver.conf",
        }
        self.assertEqual({key: inputs[key] for key in relevant}, relevant)
        with tempfile.TemporaryDirectory(prefix="wotlk-render-") as tmp:
            tpl, out = Path(tmp) / "tpl", Path(tmp) / "out"
            tpl.mkdir()
            out.mkdir()
            for key, source in inputs.items():
                # Exercise the actual rendering script in isolation. Unrelated
                # configuration inputs need only be present for this test.
                (tpl / key).write_text((self.app / source).read_text() if key in relevant else "# fixture\n")
            env = os.environ.copy()
            env.update({key: "fixture" for key in ("DB_HOST", "DB_PORT", "DB_AUTH_DB", "DB_WORLD_DB",
                       "DB_CHAR_DB", "DATA_DIR", "DB_USER", "DB_PASSWORD", "SOAP_USERNAME", "SOAP_PASSWORD")})
            subprocess.run(["sh", "-ec", render.replace("/etc-tpl", str(tpl)).replace("/etc-out", str(out))],
                           check=True, env=env)
            for key, filename in (("mod-dungeon-clear.conf", "mod_dungeon_clear.conf"),
                                  ("mod_playerbot_autonomy.conf", "mod_playerbot_autonomy.conf")):
                self.assertEqual((out / "modules" / filename).read_text(), (tpl / key).read_text())
            rendered = config_values(out / "worldserver.conf")
            # INFO must reach a console appender for expedition telemetry.
            logger = rendered["Logger.module"].split(",")
            self.assertGreaterEqual(int(logger[0]), 4)
            self.assertTrue(any(rendered["Appender." + name].startswith("1,4,")
                                for name in logger[1].split()))
            self.assertEqual(rendered["Logger.root"], "2,Console Errors")
            self.assertTrue(rendered["Appender.Console"].startswith("1,2,"))


class WotLKMaintenanceTests(unittest.TestCase):
    def test_game_writers_restored_with_registration_security_hold(self):
        # #2644: only the two qualified game deployments resume.
        for path, kind, expected in (
            ("apps/wotlk", "Deployment", {"wotlk-authserver": 1, "wotlk-worldserver": 1}),
            ("apps/grimguzzler-registration", "Deployment", {"grimguzzler-registration": 0}),
            ("apps/wotlk", "StatefulSet", {"wotlk-mariadb": 1}),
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

    def test_only_weekly_worldserver_restart_is_scheduled(self):
        app = Path("apps/wotlk")
        cronjobs = resources(app, "CronJob")
        self.assertEqual(set(cronjobs), {"wotlk-weekly-restart"})
        spec = cronjobs["wotlk-weekly-restart"]
        self.assertIs(spec["suspend"], False)
        self.assertEqual(spec["schedule"], "30 4 * * 3")
        self.assertEqual(spec["timeZone"], "Australia/Adelaide")
        self.assertEqual(spec["concurrencyPolicy"], "Forbid")
        self.assertEqual(spec["startingDeadlineSeconds"], 900)
        job = spec["jobTemplate"]["spec"]
        self.assertEqual(job["backoffLimit"], 0)
        pod = job["template"]["spec"]
        self.assertEqual(pod["restartPolicy"], "Never")
        self.assertEqual(pod["serviceAccountName"], "wotlk-restart")
        helper, = pod["containers"]
        self.assertEqual(helper["command"], ["python", "-B", "/scripts/weekly_restart.py"])
        env = {entry["name"]: entry["valueFrom"] for entry in helper["env"]}
        self.assertEqual(env, {
            "RESTART_JOB": {"fieldRef": {"fieldPath": "metadata.labels['batch.kubernetes.io/job-name']"}},
            "SOAP_USERNAME": {"secretKeyRef": {"name": "wotlk-soap-auth", "key": "SOAP_USERNAME"}},
            "SOAP_PASSWORD": {"secretKeyRef": {"name": "wotlk-soap-auth", "key": "SOAP_PASSWORD"}},
        })
        self.assertIs(pod["securityContext"]["runAsNonRoot"], True)
        self.assertEqual(pod["securityContext"]["seccompProfile"], {"type": "RuntimeDefault"})
        self.assertEqual(helper["securityContext"], {
            "allowPrivilegeEscalation": False,
            "readOnlyRootFilesystem": True,
            "capabilities": {"drop": ["ALL"]},
        })

        _, role, binding = documents(app / "restart-rbac.yaml")
        self.assertEqual(role["rules"], [{
            "apiGroups": ["apps"],
            "resources": ["deployments"],
            "resourceNames": ["wotlk-worldserver"],
            "verbs": ["patch"],
        }])
        self.assertEqual(binding["subjects"], [{
            "kind": "ServiceAccount", "name": "wotlk-restart", "namespace": "wotlk",
        }])
        self.assertEqual(binding["roleRef"]["name"], role["metadata"]["name"])

        world = resources(app, "Deployment")["wotlk-worldserver"]
        world_pod = world["template"]["spec"]
        self.assertEqual(world_pod["terminationGracePeriodSeconds"], 120)
        worldserver, = [c for c in world_pod["containers"] if c["name"] == "worldserver"]
        self.assertIn("exec /azerothcore/env/dist/bin/worldserver", worldserver["command"][-1])

    def test_countdown_restarts_at_five_in_both_adelaide_seasons(self):
        for month, day, minute in ((1, 7, 30), (7, 1, 42)):
            start = datetime(2026, month, day, 4, minute, tzinfo=weekly_restart.ADELAIDE)
            current = start
            notices = []

            def advance(seconds):
                nonlocal current
                current += timedelta(seconds=seconds)

            with (
                self.subTest(start=start),
                patch.object(weekly_restart, "now", side_effect=lambda: current),
                patch.object(weekly_restart.time, "sleep", side_effect=advance),
                patch.object(weekly_restart, "announce", side_effect=lambda msg: notices.append((current, msg))),
                patch.object(weekly_restart, "restart_worldserver") as restart,
            ):
                weekly_restart.main()
                restart.assert_called_once_with()
                self.assertEqual(current, start.replace(hour=5, minute=0))
                self.assertEqual([when.minute for when, _ in notices], [minute, 45, 55, 59])
                self.assertIn("05:00", notices[0][1])

    def test_invalid_window_or_missing_warning_blocks_restart(self):
        for minute in (30, 45):
            start = datetime(2026, 1, 7, 4, minute, tzinfo=weekly_restart.ADELAIDE)
            with (
                self.subTest(minute=minute),
                patch.object(weekly_restart, "now", return_value=start),
                patch.object(weekly_restart, "announce", side_effect=RuntimeError("SOAP failure")),
                patch.object(weekly_restart, "restart_worldserver") as restart,
            ):
                expected = RuntimeError if minute == 30 else SystemExit
                with self.assertRaises(expected):
                    weekly_restart.main()
                restart.assert_not_called()

    def test_api_patch_is_scoped_and_idempotent_per_job(self):
        with (patch.object(weekly_restart, "HTTPSConnection") as https,
              patch.object(weekly_restart.ssl, "create_default_context"),
              patch.object(Path, "read_text", return_value="test-token"),
              patch.dict(os.environ, {"RESTART_JOB": "wotlk-weekly-restart-123"})):
            conn = https.return_value
            conn.getresponse.return_value.status = 200
            weekly_restart.restart_worldserver()
            weekly_restart.restart_worldserver()
        first, second = conn.request.call_args_list
        self.assertEqual(first, second)
        method, path, payload, headers = first.args
        self.assertEqual(method, "PATCH")
        self.assertEqual(path, "/apis/apps/v1/namespaces/wotlk/deployments/wotlk-worldserver"
                               "?fieldManager=flux-client-side-apply")
        self.assertEqual(headers["Content-Type"], "application/merge-patch+json")
        self.assertEqual(json.loads(payload), {"spec": {"template": {"metadata": {"annotations": {
            "homelab.cooked.beer/weekly-restart-job": "wotlk-weekly-restart-123",
        }}}}})

    def test_soap_reply_must_acknowledge_warning(self):
        ok = b'<Envelope xmlns:a="urn:AC"><Body><a:executeCommandResponse/></Body></Envelope>'
        fault = b'<Envelope><Body><Fault/></Body></Envelope>'
        with (patch.object(weekly_restart, "HTTPConnection") as http,
              patch.dict(os.environ, {"SOAP_USERNAME": "example", "SOAP_PASSWORD": "example"})):
            conn = http.return_value
            reply = conn.getresponse.return_value
            reply.status = 200
            reply.read.side_effect = [ok, fault]
            weekly_restart.announce("Scheduled restart in 1 minute.")
            self.assertIn(b"announce [Server] Scheduled restart in 1 minute.", conn.request.call_args.args[2])
            with self.assertRaisesRegex(RuntimeError, "did not acknowledge"):
                weekly_restart.announce("Scheduled restart in 1 minute.")

    def test_longhorn_capture_resumed_without_remote_retention(self):
        path = Path("infra/longhorn")
        bundle, = documents(path / "kustomization.yaml")
        self.assertIn("weekly-system-backup.yaml", bundle["resources"])
        self.assertNotIn("weekly-backup-retention.yaml", bundle["resources"])
        cronjob, = (doc for doc in documents(path / "weekly-system-backup.yaml")
                    if doc["kind"] == "CronJob")
        self.assertEqual(cronjob["metadata"]["name"], "longhorn-weekly-system-backup")
        self.assertIs(cronjob["spec"]["suspend"], False)
        self.assertEqual(cronjob["spec"]["startingDeadlineSeconds"], 900)
        self.assertEqual(cronjob["spec"]["concurrencyPolicy"], "Forbid")
