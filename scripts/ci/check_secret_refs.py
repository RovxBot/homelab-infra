#!/usr/bin/env python3
import sys
from typing import Dict, Generator, Iterable, Optional, Set, Tuple

import yaml

# Manually provisioned or bootstrap secrets that are expected to be missing from render output.
ALLOWLIST_NAMES = {
    "flux-system",
    "sops-age",
    "wireguard-client-conf",
}
BOOTSTRAP_REFS = {('gitea-mcp-private', 'gitea-mcp-portal-owner')}


def bootstrap_reference(namespace, name):
    return name in ALLOWLIST_NAMES or (namespace, name) in BOOTSTRAP_REFS


def walk(node: object) -> Generator[Dict, None, None]:
    if isinstance(node, dict):
        yield node
        for value in node.values():
            yield from walk(value)
    elif isinstance(node, list):
        for item in node:
            yield from walk(item)


def obj_namespace(doc: Dict) -> Optional[str]:
    metadata = doc.get("metadata") or {}
    ns = metadata.get("namespace")
    return ns if isinstance(ns, str) and ns else None


def refs_from_doc(doc: Dict, default_ns: Optional[str]) -> Set[Tuple[Optional[str], str]]:
    refs: Set[Tuple[Optional[str], str]] = set()
    if doc.get("kind") == "Secret" and doc.get("apiVersion") == "v1":
        return refs  # Secret data is opaque, never a reference or diagnostic.
    for node in walk(doc):
        secret_key_ref = node.get("secretKeyRef")
        if isinstance(secret_key_ref, dict):
            name = secret_key_ref.get("name")
            if isinstance(name, str) and name:
                refs.add((default_ns, name))

        secret_ref = node.get("secretRef")
        if isinstance(secret_ref, dict):
            name = secret_ref.get("name")
            if isinstance(name, str) and name:
                refs.add((default_ns, name))

        secret_name = node.get("secretName")
        if isinstance(secret_name, str) and secret_name:
            refs.add((default_ns, secret_name))
    return refs


def production_refs_from_doc(doc: Dict, namespace: Optional[str]) -> Set[Tuple[Optional[str], str]]:
    """Known Secret reference shapes with API-specific namespace resolution.

    Ordinary local references use the resource's effective namespace. This does
    not discover additional chart-specific fields or controller-generated Secrets.
    The legacy bootstrap scanner and its fallback remain separate below.
    """
    refs = set()
    if doc.get("kind") == "Secret" and doc.get("apiVersion") == "v1":
        return refs
    spec = doc.get("spec") or {}
    cert_manager = doc.get("apiVersion") == "cert-manager.io/v1"
    certificate = cert_manager and doc.get("kind") == "Certificate"
    # Only a PersistentVolume's CSI SecretReference supports a namespace.
    # Pod env/envFrom and inline CSI use namespace-local references, even if
    # malformed source includes an unsupported namespace field.
    pv_csi = spec.get("csi") if doc.get("apiVersion") == "v1" and doc.get("kind") == "PersistentVolume" else None
    for node in walk(doc):
        for field in ("secretKeyRef", "secretRef", "nodeStageSecretRef", "nodePublishSecretRef",
                      "controllerPublishSecretRef", "controllerExpandSecretRef", "nodeExpandSecretRef"):
            ref = node.get(field)
            if isinstance(ref, dict) and isinstance(ref.get("name"), str) and ref["name"]:
                cross_namespace = node is pv_csi and field not in {"secretKeyRef", "secretRef"}
                refs.add((ref.get("namespace", namespace) if cross_namespace else namespace, ref["name"]))
        name = node.get("secretName")
        # Certificate.spec.secretName is an output managed by cert-manager.
        if isinstance(name, str) and name and not (certificate and node is spec):
            refs.add((namespace, name))
        for ref in node.get("imagePullSecrets", []) or []:
            if isinstance(ref, dict) and isinstance(ref.get("name"), str) and ref["name"]:
                refs.add((namespace, ref["name"]))
    if doc.get("apiVersion", "").startswith("helm.toolkit.fluxcd.io/") and doc.get("kind") == "HelmRelease":
        for ref in spec.get("valuesFrom", []):
            if ref.get("kind", "Secret") == "Secret":
                refs.add((namespace, ref["name"]))
    if doc.get("apiVersion", "").startswith("kustomize.toolkit.fluxcd.io/") and doc.get("kind") == "Kustomization":
        for ref in spec.get("postBuild", {}).get("substituteFrom", []):
            if ref.get("kind") == "Secret":
                refs.add((namespace, ref["name"]))
    if cert_manager and doc.get("kind") == "Issuer":
        for solver in spec.get("acme", {}).get("solvers", []):
            cloudflare = solver.get("dns01", {}).get("cloudflare", {})
            for field in ("apiTokenSecretRef", "apiKeySecretRef"):
                name = cloudflare.get(field, {}).get("name")
                if isinstance(name, str) and name:
                    refs.add((namespace, name))
    return refs


def main(path: str) -> int:
    declared: Set[Tuple[Optional[str], str]] = set()
    refs: Set[Tuple[Optional[str], str]] = set()

    from kustomize_inputs import resource_documents
    try:
        with open(path, encoding="utf-8") as handle:
            docs = resource_documents(handle.read(), "bootstrap render")
    except (OSError, ValueError):
        print("Invalid or missing bootstrap render (payload suppressed).")
        return 1

    for doc in docs:
        if not isinstance(doc, dict):
            continue
        namespace = obj_namespace(doc)

        if doc.get("kind") == "Secret":
            metadata = doc.get("metadata") or {}
            name = metadata.get("name")
            if isinstance(name, str) and name:
                declared.add((namespace, name))

        refs |= refs_from_doc(doc, namespace)

    missing = []
    for namespace, name in sorted(refs, key=lambda x: ((x[0] or ""), x[1])):
        if bootstrap_reference(namespace, name):
            continue
        if (namespace, name) in declared:
            continue
        # Legacy bootstrap-only fallback: an unnamespaced declaration matches
        # any reference namespace. Combined production validation never uses it.
        if (None, name) in declared:
            continue
        missing.append((namespace, name))

    if missing:
        print("Unresolved secret refs:")
        for namespace, name in missing:
            ns = namespace or "<cluster-scope>"
            print(f"- {ns}/{name}")
        return 1

    print("All secret references resolved (after allowlist).")
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print("usage: check_secret_refs.py <rendered.yaml>")
        sys.exit(2)
    sys.exit(main(sys.argv[1]))
