#!/usr/bin/env python3
"""Publish only verified, non-destructive Git refs to read-only pull mirrors.

GitHub is fetched into a separate candidate ref namespace. Gitea pulls from this
service, never GitHub directly. Removed branches can be retained explicitly;
network errors, other removed refs, changed tags, non-fast-forward branches,
failed LFS fetches and failed bundle verification prevent publication. An API
proxy prevents the metadata mirror bypassing that source.
"""
import argparse
import base64
import datetime as dt
import hashlib
import hmac
import http.server
import json
import os
import pathlib
import re
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from zoneinfo import ZoneInfo


# Match the Saturday slot and the combined start and Job deadlines in apps/gitea/backups.yaml.
BACKUP_TIMEZONE = "Australia/Adelaide"
BACKUP_WEEKDAY = 5
BACKUP_START = dt.time(2, 15)
BACKUP_WINDOW_SECONDS = 900 + 3600
MIN_BACKUP_SPACE_BYTES = 1073741824


def weekly_backup_is_current(success, now):
    timezone = ZoneInfo(BACKUP_TIMEZONE)
    today = dt.datetime.fromtimestamp(now, timezone).date()
    saturday = today - dt.timedelta(days=(today.weekday() - BACKUP_WEEKDAY) % 7)
    start = dt.datetime.combine(saturday, BACKUP_START, timezone).timestamp()
    if success < start and now < start + BACKUP_WINDOW_SECONDS:
        previous_saturday = saturday - dt.timedelta(days=7)
        start = dt.datetime.combine(previous_saturday, BACKUP_START, timezone).timestamp()
    return start <= success <= min(now, start + BACKUP_WINDOW_SECONDS)


def git(repo, *args, data=None, env=None):
    result = subprocess.run(["git", "--git-dir=" + str(repo), *args], input=data,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            env=env, timeout=1800)
    if result.returncode:
        # Do not relay remote error text: it may contain credential-bearing URLs.
        raise RuntimeError("Git operation failed: " + args[0])
    return result.stdout.decode().strip()


def refs(repo, prefix):
    rows = git(repo, "for-each-ref", "--format=%(refname) %(objectname)", prefix)
    return dict(row.split(" ", 1) for row in rows.splitlines())


def verify_changes(repo, old, new):
    for ref, previous in old.items():
        if ref not in new:
            raise RuntimeError("Approval required: deleted " + ref)
        if new[ref] == previous:
            continue
        if ref.startswith("refs/tags/"):
            raise RuntimeError("Approval required: changed " + ref)
        result = subprocess.run(["git", "--git-dir=" + str(repo), "merge-base",
                                 "--is-ancestor", previous, new[ref]],
                                capture_output=True, timeout=60)
        if result.returncode:
            raise RuntimeError("Approval required: rewritten or unverifiable " + ref)


def sync_repo(root, config, source_url=None, fetch_lfs=True):
    repo = root / "git" / (config["name"] + ".git")
    repo.parent.mkdir(parents=True, exist_ok=True)
    if not repo.exists():
        subprocess.run(["git", "init", "--bare", str(repo)], check=True,
                       capture_output=True)
        git(repo, "config", "http.receivepack", "false")
        git(repo, "config", "uploadpack.hideRefs", "refs/candidate/")
    url = source_url or "https://github.com/" + config["source"] + ".git"
    git(repo, "config", "remote.origin.url", url)
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0")
    token = os.environ.get("GITHUB_TOKEN", "")
    if token and source_url is None:
        auth = base64.b64encode(("x-access-token:" + token).encode()).decode()
        env.update(GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="http.https://github.com/.extraHeader",
                   GIT_CONFIG_VALUE_0="Authorization: Basic " + auth)
    git(repo, "fetch", "--atomic", "--prune", "--no-tags", "origin",
        "+refs/heads/*:refs/candidate/heads/*",
        "+refs/tags/*:refs/candidate/tags/*", env=env)
    new = {k.replace("refs/candidate/", "refs/", 1): v
           for k, v in refs(repo, "refs/candidate/").items()}
    branch = "refs/heads/" + config["default_branch"]
    if branch not in new:
        raise RuntimeError("Required default branch is unavailable")
    if config.get("required_commit"):
        git(repo, "cat-file", "-e", config["required_commit"] + "^{commit}")
    old = refs(repo, "refs/heads/") | refs(repo, "refs/tags/")
    # Retain upstream-deleted branches at their last accepted tips. This keeps
    # recovery history reachable without stalling unrelated fast-forward updates.
    # Missing default branches, deleted tags and recreated/re-written branches
    # still fail the normal checks.
    retained = {ref: sha for ref, sha in old.items()
                if ref.startswith("refs/heads/") and ref not in new}
    if config.get("retain_deleted_branches", False):
        new = retained | new
    verify_changes(repo, old, new)
    # Fetch every reachable LFS object before publishing any new Git refs.
    if fetch_lfs:
        git(repo, "lfs", "fetch", "--all", "origin", env=env)
        git(repo, "lfs", "fsck", "--objects", new[branch], env=env)
    if old and old != new:
        directory = root / "bundles" / config["name"]
        directory.mkdir(parents=True, exist_ok=True)
        stamp = str(time.time_ns())
        temporary = directory / (stamp + ".partial")
        git(repo, "bundle", "create", str(temporary), "--branches", "--tags")
        git(repo, "bundle", "verify", str(temporary))
        final = directory / (stamp + ".bundle")
        temporary.replace(final)
        with final.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        final.with_suffix(".sha256").write_text(digest + "  " + final.name + "\n")
    commands = ["start"]
    for ref, sha in sorted(new.items()):
        commands.append("update " + ref + " " + sha + " " + old.get(ref, "0" * 40))
    commands.extend(["prepare", "commit", ""])
    git(repo, "update-ref", "--stdin", data="\n".join(commands).encode())
    git(repo, "symbolic-ref", "HEAD", branch)
    git(repo, "fsck", "--full", "--no-dangling")
    return {"last_success": int(time.time()), "refs": new, "error": None,
            "retained_deleted_branches": retained if config.get("retain_deleted_branches", False) else {}}


class Protection:
    def __init__(self, root, config):
        self.root, self.config = root, config
        self.lock = threading.Lock()
        self.status_path = root / "status.json"
        self.status = json.loads(self.status_path.read_text()) if self.status_path.exists() else {}

    def sync(self):
        if not self.config.get("sync_enabled", True):
            print(json.dumps({"sync_enabled": False, "status": "local Gitea repositories are authoritative"}), flush=True)
            return
        if not self.lock.acquire(blocking=False):
            raise RuntimeError("Synchronization already running")
        try:
            for repo in self.config["repositories"]:
                name = repo["name"]
                previous = self.status.get(name, {})
                try:
                    self.status[name] = sync_repo(self.root, repo)
                    print(json.dumps({"repository": name, "status": "published"}), flush=True)
                except Exception as error:
                    self.status[name] = previous | {"error": str(error), "last_attempt": int(time.time())}
                    print(json.dumps({"repository": name, "status": "blocked", "error": str(error)}), flush=True)
                temporary = self.status_path.with_suffix(".partial")
                temporary.write_text(json.dumps(self.status, indent=2))
                temporary.replace(self.status_path)
        finally:
            self.lock.release()


def handler(state):
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def reply(self, code, data, content_type="application/json"):
            data = data if isinstance(data, bytes) else json.dumps(data).encode()
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def authenticated(self):
            expected = "Basic " + base64.b64encode(("dr:" + os.environ["GUARD_TOKEN"]).encode()).decode()
            return hmac.compare_digest(self.headers.get("Authorization", ""), expected)

        def dispatch(self):
            parsed = urllib.parse.urlsplit(self.path)
            path = parsed.path
            sync_enabled = state.config.get("sync_enabled", True)
            if path == "/healthz" and sync_enabled:
                healthy = all(not state.status.get(r["name"], {}).get("error") and
                              time.time() - state.status.get(r["name"], {}).get("last_success", 0) < 4500
                              for r in state.config["repositories"])
                return self.reply(200 if healthy else 503, state.status)
            if path == "/backupz":
                marker = state.root / "backup-success.epoch"
                try:
                    success = int(marker.read_text().strip())
                except (OSError, ValueError):
                    success = None
                now = time.time()
                free = os.statvfs(state.root)
                available = free.f_bavail * free.f_frsize
                failed = (state.root / "backup-failure.epoch").exists()
                healthy = (not failed and success is not None and available > MIN_BACKUP_SPACE_BYTES
                           and weekly_backup_is_current(success, now))
                return self.reply(200 if healthy else 503,
                                  {"age_seconds": now - success if success is not None else None,
                                   "last_backup_failed": failed, "staging_bytes_available": available})
            if path == "/mirrorz" or path == "/healthz" and not sync_enabled:
                failures = []
                lagging = []
                marker = state.root / 'metadata-sync-success.epoch'
                if sync_enabled and ((state.root / 'metadata-sync-failed').exists() or not marker.exists() or time.time() - int(marker.read_text()) > 4500):
                    failures.append('metadata-sync')
                for repo in state.config["repositories"]:
                    try:
                        base = os.environ["GITEA_URL"] + "/api/v1/repos/" + state.config["owner"] + "/" + repo["name"]
                        headers = {"Authorization": "token " + os.environ["GITEA_TOKEN"]}
                        with urllib.request.urlopen(urllib.request.Request(base, headers=headers), timeout=10) as response:
                            target = json.load(response)
                        if target["empty"]:
                            raise RuntimeError("repository is empty")
                        if not sync_enabled:
                            if bool(target["mirror"]) == bool(repo.get("writable", False)):
                                raise RuntimeError("repository has the wrong writable/mirror role")
                        else:
                            updated = dt.datetime.fromisoformat(target["mirror_updated"].replace("Z", "+00:00"))
                        if sync_enabled and (not target["mirror"] or time.time() - updated.timestamp() > 4500):
                            raise RuntimeError("mirror refresh is stale or incomplete")
                        with urllib.request.urlopen(urllib.request.Request(base + "/branches/" + urllib.parse.quote(repo["default_branch"], safe=""), headers=headers), timeout=10) as response:
                            tip = json.load(response)["commit"]["id"]
                        if not sync_enabled:
                            if repo.get("required_commit"):
                                with urllib.request.urlopen(urllib.request.Request(base + "/git/commits/" + repo["required_commit"], headers=headers), timeout=10) as response:
                                    json.load(response)
                            continue
                        accepted = state.status[repo["name"]]["refs"]["refs/heads/" + repo["default_branch"]]
                        if tip != accepted:
                            lagging.append(repo['name'])
                            # Source checks and destination jobs are independent
                            # 30-minute schedules. Allow one interval plus 7.5
                            # minutes before treating a new accepted tip as stale.
                            if time.time() - updated.timestamp() > 2250:
                                raise RuntimeError("mirror has not reached the accepted source")
                    except Exception:
                        failures.append(repo["name"])
                return self.reply(503 if failures else 200, {"sync_enabled": sync_enabled,
                                  "unhealthy_mirrors": failures, 'lagging_mirrors': lagging})
            if path.startswith("/git/"):
                if not self.authenticated():
                    self.send_response(401)
                    self.send_header("WWW-Authenticate", 'Basic realm="protected-git"')
                    self.end_headers()
                    return
                match = re.fullmatch(r"/git/([a-zA-Z0-9_-]+)\.git(/.*)?", path)
                if not match or match[1] not in {r["name"] for r in state.config["repositories"]}:
                    return self.reply(404, {"error": "unprotected repository"})
                if "git-receive-pack" in self.path:
                    return self.reply(403, {"error": "read-only"})
                if "/info/lfs/" in path:
                    return self.lfs(match[1], path)
                length = int(self.headers.get("Content-Length", "0"))
                if length > 16 * 1024 * 1024:
                    return self.reply(413, {})
                data = self.rfile.read(length)
                env = dict(os.environ, GIT_PROJECT_ROOT=str(state.root),
                           GIT_HTTP_EXPORT_ALL="1", REQUEST_METHOD=self.command,
                           PATH_INFO=path, QUERY_STRING=parsed.query,
                           CONTENT_TYPE=self.headers.get("Content-Type", ""),
                           HTTP_CONTENT_ENCODING=self.headers.get("Content-Encoding", ""),
                           HTTP_GIT_PROTOCOL=self.headers.get("Git-Protocol", ""),
                           CONTENT_LENGTH=str(length), REMOTE_USER="dr")
                backend = subprocess.check_output(["git", "--exec-path"]).decode().strip() + "/git-http-backend"
                result = subprocess.run([backend], input=data, capture_output=True, env=env, timeout=300)
                head, sep, body = result.stdout.partition(b"\r\n\r\n")
                if not sep:
                    return self.reply(502, {"error": "Git backend failed"})
                headers = [line.decode().split(": ", 1) for line in head.split(b"\r\n") if b": " in line]
                code = next((int(v.split()[0]) for k, v in headers if k.lower() == "status"), 200)
                self.send_response(code)
                for k, v in headers:
                    if k.lower() != "status": self.send_header(k, v)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                return self.wfile.write(body)
            if path == "/sync" and self.command == "POST":
                if not self.authenticated(): return self.reply(401, {})
                if not sync_enabled:
                    return self.reply(409, {"error": "GitHub synchronization is disabled; Gitea is authoritative"})
                threading.Thread(target=state.sync, daemon=True).start()
                return self.reply(202, {"status": "requested"})
            match = re.fullmatch(r"/([^/]+)/([^/]+)\.git(/.*)?", path)
            if match:
                if match[1] != state.config["owner"] or match[2] not in {r["name"] for r in state.config["repositories"]}:
                    return self.reply(404, {})
                # The mirror app snapshots the current Gitea destination before
                # syncing. Only Git reads may reach it through this proxy.
                query = urllib.parse.parse_qs(parsed.query)
                if not ((self.command in {"GET", "HEAD"} and match[3] == "/info/refs"
                         and query == {"service": ["git-upload-pack"]})
                        or (self.command == "POST" and match[3] == "/git-upload-pack" and not parsed.query)):
                    return self.reply(403, {"error": "read-only snapshot transport"})
                return self.destination_git()
            if path.startswith("/api/v1/"):
                return self.proxy(path)
            return self.reply(404, {})

        def destination_git(self):
            length = int(self.headers.get("Content-Length", "0"))
            if length > 16 * 1024 * 1024:
                return self.reply(413, {})
            data = self.rfile.read(length)
            headers = {k: v for k, v in self.headers.items()
                       if k.lower() in {"authorization", "content-type", "accept", "git-protocol", "content-encoding"}}
            request = urllib.request.Request(os.environ["GITEA_URL"] + self.path,
                                             data=data if self.command == "POST" else None,
                                             headers=headers, method=self.command)
            try:
                with urllib.request.urlopen(request, timeout=300) as result:
                    return self.reply(result.status, result.read(), result.headers.get("Content-Type", "application/octet-stream"))
            except urllib.error.HTTPError as error:
                with error:
                    if error.code == 401:
                        self.send_response(401)
                        self.send_header("WWW-Authenticate", error.headers.get("WWW-Authenticate", 'Basic realm="gitea-snapshot"'))
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    return self.reply(error.code, error.read())
            except (urllib.error.URLError, TimeoutError, ConnectionError):
                return self.reply(503, {"error": "Gitea snapshot unavailable; existing data preserved"})

        def lfs(self, name, path):
            base = state.root / "git" / (name + ".git") / "lfs" / "objects"
            if path.endswith("/objects/batch") and self.command == "POST":
                data = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))))
                if data.get("operation") != "download": return self.reply(403, {})
                objects = []
                for item in data.get("objects", []):
                    oid = item["oid"]
                    if not re.fullmatch("[0-9a-f]{64}", oid): return self.reply(400, {})
                    file = base / oid[:2] / oid[2:4] / oid
                    if not file.exists(): return self.reply(503, {"error": "missing LFS object"})
                    objects.append({"oid": oid, "size": file.stat().st_size,
                                    "actions": {"download": {
                                        "href": os.environ["GUARD_URL"] + "/git/" + name + ".git/info/lfs/objects/" + oid,
                                        "header": {"Authorization": self.headers["Authorization"]}}}})
                return self.reply(200, {"transfer": "basic", "objects": objects}, "application/vnd.git-lfs+json")
            oid = path.rsplit("/", 1)[-1]
            if self.command == "GET" and re.fullmatch("[0-9a-f]{64}", oid):
                file = base / oid[:2] / oid[2:4] / oid
                if file.exists(): return self.reply(200, file.read_bytes(), "application/octet-stream")
            return self.reply(404, {})

        def proxy(self, path):
            allowed = {r["name"]: r for r in state.config["repositories"]}
            if not state.config.get("sync_enabled", True) and self.command not in {"GET", "HEAD"}:
                return self.reply(403, {"error": "GitHub metadata writes are disabled"})
            if self.command == "DELETE":
                return self.reply(403, {"error": "Disaster recovery deletion is disabled"})
            data = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            if path == "/api/v1/repos/migrate" and self.command == "POST":
                payload = json.loads(data)
                repo = allowed.get(payload.get("repo_name"))
                if not repo or payload.get("repo_owner") != state.config["owner"]:
                    return self.reply(403, {"error": "Repository is outside the explicit allowlist"})
                if repo["name"] not in state.status or state.status[repo["name"]].get("error"):
                    return self.reply(503, {"error": "A verified source snapshot is required"})
                payload.update(clone_addr=os.environ["GUARD_URL"] + "/git/" + repo["name"] + ".git",
                               auth_username="dr", auth_password=os.environ["GUARD_TOKEN"],
                               mirror=True, mirror_interval="0h", private=True,
                               wiki=False, releases=False, issues=False, pull_requests=False)
                # Metadata is synchronized separately by gitea-mirror's GitHub API path.
                payload.pop("auth_token", None)
                data = json.dumps(payload).encode()
            elif self.command not in {"GET", "HEAD"}:
                match = re.match(r"/api/v1/repos/([^/]+)/([^/]+)(/.*)?$", path)
                if not match or match[1] != state.config["owner"] or match[2] not in allowed:
                    return self.reply(403, {"error": "Write outside protected repositories"})
                if self.command == "PATCH" and not match[3]:
                    payload = json.loads(data)
                    if any(k in payload for k in ["name", "mirror", "original_url", "website"]):
                        return self.reply(403, {"error": "Source identity changes need operator review"})
                    payload["mirror_interval"] = "0h"
                    data = json.dumps(payload).encode()
            headers = {k: v for k, v in self.headers.items()
                       if k.lower() in {"authorization", "content-type", "accept"}}
            request = urllib.request.Request(os.environ["GITEA_URL"] + self.path,
                                             data=data if self.command not in {"GET", "HEAD"} else None,
                                             headers=headers, method=self.command)
            try:
                with urllib.request.urlopen(request, timeout=1800) as result:
                    response = result.read()
                    # Gitea 28 returns an empty HTTP 200 for mirror-sync. The
                    # metadata client's JSON helper requires a JSON document.
                    if self.command == 'POST' and path.endswith('/mirror-sync') and result.status == 200 and not response:
                        response = b'{}'
                    # The metadata application's collision check expects the
                    # original GitHub identity. Only its API view is rewritten;
                    # the actual Gitea pull URL remains the protected service.
                    match = re.fullmatch(r"/api/v1/repos/([^/]+)/([^/]+)", path)
                    if self.command == "GET" and match and match[1] == state.config["owner"] and match[2] in allowed and result.status == 200:
                        record = json.loads(response)
                        record["original_url"] = "https://github.com/" + allowed[match[2]]["source"] + ".git"
                        response = json.dumps(record).encode()
                    return self.reply(result.status, response, result.headers.get("Content-Type", "application/json"))
            except urllib.error.HTTPError as error:
                return self.reply(error.code, error.read())
            except (urllib.error.URLError, TimeoutError, ConnectionError):
                return self.reply(503, {"error": "Gitea unavailable; existing data preserved"})

        def do_GET(self): self.dispatch()
        def do_HEAD(self): self.dispatch()
        def do_POST(self): self.dispatch()
        def do_PUT(self): self.dispatch()
        def do_PATCH(self): self.dispatch()
        def do_DELETE(self): self.dispatch()

    return Handler


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=pathlib.Path, default=pathlib.Path("/data"))
    parser.add_argument("--config", type=pathlib.Path, default=pathlib.Path("/scripts/protected-repositories.json"))
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    args.root.mkdir(parents=True, exist_ok=True)
    state = Protection(args.root, json.loads(args.config.read_text()))
    if args.once:
        state.sync()
        raise SystemExit(1 if any(x.get("error") for x in state.status.values()) else 0)
    def scheduled():
        while True:
            state.sync()
            time.sleep(state.config["interval_seconds"])
    threading.Thread(target=scheduled, daemon=True).start()
    http.server.ThreadingHTTPServer(("0.0.0.0", 8080), handler(state)).serve_forever()


if __name__ == "__main__": main()
