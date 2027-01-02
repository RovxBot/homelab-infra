import importlib.util
import pathlib
import unittest

MODULE = pathlib.Path(__file__).resolve().parents[2] / "terraform/oci-free-tier/reconcile_wireguard_edge_routes.py"
spec = importlib.util.spec_from_file_location("edge_routes", MODULE)
edge = importlib.util.module_from_spec(spec)
spec.loader.exec_module(edge)

CONFIG = """[Interface]
PrivateKey = fake-test-only
Address = 10.77.0.1/24

[Peer]
PublicKey = fake-cluster
AllowedIPs = 10.77.0.2/32, 192.168.1.197/32 # cluster

[Peer]
PublicKey = fake-admin
AllowedIPs = 10.77.0.3/32
"""


class EdgeRouteTests(unittest.TestCase):
    def test_adds_missing_exact_routes_to_cluster_only(self):
        updated = edge.reconcile(CONFIG)
        self.assertIn("AllowedIPs = 10.77.0.2/32, 192.168.1.197/32, 192.168.1.47/32, 10.70.60.17/32, 10.70.60.14/32 # cluster", updated)
        self.assertEqual(updated.split("[Peer]")[-1], CONFIG.split("[Peer]")[-1])
        self.assertEqual(updated.split("[Peer]")[0], CONFIG.split("[Peer]")[0])
        self.assertEqual(edge.reconcile(updated), updated)

    def test_missing_or_duplicate_cluster_peer_fails(self):
        with self.assertRaises(ValueError):
            edge.reconcile(CONFIG.replace("10.77.0.2/32", "10.77.0.4/32"))
        with self.assertRaises(ValueError):
            edge.reconcile(CONFIG + "\n[Peer]\nAllowedIPs = 10.77.0.2/32\n")

    def test_conflicting_route_fails(self):
        for prefix in ("10.70.60.14/32", "10.70.60.0/27", "192.168.1.47/32"):
            with self.subTest(prefix=prefix), self.assertRaises(ValueError):
                edge.reconcile(CONFIG.replace("10.77.0.3/32", f"10.77.0.3/32, {prefix}"))

    def test_multiple_allowed_ips_lines_preserved(self):
        config = CONFIG.replace("192.168.1.197/32 # cluster", "192.168.1.197/32 # cluster\nAllowedIPs = 192.168.1.47/32")
        updated = edge.reconcile(config)
        self.assertIn("AllowedIPs = 192.168.1.47/32", updated)
        self.assertEqual(updated.count("192.168.1.47/32"), 1)

    def test_invalid_input_refuses_without_disclosing_value(self):
        with self.assertRaisesRegex(ValueError, "Invalid WireGuard AllowedIPs"):
            edge.reconcile(CONFIG.replace("10.77.0.2/32", "invalid-test-value"))


if __name__ == "__main__":
    unittest.main()
