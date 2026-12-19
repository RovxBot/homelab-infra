"""Offline contracts for the disposable pinned Gatus DNS qualification."""
from copy import deepcopy
import importlib.util
from pathlib import Path
import socket
import struct
import unittest

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("gatus_private_dns_fixture", ROOT / "scripts/tests/fixtures/gatus_private_dns.py")
fixture = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(fixture)


def query(name, qtype=1):
    labels = b"".join(bytes([len(label)]) + label.encode() for label in name.rstrip(".").split("."))
    return struct.pack("!6H", 1234, 0x0100, 1, 0, 0, 0) + labels + b"\0" + struct.pack("!HH", qtype, 1)


def incident(name):
    return {"title": f"alert(gatus): cluster/{name}", "body": "An alert failed 3 time(s) in a row"}


class GatusFixtureTests(unittest.TestCase):
    def test_config_reuses_production_thresholds_and_only_mock_destinations(self):
        gatus, mock, data = fixture.build_config("172.31.0.2")
        self.assertEqual(gatus, "twinproduction/gatus:v5.34.0@sha256:3fff895e77d35ee62e898860f4613755bc2344127d93e3f326429d40270e2115")
        self.assertRegex(mock, r"^python:.*@sha256:[a-f0-9]{64}$")
        self.assertEqual(data["storage"], {"type": "sqlite", "path": "/data/data.db"})
        github = data["alerting"]["github"]
        self.assertEqual(github["repository-url"], "http://172.31.0.2:8081/fixture/private-dns")
        self.assertEqual(github["token"], fixture.TOKEN)
        self.assertEqual(github["default-alert"]["failure-threshold"], 3)
        self.assertEqual(github["default-alert"]["success-threshold"], 2)
        self.assertIs(github["default-alert"]["send-on-resolved"], True)
        self.assertEqual({ep["name"] for ep in data["endpoints"]}, set(fixture.ENDPOINTS))
        for ep in data["endpoints"]:
            self.assertEqual(ep["url"], "172.31.0.2:5353")
            self.assertEqual(ep["interval"], "2s")
            self.assertEqual(ep["conditions"], fixture.ENDPOINTS[ep["name"]][1])
        with self.assertRaises(ValueError):
            fixture.build_config("8.8.8.8")

    def test_wire_responses(self):
        for name, (qname, _) in fixture.ENDPOINTS.items():
            state = fixture.State()
            for index, healthy in enumerate(fixture.SEQUENCE, 1):
                packet = query(qname)
                reply = state.dns(packet)
                identity, flags, qd, an, ns, ar = struct.unpack("!6H", reply[:12])
                self.assertEqual((identity, qd, ns, ar), (1234, 1, 0, 0))
                self.assertTrue(flags & 0x8000)
                self.assertEqual(reply[12:len(packet)], packet[12:])
                if an:
                    address = socket.inet_ntoa(reply[-4:])
                else:
                    address = None
                rcode = flags & 15
                expected = (rcode == 3 if name == "private-dns-unknown"
                            else rcode == 0 and address == "10.96.0.1" if name == "private-dns-kubernetes"
                            else rcode == 0 and address is not None)
                self.assertEqual(expected, healthy, (name, index, address, rcode))

    def test_malformed_or_unapproved_dns_question_rejected(self):
        for packet in (b"short", query("other.example."), query(next(iter(fixture.QUERY_NAMES)), 28)):
            with self.assertRaises(ValueError):
                fixture.question(packet)

    def test_alert_receiver_and_native_report_contract(self):
        state = fixture.State()
        self.assertEqual(state.api("GET", "/api/v3/user", {}, {}), (200, {"login": "fixture"}))
        for name, (qname, _) in fixture.ENDPOINTS.items():
            for step in range(1, len(fixture.SEQUENCE) + 1):
                state.dns(query(qname))
                if step in (2, 3, 5, 6):
                    with self.assertRaises(ValueError):
                        state.api("POST", fixture.API_PATH, {}, incident(name))
                if step == 7:
                    status, issue = state.api("POST", fixture.API_PATH, {}, incident(name))
                    self.assertEqual(status, 201)
                    path = fixture.API_PATH + "/" + str(issue["number"])
                if step in (8, 9, 10, 11):
                    with self.assertRaises(ValueError):
                        state.api("POST", fixture.API_PATH, {}, incident(name))
                    with self.assertRaises(ValueError):
                        state.api("PATCH", path, {}, {"state": "closed"})
                if step == 12:
                    with self.assertRaises(ValueError):
                        state.api("GET", fixture.API_PATH, {"state": ["open"]}, {})
                    _, issues = state.api("GET", fixture.API_PATH, {"state": ["open"], "creator": ["fixture"]}, {})
                    self.assertIn(fixture.DECOY, issues)
                    with self.assertRaises(ValueError):
                        state.api("PATCH", fixture.API_PATH + "/999", {}, {"state": "closed"})
                    with self.assertRaises(ValueError):
                        state.api("PATCH", path, {}, {"state": "closed", "body": "changed"})
                    self.assertEqual(state.api("PATCH", path, {}, {"state": "closed"})[0], 200)

        statuses = [{"name": name, "group": "cluster",
                     "results": [{"timestamp": f"2026-12-18T00:00:{i:02d}Z", "success": success}
                                 for i, success in enumerate(fixture.SEQUENCE)]}
                    for name in fixture.ENDPOINTS]
        self.assertTrue(fixture.assert_report(state.report(), statuses))
        wrong = deepcopy(statuses)
        wrong[0]["results"][1]["success"] = True
        with self.assertRaises(AssertionError):
            fixture.assert_report(state.report(), wrong)
        self.assertFalse(fixture.assert_report(state.report(), statuses[:2]))
        mock = state.report()
        mock["events"].pop()
        with self.assertRaises(AssertionError):
            fixture.assert_report(mock, statuses)


if __name__ == "__main__":
    unittest.main()
