"""Shared private Kyverno issue publication and durable write-intent ledger.

Only the reviewed private Gitea repository is supported. Never log tokens,
untrusted response bodies or exception text.
"""
import hashlib
import json
import re
import ssl
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, build_opener, HTTPSHandler, HTTPRedirectHandler, ProxyHandler

REPO = "sam/homelab-security"
GITEA = "https://git.cooked.beer/api/v1"
REPO_ID = 11
ISSUE_PATH = "/repos/" + REPO + "/issues"
REPO_PATH = "/repos/" + REPO
KEY = re.compile(r"[0-9a-f]{64}\Z")
MAX_BODY = 128 * 1024


class PublisherFailure(Exception):
    """Static, fixed-namespace phase code; never include untrusted exception text."""
    def __init__(self, code):
        if not (code == "github_api" or code.startswith("github_api_")):
            code = "publisher_state"
        self.code = code
        super().__init__(code)


def boundary_failure(phase, exc):
    # Never print stringified HTTP/TLS exceptions: URLs or headers may leak.
    if isinstance(exc, HTTPError):
        category = "http_" + str(exc.code) if exc.code in (400, 401, 403, 404, 408, 409, 422, 429, 500, 502, 503, 504) else "http_other"
    elif isinstance(exc, (TimeoutError,)):
        category = "timeout"
    elif isinstance(exc, URLError):
        if isinstance(exc.reason, TimeoutError):
            category = "timeout"
        elif isinstance(exc.reason, ssl.SSLError):
            category = "tls"
        else:
            category = "connection"
    elif isinstance(exc, ssl.SSLError):
        category = "tls"
    else:
        category = "invalid_response"
    return PublisherFailure(phase + "_" + category)


def require(condition):
    if not condition:
        raise ValueError("publication_contract_invalid")


def marker(key):
    require(isinstance(key, str) and KEY.fullmatch(key))
    return "<!-- native-security:" + key + " -->"


def revision(item):
    return hashlib.sha256(json.dumps(item, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError("redirect_refused")


def request_json(opener, url, token, *, method="GET", payload=None, phase="github_api"):
    require(isinstance(url, str) and url.startswith(GITEA + "/") and len(url) < 1800)
    require(phase == "github_api")
    require(isinstance(token, str) and 0 < len(token) <= 8192
            and "\r" not in token and "\n" not in token)
    body = None if payload is None else json.dumps(payload, separators=(",", ":")).encode()
    req = Request(url, data=body, method=method, headers={
        "Authorization": "token " + token,
        "Accept": "application/json",
        "Content-Type": "application/json",
        "Accept-Encoding": "identity",
        "User-Agent": "security-native-publisher",
    })
    # Never replay an ambiguous write or retry issue-tracker requests here.
    try:
        with opener.open(req, timeout=15) as response:
            require(response.status in (200, 201) and
                    response.headers.get("Content-Encoding", "identity") == "identity")
            data = response.read(MAX_BODY + 1)
            require(len(data) <= MAX_BODY)
            return json.loads(data)
    except (HTTPError, URLError, OSError, UnicodeError, ValueError) as exc:
        raise boundary_failure(phase, exc) from None


class PrivateGitea:
    """Only the reviewed, private repository; no fallback or advisory API."""
    def __init__(self, token, requester=request_json):
        require(isinstance(token, str) and 0 < len(token) <= 8192
                and not any(ch.isspace() for ch in token))
        self.token = token
        self.requester = requester
        self.opener = build_opener(ProxyHandler({}), NoRedirect(), HTTPSHandler(
            context=ssl.create_default_context()))
        self.verify_private()

    def call(self, path, method="GET", body=None):
        if method == "GET":
            require(body is None and (path == REPO_PATH or
                    re.fullmatch(re.escape(ISSUE_PATH) +
                        r"(?:/[1-9][0-9]*(?:/comments)?|\?state=all&type=issues&limit=50&page=[1-9][0-9]*|/[1-9][0-9]*/comments\?limit=50&page=[1-9][0-9]*)", path)))
        elif method == "POST":
            require((path == ISSUE_PATH and isinstance(body, dict) and set(body) == {"title", "body"})
                    or (re.fullmatch(re.escape(ISSUE_PATH) + r"/[1-9][0-9]*/comments", path)
                        and isinstance(body, dict) and set(body) == {"body"}))
            self.verify_private()
        else:
            require(False)
        return self.requester(self.opener, GITEA + path, self.token,
                              method=method, payload=body)

    def verify_private(self):
        repo = self.call(REPO_PATH)
        require(isinstance(repo, dict) and type(repo.get("id")) is int
                and repo["id"] == REPO_ID and repo.get("full_name") == REPO
                and repo.get("private") is True and repo.get("has_issues") is True
                and repo.get("archived") is False)

    def search(self, key):
        # Enumerate open and closed issues; never depend on a search index.
        candidates = []
        for page in range(1, 21):
            part = self.call(ISSUE_PATH + "?state=all&type=issues&limit=50&page=" + str(page))
            require(isinstance(part, list) and len(part) <= 50)
            for item in part:
                require(isinstance(item, dict) and type(item.get("number")) is int
                        and item["number"] > 0 and isinstance(item.get("body"), str))
                if not item.get("pull_request") and marker(key) in item["body"]:
                    require(item["body"].count(marker(key)) == 1)
                    candidates.append(item)
            if len(part) < 50:
                require(len(candidates) <= 1)
                return candidates[0] if candidates else None
        require(False)

    def issue(self, number):
        require(type(number) is int and 0 < number < 10**9)
        return self.call(ISSUE_PATH + "/" + str(number))

    def create(self, title, body):
        return self.call(ISSUE_PATH, "POST", {"title": title, "body": body})

    def comments(self, number):
        require(type(number) is int and 0 < number < 10**9)
        comments = []
        for page in range(1, 8):
            part = self.call(ISSUE_PATH + "/" + str(number) + "/comments?limit=50&page=" + str(page))
            require(isinstance(part, list) and len(part) <= 50)
            comments.extend(part)
            require(len(comments) <= 300)
            if len(part) < 50:
                return comments
        require(False)

    def comment(self, number, body):
        require(type(number) is int and 0 < number < 10**9)
        return self.call(ISSUE_PATH + "/" + str(number) + "/comments", "POST", {"body": body})

class WriteBudgetDeferred(ValueError):
    """A local budget was exhausted before any write intent or remote POST."""


class DurablePublisher:
    def __init__(self, connection, github, now=None, *, renderer, fingerprint=revision, owns=None, create_limit=3):
        require(type(create_limit) is int and 1 <= create_limit <= 9)
        self.create_limit = create_limit
        self.renderer, self.fingerprint = renderer, fingerprint
        self.owns = owns or (lambda issue, key: issue["body"].count(marker(key)) == 1)
        self.db = connection
        self.github = github
        self.now = int(time.time()) if now is None else now
        self.db.execute("""CREATE TABLE IF NOT EXISTS issues
            (key TEXT PRIMARY KEY, number INTEGER, revision TEXT,
             pending_create INTEGER NOT NULL DEFAULT 0, pending_update TEXT)""")
        self.db.execute("""CREATE TABLE IF NOT EXISTS writes
            (at INTEGER NOT NULL, action TEXT NOT NULL)""")

    def reserve(self, action):
        with self.db:
            self.db.execute("DELETE FROM writes WHERE at < ?", (self.now - 86400,))
            hourly = self.db.execute("SELECT count(*) FROM writes WHERE at >= ?",
                                     (self.now-3600,)).fetchone()[0]
            creates = self.db.execute("SELECT count(*) FROM writes WHERE action='create'").fetchone()[0]
            if hourly >= 10 or (action == "create" and creates >= self.create_limit):
                raise WriteBudgetDeferred("write_budget_deferred")
            self.db.execute("INSERT INTO writes VALUES (?,?)", (self.now, action))

    def sync(self, item):
        title, body = self.renderer(item)
        fp = self.fingerprint(item)
        key = item["key"]
        row = self.db.execute(
            "SELECT number,revision,pending_create,pending_update FROM issues WHERE key=?",
            (key,)).fetchone()
        if row is None:
            found = self.github.search(key)
            if found is not None:
                number = found.get("number")
                require(type(number) is int and number > 0)
                with self.db:
                    self.db.execute("INSERT INTO issues VALUES (?,?,?,0,NULL)",
                                    (key, number, fp if body == found.get("body") else None))
                row = (number, fp if body == found.get("body") else None, 0, None)
            else:
                # Intent DURABLE before a potentially ambiguous external POST.
                self.reserve("create")
                with self.db:
                    self.db.execute("INSERT INTO issues VALUES (?,NULL,NULL,1,NULL)", (key,))
                created = self.github.create(title, body)
                number = created.get("number")
                require(type(number) is int and 0 < number < 10**9 and
                        created.get("body") == body)
                with self.db:
                    self.db.execute("UPDATE issues SET number=?,revision=?,pending_create=0 WHERE key=?",
                                    (number, fp, key))
                return "created"
        number, published, pending_create, pending_update = row
        if pending_create:
            # A crash/timeout during create: search can reconcile, but never
            # send a second create on absence; human review is then required.
            found = self.github.search(key)
            if found is None:
                return "pending_manual_create"
            number = found.get("number")
            require(type(number) is int and number > 0)
            with self.db:
                self.db.execute("UPDATE issues SET number=?,pending_create=0 WHERE key=?",
                                (number,key))
            published = None
        issue = self.github.issue(number)
        require(issue.get("number") == number and not issue.get("pull_request")
                and isinstance(issue.get("body"), str)
                and self.owns(issue, key))
        if issue.get("state") != "open":
            return "human_closed"
        if pending_update:
            code = "<!-- native-security-update:" + key + ":" + pending_update + " -->"
            found = any(code in (c.get("body") or "") for c in self.github.comments(number))
            if not found:
                return "pending_manual_update"
            with self.db:
                self.db.execute("UPDATE issues SET revision=?,pending_update=NULL WHERE key=?",
                                (pending_update, key))
            published = pending_update
        if published == fp:
            return "unchanged"
        # Preserve human edits and notes: never replace a remote issue body.
        # A pending comment intent is also never blindly replayed after failure.
        self.reserve("comment")
        with self.db:
            self.db.execute("UPDATE issues SET pending_update=? WHERE key=?", (fp,key))
        comment = "<!-- native-security-update:" + key + ":" + fp + " -->\n" + body.replace(
            marker(key) + "\n", "", 1)
        self.github.comment(number, comment)
        with self.db:
            self.db.execute("UPDATE issues SET revision=?,pending_update=NULL WHERE key=?",
                            (fp,key))
        return "updated"
