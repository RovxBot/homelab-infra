import copy
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

MODULE = Path(__file__).resolve().parents[1] / "config/migrate-vlan60-proxies.py"
spec = importlib.util.spec_from_file_location("proxy_migration", MODULE)
migration = importlib.util.module_from_spec(spec)
spec.loader.exec_module(migration)


def fixture():
    return {
        "version": 3, "minor_version": 2, "key": "http",
        "data": {
            "yaml_migration_done": True,
            "pending": None,
            "stable": {
                "use_x_forwarded_for": True,
                "trusted_proxies": ["192.168.1.190/32", "192.168.1.193/32", "fd00::1/128"],
                "server_port": 8123, "ip_ban_enabled": True,
                "cors_allowed_origins": ["https://example.invalid"],
                "ssl_profile": "test-profile", "login_attempts_threshold": 5,
                "created_at": "2026-12-28T00:00:00Z",
                "error": None, "error_message": None,
            },
        },
    }


class TrustedProxyMigrationTests(unittest.TestCase):
    def test_updates_only_the_proxy_list(self):
        document = fixture()
        expected = copy.deepcopy(document)
        expected["data"]["stable"]["trusted_proxies"] = ["fd00::1/128", *migration.TARGETS]
        self.assertTrue(migration.update_store(document))
        self.assertEqual(document, expected)
        self.assertFalse(migration.update_store(document))

    def test_existing_valid_entries_are_preserved(self):
        document = fixture()
        proxies = document["data"]["stable"]["trusted_proxies"]
        valid = ["fd00::1/128", "192.168.1.154", "10.70.60.10",
                 "10.70.60.13/32", "10.70.60.16/30"]
        proxies.extend(valid[1:] + ["192.168.1.191"])
        self.assertTrue(migration.update_store(document))
        self.assertEqual(document["data"]["stable"]["trusted_proxies"],
                         valid + ["10.70.60.12/32", "10.70.60.14/32", "10.70.60.15/32"])

    def test_refuses_pending_or_incompatible_store(self):
        for change in ("version", "pending", "migration", "forwarded", "invalid"):
            with self.subTest(change=change):
                document = fixture()
                data = document["data"]
                if change == "version":
                    document["minor_version"] = 3
                elif change == "pending":
                    data["pending"] = copy.deepcopy(data["stable"])
                elif change == "migration":
                    data["yaml_migration_done"] = False
                elif change == "forwarded":
                    data["stable"]["use_x_forwarded_for"] = False
                else:
                    data["stable"]["trusted_proxies"] = ["bad network"]
                with self.assertRaises(ValueError):
                    migration.update_store(document)

    def test_backup_and_marker_and_idempotency(self):
        with tempfile.TemporaryDirectory() as directory:
            storage = Path(directory) / "http"
            document = fixture()
            document["data"]["stable"]["trusted_proxies"].extend(
                ["10.70.60.10/32", "10.70.60.13/32"])
            original = json.dumps(document).encode()
            storage.write_bytes(original)
            storage.chmod(0o600)
            previous_backup = storage.with_name("http.pre-vlan60-proxies")
            previous_marker = storage.with_name("http.vlan60-proxies-applied")
            previous_backup.write_bytes(b"v1 backup")
            previous_marker.write_bytes(b"completed\n")
            migration.migrate(storage)
            self.assertEqual(previous_backup.read_bytes(), b"v1 backup")
            self.assertEqual(previous_marker.read_bytes(), b"completed\n")
            updated = storage.read_bytes()
            self.assertEqual(storage.with_name("http.pre-vlan60-proxies-v2").read_bytes(), original)
            self.assertEqual(storage.stat().st_mode & 0o777, 0o600)
            self.assertEqual(storage.with_name("http.pre-vlan60-proxies-v2").stat().st_mode & 0o777, 0o600)
            self.assertTrue(storage.with_name("http.vlan60-proxies-v2-applied").exists())
            migration.migrate(storage)
            self.assertEqual(storage.read_bytes(), updated)

    def test_failed_preflight_does_not_write(self):
        with tempfile.TemporaryDirectory() as directory:
            storage = Path(directory) / "http"
            document = fixture()
            document["data"]["pending"] = {}
            original = json.dumps(document).encode()
            storage.write_bytes(original)
            storage.chmod(0o600)
            with self.assertRaises(ValueError):
                migration.migrate(storage)
            self.assertEqual(storage.read_bytes(), original)
            self.assertEqual(list(Path(directory).iterdir()), [storage])

    def test_missing_proxy_configuration_refuses_existing_store(self):
        document = fixture()
        del document["data"]["stable"]["trusted_proxies"]
        with self.assertRaisesRegex(ValueError, "trusted proxy list"):
            migration.update_store(document)

    def test_fresh_install_is_not_bootstrapped_or_modified(self):
        with tempfile.TemporaryDirectory() as directory:
            migration.migrate(Path(directory) / "http")
            self.assertEqual(list(Path(directory).iterdir()), [])
        yaml = MODULE.with_name("configuration.yaml").read_text()
        http = yaml.split("\nhttp:\n", 1)[1].split("\n\n", 1)[0]
        self.assertIn("  use_x_forwarded_for: true", http.splitlines())
        self.assertEqual([line.removeprefix("    - ") for line in http.splitlines()
                          if line.startswith("    - ")], list(migration.TARGETS))


if __name__ == "__main__":
    unittest.main()
