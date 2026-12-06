#!/usr/bin/env python3
"""Check the live policy inventory before the first Talos enforcement phase.

Accept only the existing policy-check namespace boundary. A separate phase can
promote qualified application bundles after effective default enforcement is proven.
"""
import json
import sys

BOOTSTRAP = ("NetworkPolicy", "policy-check", "default-deny")
BOOTSTRAP_SPEC = {"podSelector": {}, "policyTypes": ["Ingress", "Egress"]}
KINDS = {
    "NetworkPolicy": "networking.k8s.io/v1",
    "CiliumNetworkPolicy": "cilium.io/v2",
    "CiliumClusterwideNetworkPolicy": "cilium.io/v2",
    "CiliumNodeConfig": "cilium.io/v2",
}


def inventory(items):
    seen = set()
    errors = []
    for policy in items:
        kind = policy["kind"]
        if KINDS.get(kind) != policy["apiVersion"] or kind not in KINDS:
            raise ValueError("unsupported inventory kind or API version")
        meta = policy["metadata"]
        namespace = meta.get("namespace", "")
        name = meta["name"]
        identity = (kind, namespace, name)
        if identity in seen:
            raise ValueError("duplicate inventory identity")
        seen.add(identity)
        if identity != BOOTSTRAP:
            errors.append(f"Unexpected {kind} {namespace + '/' if namespace else ''}{name}")
        elif policy["spec"] != BOOTSTRAP_SPEC:
            errors.append("Unexpected spec on policy-check/default-deny")
    if BOOTSTRAP not in seen:
        errors.append("Missing policy-check/default-deny")
    return sorted(errors)


def main():
    try:
        document = json.load(sys.stdin)
        if document["apiVersion"] != "v1" or document["kind"] != "List":
            raise ValueError("expected a kubectl v1 List")
        if not isinstance(document["items"], list):
            raise ValueError("expected an items list")
        errors = inventory(document["items"])
    except (KeyError, TypeError, ValueError):
        print("Invalid policy inventory. Supply a complete kubectl v1 List.", file=sys.stderr)
        return 2
    if errors:
        print(*errors, sep="\n", file=sys.stderr)
        return 1
    print("First enforcement policy inventory verified (policy-check/default-deny only).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
