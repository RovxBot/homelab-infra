"""Guard WotLK MySQL 8.4 game writer restoration (#2644) and existing maintenance holds (#2498)."""

from pathlib import Path
import json
import os
import subprocess
import tempfile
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
        self.assertEqual(spec["schedule"], "0 5 * * 3")
        self.assertEqual(spec["timeZone"], "Australia/Adelaide")
        self.assertEqual(spec["concurrencyPolicy"], "Forbid")
        self.assertEqual(spec["startingDeadlineSeconds"], 900)
        job = spec["jobTemplate"]["spec"]
        self.assertEqual(job["backoffLimit"], 0)
        pod = job["template"]["spec"]
        self.assertEqual(pod["restartPolicy"], "Never")
        self.assertEqual(pod["serviceAccountName"], "wotlk-restart")
        helper, = pod["containers"]
        self.assertEqual(helper["command"], ["/bin/kubectl"])
        args = helper["args"]
        self.assertEqual(args[3:5], ["patch", "deployment/wotlk-worldserver"])
        self.assertIn("--field-manager=flux-client-side-apply", args)
        patch, = [arg.removeprefix("--patch=") for arg in args if arg.startswith("--patch=")]
        self.assertEqual(json.loads(patch), {"spec": {"template": {"metadata": {"annotations": {
            "homelab.cooked.beer/weekly-restart-job": "$(RESTART_JOB)",
        }}}}})
        self.assertEqual(helper["env"], [{"name": "RESTART_JOB", "valueFrom": {"fieldRef": {
            "fieldPath": "metadata.labels['batch.kubernetes.io/job-name']",
        }}}])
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
            "verbs": ["get", "patch"],
        }])
        self.assertEqual(binding["subjects"], [{
            "kind": "ServiceAccount", "name": "wotlk-restart", "namespace": "wotlk",
        }])
        self.assertEqual(binding["roleRef"]["name"], role["metadata"]["name"])

        world = resources(app, "Deployment")["wotlk-worldserver"]
        world_pod = world["template"]["spec"]
        worldserver, = [c for c in world_pod["containers"] if c["name"] == "worldserver"]
        self.assertIn("exec /azerothcore/env/dist/bin/worldserver", worldserver["command"][-1])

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
