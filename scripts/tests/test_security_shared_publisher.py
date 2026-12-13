"""Shared private publisher durability, destination and transport regressions; no network."""
import importlib.util
import pathlib
import sqlite3
import unittest
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parents[2]
SOURCE = ROOT / "infra/observability/security-incident-publisher/publisher.py"
spec = importlib.util.spec_from_file_location("shared_publisher", SOURCE)
pub = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pub)


def incident():
    return {"key": "a"*64, "count": 1, "last": "2026-11-24T04:43:52Z"}


def render(item):
    return "Synthetic policy finding", pub.marker(item["key"]) + "\nCount: " + str(item["count"])


class FakeGitHub:
    def __init__(self):
        self.issues = {}
        self.next_id = 2001
        self.create_calls = 0
        self.comments_written = 0
        self.fail_after_create = False
        self.fail_before_create = False
        self.fail_after_comment = False

    def search(self, key):
        items = [x for x in self.issues.values() if pub.marker(key) in x["body"]]
        if len(items) > 1:
            raise AssertionError("duplicate GitHub issues")
        return items[0] if items else None

    def create(self, title, body):
        self.create_calls += 1
        if self.fail_before_create:
            raise OSError("ambiguous failure containing a secret")
        number = self.next_id
        self.next_id += 1
        self.issues[number] = {"number":number, "title":title, "body":body,
                               "state":"open", "comments":0}
        if self.fail_after_create:
            raise OSError("simulated timeout after successful create")
        return self.issues[number]

    def issue(self, number):
        return self.issues[number]

    def comments(self, number):
        return self.issues[number].get("comment_items", [])

    def comment(self, number, body):
        self.comments_written += 1
        self.issues[number].setdefault("comment_items", []).append({"body":body})
        self.issues[number]["comments"] += 1
        if self.fail_after_comment:
            raise OSError("simulated uncertain comment")
        return {"id":self.comments_written}


class PublisherTests(unittest.TestCase):
    def setUp(self):
        self.github = FakeGitHub()
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.writer = pub.DurablePublisher(self.db, self.github, now=1795600000, renderer=render)
        self.entry = incident()

    def sync(self, entry=None):
        return self.writer.sync(entry or self.entry)

    def test_safe_failure_diagnostics_never_include_token_or_remote_exception(self):
        import urllib.error
        class RefusingOpener:
            def __init__(self, failure):
                self.failure = failure
                self.calls = 0

            def open(self, *unused, **kwargs):
                self.calls += 1
                raise self.failure

        for error, code in (
            (TimeoutError("Bearer TOP_SECRET"), "github_api_timeout"),
            (urllib.error.HTTPError("https://private.example", 403, "Bearer TOP_SECRET", {}, None),
             "github_api_http_403"),
            (urllib.error.URLError("TOKEN_UNTRUSTED_HOST"), "github_api_connection"),
        ):
            for method in ("GET", "POST"):
                with self.subTest(code=code, method=method):
                    opener = RefusingOpener(error)
                    with self.assertRaises(pub.PublisherFailure) as raised:
                        pub.request_json(opener, pub.GITEA + pub.ISSUE_PATH, "PRIVATE_TOKEN", method=method)
                    self.assertEqual(raised.exception.code, code)
                    self.assertEqual(opener.calls, 1)
                    for private in ("SECRET", "TOKEN", "private.example"):
                        self.assertNotIn(private, str(raised.exception))
        opener = RefusingOpener(TimeoutError())
        for url in ("https://api.github.com/repos/example/private", "https://kubernetes.default.svc/api",
                    pub.GITEA + ".example/issues"):
            with self.assertRaises(ValueError):
                pub.request_json(opener, url, "PRIVATE_TOKEN")
        self.assertEqual(opener.calls, 0)

    def test_renderer_required_and_marker_compatibility(self):
        with self.assertRaises(TypeError):
            pub.DurablePublisher(self.db, self.github)
        self.assertEqual(pub.marker("a"*64), "<!-- native-security:" + "a"*64 + " -->")
        with self.assertRaises(ValueError):
            pub.marker("invalid")

    def test_new_occurrence_comments_without_overwriting_human_notes(self):
        self.sync()
        issue = next(iter(self.github.issues.values()))
        issue["body"] += "\n\n## Human investigation\nPreserve this note."
        changed = dict(self.entry,count=2,last="2026-11-24T05:00:00Z")
        self.assertEqual(self.sync(changed),"updated")
        self.assertEqual(self.sync(changed),"unchanged")
        self.assertIn("Preserve this note",issue["body"])
        self.assertEqual(self.github.create_calls,1)
        self.assertEqual(self.github.comments_written,1)
        issue["state"]="closed"
        self.assertEqual(self.sync(dict(changed,count=3)),"human_closed")
        self.assertEqual(self.github.comments_written,1)

    def test_ambiguous_create_does_not_retry_even_after_database_reopen(self):
        self.github.fail_before_create = True
        with self.assertRaises(OSError):
            self.sync()
        self.github.fail_before_create = False
        self.writer = pub.DurablePublisher(self.db,self.github,now=1795600600,renderer=render)
        self.assertEqual(self.sync(),"pending_manual_create")
        self.assertEqual(self.github.create_calls,1)

    def test_timeout_after_remote_create_reconciles_without_second_create(self):
        self.github.fail_after_create=True
        with self.assertRaises(OSError):
            self.sync()
        self.github.fail_after_create=False
        self.assertIn(self.sync(),("updated","unchanged"))
        self.assertEqual(self.github.create_calls,1)

    def test_ambiguous_update_is_not_reposted(self):
        self.sync()
        entry=dict(self.entry,count=2,last="2026-11-24T05:00:00Z")
        self.github.fail_after_comment=True
        with self.assertRaises(OSError):
            self.sync(entry)
        self.github.fail_after_comment=False
        self.assertEqual(self.sync(entry),"unchanged")
        self.assertEqual(self.github.comments_written,1)

    def test_daily_create_and_hourly_write_budget(self):
        for index in range(3):
            key=f"{index+10:064x}"
            self.assertEqual(self.sync(dict(self.entry,key=key)),"created")
        with self.assertRaises(ValueError):
            self.sync(dict(self.entry,key="f"*64))
        self.assertEqual(self.github.create_calls,3)

class PrivateDestinationTests(unittest.TestCase):
    def setUp(self):
        self.repo={"id":pub.REPO_ID,"full_name":pub.REPO,"private":True,
                   "has_issues":True,"archived":False}
        self.calls=[]
        self.issues=[]

    def request(self, opener, url, token, *, method="GET", payload=None):
        self.calls.append((url,method,payload))
        if url==pub.GITEA+pub.REPO_PATH:
            return dict(self.repo)
        if method=="GET" and "?state=all&" in url:
            return self.issues
        if method=="POST":
            return {"number":1, **payload}
        raise AssertionError("Unexpected request")

    def test_private_repository_identity_verified_before_every_write(self):
        client=pub.PrivateGitea("test-token",requester=self.request)
        client.create("title","body")
        self.assertEqual([method for _,method,_ in self.calls],["GET","GET","POST"])
        self.repo["private"]=False
        with self.assertRaises(ValueError):
            client.create("title","body")
        self.assertEqual([method for _,method,_ in self.calls].count("POST"),1)
        for changed in ({"private":False},{"id":999},{"full_name":"other/repo"},
                        {"has_issues":False},{"archived":True}):
            with self.subTest(changed=changed):
                self.repo.update(private=True,id=pub.REPO_ID,full_name=pub.REPO,
                                 has_issues=True,archived=False)
                self.repo.update(changed)
                with self.assertRaises(ValueError):
                    pub.PrivateGitea("test-token",requester=self.request)

    def test_fixed_endpoint_no_arbitrary_routes_or_methods(self):
        client=pub.PrivateGitea("test-token",requester=self.request)
        for path,method in (("/repos/other/repo/issues","POST"),
                            ("/repos/"+pub.REPO+"/security-advisories","POST"),
                            (pub.ISSUE_PATH+"/1","PATCH"),
                            (pub.ISSUE_PATH+"/../issues","GET")):
            with self.subTest(path=path,method=method), self.assertRaises(ValueError):
                client.call(path,method,{"body":"forbidden"} if method!="GET" else None)
        self.assertEqual(len(self.calls),1)

    def test_dedup_includes_closed_and_refuses_duplicate_markers(self):
        client=pub.PrivateGitea("test-token",requester=self.request)
        key="a"*64
        self.issues=[{"number":12,"state":"closed","body":pub.marker(key)}]
        self.assertEqual(client.search(key)["number"],12)
        self.issues.append({"number":13,"body":pub.marker(key)})
        with self.assertRaises(ValueError):
            client.search(key)

    def test_no_issue_state_mutation(self):
        client = pub.PrivateGitea("test-token", requester=self.request)
        for state in ("closed", "open"):
            with self.assertRaises(ValueError):
                client.call(pub.ISSUE_PATH + "/1", "PATCH", {"state": state})
        self.assertFalse(hasattr(client, "close_cve"))
        self.assertFalse(hasattr(client, "reopen_cve"))
        self.assertEqual(len(self.calls), 1)


if __name__ == "__main__":
    unittest.main()
