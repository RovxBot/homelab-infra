#!/usr/bin/env python3
"""Restore the VLAN60 freeze inventory through reviewed Flux owner stages."""
import argparse
from datetime import datetime, timedelta, timezone
import fcntl
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts/ci"))
from kustomize_inputs import production_entries  # noqa: E402

GROUP = "kustomize.toolkit.fluxcd.io"
RECONCILE = GROUP + "/reconcile"
SSA = GROUP + "/ssa"
ROOT_KS = "Kustomization/flux-system/flux-system"
SOURCE = "GitRepository/flux-system/flux-system"
TUPPR_KS = "Kustomization/flux-system/tuppr"
TUPPR_HR = "HelmRelease/system-upgrade/tuppr"
TUPPR = {TUPPR_KS, TUPPR_HR}
CONTROL = {"Kustomization", "HelmRelease", "CronJob"}
SCALED = {"Deployment", "StatefulSet"}
WORKLOAD = SCALED | {"DaemonSet"}
DEADLINE = 15

RESOURCES = {
    "Kustomization": "kustomizations.kustomize.toolkit.fluxcd.io",
    "HelmRelease": "helmreleases.helm.toolkit.fluxcd.io",
    "GitRepository": "gitrepositories.source.toolkit.fluxcd.io",
    "CronJob": "cronjobs.batch",
    "Deployment": "deployments.apps",
    "StatefulSet": "statefulsets.apps",
    "DaemonSet": "daemonsets.apps",
}


class Stop(Exception):
    pass


def require(condition, message):
    if not condition:
        raise Stop(message)


def run(*args):
    return subprocess.run(args, cwd=ROOT, check=True, stdout=subprocess.PIPE, text=True).stdout


def kube(*args):
    return run("kubectl", "--context", "entra@homelab", "--request-timeout=30s", *args)


def ident(obj, namespace="default"):
    meta = obj["metadata"]
    return "/".join((obj["kind"], meta.get("namespace", namespace), meta["name"]))


def uid(obj):
    return obj["metadata"]["uid"]


def spec(obj):
    return obj.get("spec", {})


def suspended(obj):
    return spec(obj).get("suspend", False)


def annotations(obj):
    return obj["metadata"].get("annotations", {})


def owner(obj):
    labels = obj["metadata"].get("labels", {})
    name = labels.get(GROUP + "/name")
    return f"Kustomization/{labels[GROUP + '/namespace']}/{name}" if name else None


def dependencies(obj):
    ns = obj["metadata"]["namespace"]
    kind = obj["kind"]
    refs = spec(obj).get("dependsOn", [])
    require(not any(ref.get("readyExpr") for ref in refs), f"Unqualified readyExpr on {ident(obj)}")
    return {f"{kind}/{ref.get('namespace', ns)}/{ref['name']}" for ref in refs}


def indexed(items):
    result = {ident(obj): obj for obj in items}
    require(len(result) == len(items), "Duplicate identities in inventory")
    return result


def render():
    desired, owners = {}, {}
    for ks, docs in production_entries(ROOT):
        parent = ident(ks)
        ns = spec(ks).get("targetNamespace", "default")
        for obj in docs:
            kind = obj["kind"]
            require(kind not in {"KubernetesUpgrade", "TalosUpgrade"}, "Upgrade plan in Flux render")
            if kind not in CONTROL | WORKLOAD:
                continue
            key = ident(obj, ns)
            require(key not in desired, f"Multiple Git owners for {key}")
            desired[key], owners[key] = obj, parent
    return desired, owners


def get(key):
    kind, ns, name = key.split("/")
    return json.loads(kube("-n", ns, "get", RESOURCES[kind], name, "-o", "json"))


def list_live():
    return indexed(json.loads(kube("get", ",".join(RESOURCES[k] for k in sorted(CONTROL | WORKLOAD)),
                                  "-A", "-o", "json"))["items"])


def patch(obj, fields=None, annotation=None):
    """Use a resourceVersion precondition for every write, including hold cleanup."""
    meta = obj["metadata"]
    operations = [{"op": "test", "path": "/metadata/resourceVersion", "value": meta["resourceVersion"]}]
    for key, value in (fields or {}).items():
        if value is None:
            if key in spec(obj):
                operations.append({"op": "remove", "path": f"/spec/{key}"})
        elif spec(obj).get(key) != value:
            operations.append({"op": "add", "path": f"/spec/{key}", "value": value})
    if annotation:
        key, value = annotation
        path = "/metadata/annotations/" + key.replace("/", "~1")
        if value is None:
            operations.append({"op": "remove", "path": path})
        elif "annotations" not in meta:
            operations.append({"op": "add", "path": "/metadata/annotations", "value": {key: value}})
        else:
            operations.append({"op": "add", "path": path, "value": value})
    if len(operations) > 1:
        kind, ns, name = ident(obj).split("/")
        kube("-n", ns, "patch", RESOURCES[kind], name, "--type=json",
             "--field-manager=vlan60-handback", "-p", json.dumps(operations))


def ready(obj, revision=None):
    status = obj.get("status", {})
    return (
        not suspended(obj)
        and status.get("observedGeneration") == obj["metadata"]["generation"]
        and (revision is None or status.get("lastAppliedRevision") == revision)
        and any(c["type"] == "Ready" and c["status"] == "True" for c in status.get("conditions", []))
    )


def applied(obj, revision):
    # v1.9.1 publishes this exact stage after applying the inventory and pruning.
    return ready(obj, revision) or (
        not suspended(obj)
        and obj.get("status", {}).get("lastAttemptedRevision") == revision
        and any(c["type"] == "Healthy" and c["status"] == "Unknown"
                and c.get("observedGeneration") == obj["metadata"]["generation"]
                and c.get("message", "").startswith(f"Running health checks for revision {revision} ")
                for c in obj.get("status", {}).get("conditions", []))
    )


def hold_for(obj):
    current = annotations(obj)
    for key, value in [(RECONCILE, "disabled"), (SSA, "Ignore")]:
        if current.get(key) == value:
            return [key, value, False]
    for key, value in [(RECONCILE, "disabled"), (SSA, "Ignore")]:
        if key not in current and key not in obj["metadata"].get("labels", {}):
            return [key, value, True]
    raise Stop(f"Cannot place a hold without replacing existing metadata on {ident(obj)}")


def stage_order(saved, desired, owners):
    for key, obj in desired.items():
        if obj["kind"] not in CONTROL:
            continue
        require(key in saved or key in TUPPR, f"Unexpected approved Git control object: {key}")
        require(key in TUPPR or not suspended(obj) or suspended(saved[key]),
                f"New Git suspension requires review: {key}")
        if obj["kind"] in {"Kustomization", "HelmRelease"} and key not in TUPPR:
            require(dependencies(obj) == dependencies(saved[key]), f"Changed Git dependencies: {key}")
    stages = {key for key, obj in saved.items()
              if obj["kind"] == "Kustomization" and not suspended(obj) and key not in TUPPR}
    require(ROOT_KS in stages, "Saved root must be active before maintenance")
    edges = {}
    for key in stages:
        require(key in desired, f"Active Kustomization missing from Git: {key}")
        edges[key] = dependencies(desired[key])
        if key != ROOT_KS:
            edges[key].add(owners[key])
    ordered = []
    while edges:
        candidates = sorted(key for key, deps in edges.items() if deps <= set(ordered))
        require(candidates, f"Cyclic, missing or suspended prerequisites: {sorted(edges)}")
        for key in candidates:
            del edges[key]
        ordered.extend(candidates)
    require(ordered[0] == ROOT_KS, "Root must be the first stage")
    positions = {key: i for i, key in enumerate(ordered)}
    releases = {key: [] for key in ordered}
    for key, obj in saved.items():
        if obj["kind"] != "HelmRelease" or suspended(obj) or key in TUPPR:
            continue
        parent = owners.get(key)
        require(parent in stages, f"Active HelmRelease has no active Git owner: {key}")
        releases[parent].append(key)
        for dep in dependencies(obj):
            require(owners.get(dep) in stages and dep in saved and not suspended(saved[dep])
                    and dep not in TUPPR and positions[owners[dep]] <= positions[parent],
                    f"Unresolved HelmRelease dependency: {key} requires {dep}")
    return ordered, releases


class Handback:
    def __init__(self, revision, saved, desired, owners, state_path):
        self.revision = "main@sha1:" + revision
        self.saved, self.desired, self.owners = saved, desired, owners
        self.order, self.releases = stage_order(saved, desired, owners)
        self.path = state_path
        self.state = json.loads(state_path.read_text()) if state_path.exists() else None
        self.inventory = {key: uid(obj) for key, obj in saved.items()}
        if self.state is not None:
            require(self.state["revision"] == self.revision and self.state["inventory"] == self.inventory,
                    "State belongs to a different revision or recovery inventory")

    def store(self):
        tmp = self.path.with_suffix(".tmp")
        with tmp.open("w") as handle:
            json.dump(self.state, handle, indent=2, sort_keys=True)
            handle.flush()
            os.fsync(handle.fileno())
        tmp.replace(self.path)
        directory = os.open(self.path.parent, os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)

    def source(self):
        obj = get(SOURCE)
        require(obj.get("status", {}).get("artifact", {}).get("revision") == self.revision,
                f"Flux source must serve {self.revision}. Keep unrelated merges frozen.")

    def platform(self):
        require(kube("--server=https://10.70.60.5:6443", "get", "--raw=/readyz").strip() == "ok",
                "API VIP readiness failed")
        nodes = json.loads(kube("get", "nodes", "-o", "json"))["items"]
        require(len(nodes) == 8 and all(
            n["status"]["nodeInfo"]["kubeletVersion"] == "v1.35.12"
            and n["status"]["nodeInfo"]["osImage"] == "Talos (v1.13.14)"
            and any(c["type"] == "Ready" and c["status"] == "True" for c in n["status"]["conditions"])
            for n in nodes), "Unexpected node readiness or versions")
        plans = indexed(json.loads(kube("get", "talosupgrades,kubernetesupgrades", "-o", "json"))["items"])
        expected = {"KubernetesUpgrade/default/stage3-kubernetes-135": "Failed",
                    "TalosUpgrade/default/stage2-canary": "Completed",
                    "TalosUpgrade/default/stage2-remaining": "Completed"}
        require(plans.keys() == expected.keys(), "Unexpected or missing upgrade records")
        for key, phase in expected.items():
            obj = plans[key]
            status = obj["status"]
            valid = status["phase"] == phase
            if phase == "Failed":
                # Tuppr may publish Pending after the failed upgrade is parked.
                # Qualify only the observed, explicitly suspended historical failure.
                generation = obj["metadata"]["generation"]
                conditions = status.get("conditions", [])
                history = status.get("history", [])
                suspended_pending = (
                    status["phase"] == "Pending"
                    and status.get("observedGeneration") == generation
                    and spec(obj).get("kubernetes", {}).get("version") == "v1.35.12"
                    and status.get("targetVersion") == "v1.35.12"
                    and bool(history)
                    and history[-1].get("phase") == "Failed"
                    and history[-1].get("fromVersion") == "v1.34.1"
                    and history[-1].get("toVersion") == "v1.35.12"
                    and bool(history[-1].get("completedAt"))
                    and all(
                        len(matches := [c for c in conditions if c.get("type") == kind]) == 1
                        and matches[0].get("status") == value
                        and matches[0].get("reason") == "Suspended"
                        and matches[0].get("observedGeneration") == generation
                        for kind, value in (("Ready", "True"), ("Progressing", "False"))
                    )
                )
                valid = (valid or suspended_pending) and (
                    annotations(obj).get("tuppr.home-operations.com/suspend") == "true"
                )
            require(valid, f"Unexpected upgrade state: {key}")
        jobs = json.loads(kube("-n", "system-upgrade", "get", "jobs", "-o", "json"))["items"]
        require(all(not job.get("status", {}).get("active") and any(
            c["status"] == "True" and c["type"] in {"Complete", "Failed"}
            for c in job.get("status", {}).get("conditions", [])) for job in jobs), "Nonterminal upgrade Job")
        plan_uids = {key: uid(obj) for key, obj in plans.items()}
        if self.state is not None:
            require(plan_uids == self.state["upgrades"], "An upgrade record was replaced")
        return plan_uids

    def live_inventory(self):
        live = list_live()
        for key, current in live.items():
            if current["kind"] not in CONTROL:
                continue
            require(key in self.saved or key in TUPPR, f"Unexpected live control object: {key}")
            if key in self.saved:
                require(uid(current) == uid(self.saved[key]), f"Replaced {key}")
            if key not in TUPPR:
                require(key in self.desired, f"Control object absent from approved Git: {key}")
                require(owner(current) == self.owners[key], f"Changed owner: {key}")
                require(dependencies(current) == dependencies(self.desired[key]), f"Changed dependencies: {key}")
                if current["kind"] == "Kustomization":
                    original = {field: value for field, value in spec(self.saved[key]).items() if field != "suspend"}
                    approved = {field: value for field, value in spec(self.desired[key]).items() if field != "suspend"}
                    actual = {field: value for field, value in spec(current).items() if field != "suspend"}
                    require(actual == original and all(actual.get(f) == v for f, v in approved.items()),
                            f"Kustomization spec differs from the saved and approved inputs: {key}")
            require(not current["metadata"].get("deletionTimestamp"), f"Deletion in progress: {key}")
        for key, saved in self.saved.items():
            if saved["kind"] in CONTROL:
                require(key in live, f"Missing saved control object: {key}")
            if saved["kind"] in WORKLOAD and key in live:
                require(uid(live[key]) == uid(saved), f"Replaced saved workload: {key}")
            if saved["kind"] in SCALED and spec(saved).get("replicas", 1) == 0:
                require(key in live and spec(live[key]).get("replicas") == 0,
                        f"Originally zero-scale workload drift: {key}")
                desired_owner = self.owners.get(key)
                require(owner(live[key]) == desired_owner, f"Changed zero-scale ownership: {key}")
                if desired_owner is None:
                    meta = live[key]["metadata"]
                    require(not meta.get("ownerReferences") and
                            meta.get("labels", {}).get("app.kubernetes.io/managed-by") != "Helm"
                            and "meta.helm.sh/release-name" not in annotations(live[key]),
                            f"Unqualified controller for zero-scale workload: {key}")
        require(TUPPR_HR in live, "The existing Tuppr HelmRelease must be present")
        if self.state:
            for key, record in self.state["holds"].items():
                require(key in live and uid(live[key]) == record["uid"], f"Missing or replaced held object: {key}")
        return live

    def initialize(self, live, upgrades):
        require(all(suspended(obj) for key, obj in live.items()
                    if obj["kind"] in CONTROL and key not in TUPPR),
                "First run requires all inventoried Flux controllers and CronJobs frozen")
        holds = {}
        for key, obj in live.items():
            if (obj["kind"] not in CONTROL and
                (key not in self.saved or obj["kind"] not in SCALED or
                 spec(self.saved[key]).get("replicas", 1) != 0 or key not in self.owners)):
                continue
            if key == ROOT_KS:
                continue
            if obj["kind"] == "CronJob":
                desired = spec(self.desired[key])
                require(all(spec(obj).get(field) == desired.get(field)
                            for field in ("schedule", "timeZone", "startingDeadlineSeconds")),
                        f"Live and approved Git schedule differ: {key}")
            hold = hold_for(obj)
            require(not (obj["kind"] == "HelmRelease" and key not in TUPPR
                         and not suspended(self.saved[key]) and not hold[2]),
                    f"Pre-existing apply hold on active HelmRelease requires review: {key}")
            holds[key] = {"uid": uid(obj), "hold": hold, "released": False}
        self.state = {"revision": self.revision, "inventory": self.inventory, "upgrades": upgrades,
                      "holds": holds, "prepared": False, "started": None, "done": [], "cron": {}}
        self.store()

    def current(self, key):
        obj = get(key)
        record = self.state["holds"].get(key)
        original = self.inventory.get(key) if record is None else record["uid"]
        require(original == uid(obj) and not obj["metadata"].get("deletionTimestamp"), f"Identity drift: {key}")
        return obj

    def prepare(self):
        for key, record in self.state["holds"].items():
            obj = self.current(key)
            kind = obj["kind"]
            label, value, added = record["hold"]
            existing = annotations(obj).get(label)
            require(existing == value or (added and existing is None), f"Hold metadata drift: {key}")
            fields = {"suspend": True} if key in TUPPR else None
            if kind in CONTROL and key not in TUPPR:
                require(suspended(obj), f"Object left the freeze during preparation: {key}")
            patch(obj, fields, (label, value) if existing is None else None)
        for key in TUPPR & self.state["holds"].keys():
            require(suspended(self.current(key)), f"Tuppr suspension not established: {key}")
        self.state["prepared"] = True
        self.store()

    def release(self, key, fields=None):
        record = self.state["holds"][key]
        obj = self.current(key)
        label, value, added = record["hold"]
        existing = annotations(obj).get(label)
        if record["released"]:
            require(not added or existing is None, f"Released hold reappeared: {key}")
            return
        require(existing == value or (added and existing is None), f"Hold metadata drift: {key}")
        # A previous process may have committed the API write before storing its checkpoint.
        patch(obj, fields, (label, None) if added and existing == value else None)
        record["released"] = True
        self.store()

    def assert_protected(self, live):
        for key in TUPPR & live.keys():
            require(suspended(live[key]), f"Tuppr must remain suspended: {key}")
        done, started = set(self.state["done"]), self.state["started"]
        for key, record in self.state["holds"].items():
            kind = live[key]["kind"]
            label, value, added = record["hold"]
            has_hold = annotations(live[key]).get(label) == value
            staged = key == started or key in self.releases.get(started, [])
            cron = self.state["cron"].get(key, {})
            static_cleanup = (kind not in CONTROL or self.expected_suspension(key)) and (
                self.owners.get(key) in done and self.safe_retirement(key))
            releasing = staged or cron.get("phase") == "finishing" or static_cleanup
            expected_absent = added and record["released"]
            require((not has_hold if expected_absent else has_hold or (added and releasing)), f"Hold drift: {key}")
            if kind in CONTROL:
                complete = key in done or (kind == "HelmRelease" and not self.expected_suspension(key)
                                           and self.owners.get(key) in done)
                if complete:
                    require(not suspended(live[key]), f"Completed stage was suspended: {key}")
                require(complete or cron or staged or suspended(live[key]), f"Premature activation: {key}")
        if ROOT_KS in done:
            require(not suspended(live[ROOT_KS]), "Root was suspended after restoration")
        else:
            require(started == ROOT_KS or suspended(live[ROOT_KS]), "Root resumed early")

    def expected_suspension(self, key):
        return key in TUPPR or suspended(self.saved[key])

    def safe_retirement(self, key):
        obj = self.desired.get(key)
        if not obj:
            return False
        if obj["kind"] in CONTROL:
            return key not in TUPPR and self.expected_suspension(key) and suspended(obj)
        return spec(obj).get("replicas") == 0

    def wait(self, description, condition, seconds=900, check_source=True):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if check_source:
                self.source()
            if condition():
                return
            time.sleep(4)
        raise Stop(f"Timed out waiting for {description}")

    def stage(self, key):
        self.source()
        live = self.live_inventory()
        self.assert_protected(live)
        for dep in dependencies(self.desired[key]) | ({self.owners[key]} - {key}):
            require(dep in self.state["done"] and ready(live[dep], self.revision), f"Prerequisite drift: {dep}")
        require(self.state["started"] in (None, key), "Unexpected incomplete stage")
        self.state["started"] = key
        self.store()
        # A released HelmRelease remains spec.suspend=true until its owning
        # Kustomization applies Git. Parents can only reassert this stage's objects.
        for release in self.releases[key]:
            self.release(release)
        patch(self.current(key), {"suspend": False})
        if self.releases[key]:
            self.wait(f"{key} to apply approved Git before Helm activation",
                      lambda: applied(self.current(key), self.revision))
        for release in self.releases[key]:
            self.source()
            patch(self.current(release), {"suspend": False})
        for release in self.releases[key]:
            self.wait(f"{release} to become Ready", lambda: ready(self.current(release)))
        self.wait(f"{key} to apply and become Ready", lambda: ready(self.current(key), self.revision))
        if key != ROOT_KS:
            self.release(key)
        self.state["done"].append(key)
        self.state["started"] = None
        self.store()
        print(f"Ready: {key}", flush=True)

    def restore(self):
        upgrades = self.platform()
        self.wait("approved Git source", self.source_ready, seconds=300, check_source=False)
        live = self.live_inventory()
        if self.state is None:
            self.initialize(live, upgrades)
        if not self.state["prepared"]:
            require(suspended(live[ROOT_KS]), "Root moved before the holds were established")
            self.prepare()
        for key in self.order:
            if key not in self.state["done"]:
                self.stage(key)
        self.verify(cleanup=True, rollouts=True)

    def source_ready(self):
        return get(SOURCE).get("status", {}).get("artifact", {}).get("revision") == self.revision

    def verify(self, cleanup=False, rollouts=False):
        require(self.state and self.state["done"] == self.order and self.state["started"] is None,
                "Flux stage sequence is incomplete")
        self.platform()
        self.source()
        live = self.live_inventory()
        require(TUPPR_KS in live, "Missing Tuppr Kustomization after root reconciliation")
        self.assert_protected(live)
        for key, obj in live.items():
            kind = obj["kind"]
            if kind in {"Kustomization", "HelmRelease"}:
                expected = self.expected_suspension(key)
                require(suspended(obj) == expected, f"Unexpected suspension difference: {key}")
                if not expected:
                    require(ready(obj, self.revision if kind == "Kustomization" else None),
                            f"Not Ready at current generation/revision: {key}")
                if key in TUPPR:
                    original = suspended(self.saved[key]) if key in self.saved else "absent"
                    print(f"Intentional Tuppr suspension: {key}, saved={original}")
            elif kind == "CronJob":
                self.verify_cron(key, obj)
            elif rollouts and key in self.saved and spec(self.saved[key]).get("replicas", 1) != 0:
                kind, ns, name = key.split("/")
                print(kube("-n", ns, "rollout", "status", f"{RESOURCES[kind]}/{name}", "--timeout=5m").strip())
        if rollouts:
            for key, obj in self.saved.items():
                if obj["kind"] in WORKLOAD:
                    if key not in live:
                        require(key not in self.desired, f"Approved workload is missing: {key}")
                        print(f"Saved workload absent from live and approved Git: {key}")
                    elif obj["kind"] in SCALED and spec(obj).get("replicas", 1) != 0:
                        require(spec(live[key]).get("replicas", 1) > 0, f"Unexpected zero scale: {key}")
        for key, record in self.state["holds"].items():
            if cleanup and self.safe_retirement(key):
                self.source()
                self.release(key)
            if not record["released"] or not record["hold"][2]:
                print(f"Retained hold: {key} {record['hold'][0]}={record['hold'][1]}")
        self.source()

    def verify_cron(self, key, obj):
        approved = spec(self.desired[key])
        current = spec(obj)
        entry = self.state["cron"].get(key, {})
        phase = entry.get("phase")
        require(all(current.get(f) == approved.get(f) for f in ("schedule", "timeZone")),
                f"CronJob schedule drift: {key}")
        if phase == "finishing":
            require(not suspended(obj) and current.get("startingDeadlineSeconds") in
                    (entry["deadline"], approved.get("startingDeadlineSeconds")), f"CronJob finish drift: {key}")
        elif phase == "starting":
            require((suspended(obj), current.get("startingDeadlineSeconds")) in
                    {(True, approved.get("startingDeadlineSeconds")), (False, entry["deadline"])},
                    f"CronJob start drift: {key}")
        else:
            require(suspended(obj) == (phase is None) and current.get("startingDeadlineSeconds") ==
                    (entry["deadline"] if phase == "running" else approved.get("startingDeadlineSeconds")),
                    f"CronJob suspension/deadline drift: {key}")
        if phase is None and not self.expected_suspension(key):
            print(f"Deferred schedule: {key}")
        elif phase not in (None, "finished"):
            print(f"Scheduled handback in progress: {key}, phase={phase}, first slot={entry['next']}")

    def cron_start(self, key, previous, following):
        self.verify()
        self.source()
        require(key in self.saved and not self.expected_suspension(key), f"Schedule was not originally active: {key}")
        obj = self.current(key)
        require(not obj.get("status", {}).get("active"), f"An existing Job is active: {key}")
        require(len(spec(obj)["schedule"].split()) == 5,
                f"Only standard five-field CronJob schedules are qualified: {key}")
        old = spec(obj).get("startingDeadlineSeconds")
        require(old is None or old >= 10, f"CronJob deadline below 10 seconds requires separate review: {key}")
        entry = self.state["cron"].get(key)
        if entry is None:
            entry = {"phase": "starting", "next": following, "previous": previous,
                     "deadline": min(DEADLINE, old) if old is not None else DEADLINE}
        require(entry["phase"] == "starting" and entry["previous"] == previous and entry["next"] == following,
                f"Prior approval exists for {key}. Use its recorded slots or finish it.")
        if suspended(obj):
            now = datetime.now(timezone.utc)
            margin = timedelta(seconds=entry["deadline"] + 5)
            require(timestamp(previous) + margin < now < timestamp(following) - timedelta(seconds=25),
                    "Outside the approved between-schedules window")
            # The current inventory uses minute-based cron. Even an incorrectly
            # entered previous slot cannot make a missed minute eligible here.
            require(20 <= now.second <= 34, "Arm between seconds 20 and 34 of a UTC minute")
            last = obj.get("status", {}).get("lastScheduleTime")
            require(not last or timestamp(last) <= timestamp(previous), f"Schedule advanced: {key}")
            self.state["cron"][key] = entry
            self.store()
            patch(obj, {"startingDeadlineSeconds": entry["deadline"], "suspend": False})
        entry["phase"] = "running"
        self.store()
        print(f"Armed {key} for its normal schedule with a {entry['deadline']}-second deadline.")

    def cron_finish(self, key, latest):
        self.verify()
        self.source()
        entry = self.state["cron"].get(key)
        require(entry and entry["phase"] in {"running", "finishing", "finished"}, f"Schedule is not armed: {key}")
        if entry["phase"] == "finished":
            return
        obj = self.current(key)
        if self.state["holds"][key]["released"]:
            require(spec(obj).get("startingDeadlineSeconds") ==
                    spec(self.desired[key]).get("startingDeadlineSeconds"), f"Released schedule drift: {key}")
            entry["phase"] = "finished"
            self.store()
            return
        require(obj.get("status", {}).get("lastScheduleTime") == latest
                and timestamp(latest) >= timestamp(entry["next"]), "No recorded execution at the reviewed latest slot")
        now = datetime.now(timezone.utc)
        require(timestamp(latest) <= now < timestamp(latest) + timedelta(seconds=50),
                "Finish within 50 seconds after the latest regular scheduled run")
        entry["phase"] = "finishing"
        self.store()
        self.release(key, {"startingDeadlineSeconds": spec(self.desired[key]).get("startingDeadlineSeconds")})
        entry["phase"] = "finished"
        self.store()
        self.verify()


def timestamp(value):
    require(re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", value), "Use UTC timestamps ending in Z")
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def inventory(path):
    items = []
    for name in ("flux-kustomizations", "flux-helmreleases", "workloads"):
        group = json.loads((path / f"{name}.json").read_text())["items"]
        require(isinstance(group, list) and group, f"Empty inventory file: {name}")
        items += [obj for obj in group if obj["kind"] in CONTROL | WORKLOAD]
    return indexed(items)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("revision", help="Approved main merge SHA")
    parser.add_argument("mode", choices=["plan", "flux", "verify", "cron-start", "cron-finish"])
    parser.add_argument("args", nargs="*", help="cron-start NAMESPACE/NAME PREVIOUS_UTC NEXT_UTC | "
                        "cron-finish NAMESPACE/NAME LATEST_UTC")
    args = parser.parse_args()
    require(re.fullmatch("[0-9a-f]{40}", args.revision), "Supply a full Git SHA")
    require(run("git", "rev-parse", "HEAD").strip() == args.revision
            and not run("git", "status", "--porcelain").strip(), "Use a clean checkout at the approved revision")
    count = {"cron-start": 3, "cron-finish": 2}.get(args.mode, 0)
    require(len(args.args) == count, "Unexpected arguments for " + args.mode)
    home = Path.home()
    source = os.environ.get("VLAN60_INVENTORY") or (home / ".talos-upgrade-path").read_text().strip()
    saved = inventory(Path(source))
    desired, owners = render()
    if args.mode == "plan":
        stages, releases = stage_order(saved, desired, owners)
        for key in stages:
            print(f"{key} owner={owners[key]} dependsOn={','.join(sorted(dependencies(desired[key])))}"
                  f" HelmReleases={','.join(releases[key])}")
            for release in releases[key]:
                print(f"  {release} dependsOn={','.join(sorted(dependencies(desired[release])))}")
        for key in sorted(TUPPR):
            print(f"Intentional suspension: {key}, saved={suspended(saved[key]) if key in saved else 'absent'}")
        for key, obj in sorted(saved.items()):
            if obj["kind"] == "CronJob":
                state = "originally suspended" if suspended(obj) else "deferred until reviewed"
                print(f"CronJob: {key}, {state}")
        return
    restore_dir = os.environ.get("VLAN60_RESTORATION") or (home / ".homelab-restoration-path").read_text().strip()
    path = Path(restore_dir).resolve()
    require(path != Path(source).resolve() and path.is_dir(), "Use the existing separate restoration directory")
    with (path / "vlan60-flux-handback.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        handback = Handback(args.revision, saved, desired, owners, path / "vlan60-flux-handback.json")
        if args.mode in {"cron-start", "cron-finish"}:
            target, *slots = args.args
            require(re.fullmatch(r"[a-z0-9-]+/[a-z0-9.-]+", target), "Use namespace/cronjob")
            action = handback.cron_start if args.mode == "cron-start" else handback.cron_finish
            action("CronJob/" + target, *slots)
        elif args.mode == "flux":
            handback.restore()
        else:
            handback.verify()


if __name__ == "__main__":
    try:
        main()
    except (Stop, OSError, ValueError, subprocess.CalledProcessError) as error:
        sys.exit(f"Handback stopped: {error}")
