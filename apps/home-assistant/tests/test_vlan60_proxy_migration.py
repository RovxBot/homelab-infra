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
    def test_only_missing_addresses_are_appended(self):
        document = fixture()
        expected = copy.deepcopy(document)
        expected["data"]["stable"]["trusted_proxies"].extend(migration.TARGETS)
        self.assertEqual(migration.update_store(document), list(migration.TARGETS))
        self.assertEqual(document, expected)
        self.assertEqual(migration.update_store(document), [])

    def test_existing_network_coverage_is_preserved(self):
        document = fixture()
        document["data"]["stable"]["trusted_proxies"].append("10.70.60.10/32")
        self.assertEqual(migration.update_store(document), ["10.70.60.13/32"])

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
            original = json.dumps(fixture()).encode()
            storage.write_bytes(original)
            migration.migrate(storage)
            updated = storage.read_bytes()
            self.assertEqual(storage.with_name("http.pre-vlan60-proxies").read_bytes(), original)
            self.assertEqual(storage.stat().st_mode & 0o777, 0o600)
            self.assertEqual(storage.with_name("http.pre-vlan60-proxies").stat().st_mode & 0o777, 0o600)
            self.assertTrue(storage.with_name("http.vlan60-proxies-applied").exists())
            migration.migrate(storage)
            self.assertEqual(storage.read_bytes(), updated)

    def test_failed_preflight_does_not_write(self):
        with tempfile.TemporaryDirectory() as directory:
            storage = Path(directory) / "http"
            document = fixture()
            document["data"]["pending"] = {}
            original = json.dumps(document).encode()
            storage.write_bytes(original)
            with self.assertRaises(ValueError):
                migration.migrate(storage)
            self.assertEqual(storage.read_bytes(), original)
            self.assertEqual(list(Path(directory).iterdir()), [storage])

    def test_fresh_install_is_not_bootstrapped_or_modified(self):
        with tempfile.TemporaryDirectory() as directory:
            migration.migrate(Path(directory) / "http")
            self.assertEqual(list(Path(directory).iterdir()), [])


if __name__ == "__main__":
    unittest.main()
