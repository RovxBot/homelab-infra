#!/usr/bin/env python3
"""Reconcile only the cluster peer's known edge routes, without logging keys."""
import argparse
import ipaddress
from pathlib import Path

CLUSTER_PEER = ipaddress.ip_network("10.77.0.2/32")
EDGE_ROUTES = tuple(ipaddress.ip_network(route) for route in (
    "192.168.1.197/32", "192.168.1.47/32",
    "10.70.60.17/32", "10.70.60.14/32",
))


def reconcile(config: str) -> str:
    lines = config.splitlines(keepends=True)
    peers = []
    peer = None
    for index, line in enumerate(lines):
        setting = line.split("#", 1)[0].strip()
        if setting.startswith("[") and setting.endswith("]"):
            peer = [] if setting.lower() == "[peer]" else None
            if peer is not None:
                peers.append(peer)
        elif peer is not None and "=" in setting:
            name, value = setting.split("=", 1)
            if name.strip().lower() == "allowedips":
                try:
                    routes = [ipaddress.ip_network(part.strip(), strict=False)
                              for part in value.split(",") if part.strip()]
                except ValueError:
                    raise ValueError("Invalid WireGuard AllowedIPs; refusing route update") from None
                peer.append((index, routes))

    matches = [peer for peer in peers
               if any(CLUSTER_PEER in routes for _, routes in peer)]
    if len(matches) != 1:
        raise ValueError("Expected exactly one cluster peer with 10.77.0.2/32")
    cluster = matches[0]
    for other in peers:
        if other is cluster:
            continue
        if any(route.version == 4 and route.overlaps(target)
               for _, routes in other for route in routes
               for target in (CLUSTER_PEER, *EDGE_ROUTES)):
            raise ValueError("Another peer overlaps a cluster route; refusing route update")

    existing = {route for _, routes in cluster for route in routes}
    missing = [str(route) for route in EDGE_ROUTES if route not in existing]
    if not missing:
        return config

    index = next(index for index, routes in cluster if CLUSTER_PEER in routes)
    line = lines[index]
    body = line.rstrip("\r\n")
    ending = line[len(body):]
    setting, marker, comment = body.partition("#")
    suffix = setting[len(setting.rstrip()):]
    lines[index] = setting.rstrip() + ", " + ", ".join(missing) + suffix + marker + comment + ending
    return "".join(lines)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("config", type=Path)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    # The bootstrap invokes this only after writing the new 0600 config and
    # before wg-quick starts. Never run it on a live interface as a migration.
    original = args.config.read_text()
    updated = reconcile(original)
    if original != updated:
        if args.check:
            raise SystemExit("Required edge routes are missing; refusing to forward")
        args.config.write_text(updated)


if __name__ == "__main__":
    main()
