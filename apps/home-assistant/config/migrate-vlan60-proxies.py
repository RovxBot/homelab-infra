#!/usr/bin/env python3
"""Version 2 migration of HA 2026.12's persisted HTTP trusted proxies.

The HA service must be stopped (the Recreate Deployment runs this as an init
container). Only the stable trusted_proxies list is modified. Do not use this
as a general-purpose editor of Home Assistant's private storage.
"""
import argparse
import ipaddress
import json
import os
from pathlib import Path
import stat
import sys
import tempfile

# Cloudflared can land on any of the eight untainted VLAN60 nodes.
TARGETS = tuple(f"10.70.60.{octet}/32" for octet in (10, 12, 13, 14, 15, 16, 17, 18))
RETIRED = {ipaddress.ip_network(f"192.168.1.{octet}/32")
           for octet in (190, 191, 193)}


def update_store(document):
    if (document.get("key"), document.get("version"),
            document.get("minor_version")) != ("http", 3, 2):
        raise ValueError("Unsupported HTTP store schema; expected http 3.2")
    data = document.get("data")
    if not isinstance(data, dict) or data.get("yaml_migration_done") is not True:
        raise ValueError("HTTP YAML migration is not confirmed")
    if "pending" not in data or data["pending"] is not None:
        raise ValueError("HTTP settings have a pending trial; resolve it first")
    stable = data.get("stable")
    if not isinstance(stable, dict) or stable.get("use_x_forwarded_for") is not True:
        raise ValueError("Expected existing forwarded-header trust configuration")
    proxies = stable.get("trusted_proxies")
    if not isinstance(proxies, list) or not all(isinstance(p, str) for p in proxies):
        raise ValueError("Expected an existing trusted proxy list")
    try:
        networks = [ipaddress.ip_network(proxy) for proxy in proxies]
    except ValueError:
        raise ValueError("Invalid existing trusted proxy entry") from None
    kept = [(proxy, network) for proxy, network in zip(proxies, networks)
            if network not in RETIRED]
    missing = []
    for target in TARGETS:
        address = ipaddress.ip_network(target)
        if not any(address.version == network.version and address.subnet_of(network)
                   for _, network in kept):
            missing.append(target)
    updated = [proxy for proxy, _ in kept] + missing
    if updated == proxies:
        return False
    stable["trusted_proxies"] = updated
    return True


def atomic_private_write(path, data, *, exclusive=False, mode=0o600):
    """Write private bytes atomically; never overwrite the original backup."""
    fd, temporary = tempfile.mkstemp(prefix=".vlan60-http-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fchmod(stream.fileno(), mode)
            os.fsync(stream.fileno())
        if exclusive:
            os.link(temporary, path)
        else:
            os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        Path(temporary).unlink(missing_ok=True)


def migrate(storage):
    marker = storage.with_name("http.vlan60-proxies-v2-applied")
    backup = storage.with_name("http.pre-vlan60-proxies-v2")
    if marker.exists():
        print("VLAN60 HTTP proxy migration already completed")
        return
    if not storage.exists() and not storage.is_symlink():
        # A brand-new HA install has no prior settings to preserve. Do not
        # fabricate the store; HA imports the GitOps HTTP YAML on first setup.
        print("No existing HTTP store; skipping existing-instance migration")
        return
    info = storage.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("Expected a regular HTTP store file")
    if (info.st_uid, info.st_gid) != (os.geteuid(), os.getegid()):
        raise ValueError("Unexpected HTTP store ownership; refusing to replace it")
    mode = stat.S_IMODE(info.st_mode)
    if mode & ~0o600:
        raise ValueError("Expected private HTTP store permissions")
    original = storage.read_bytes()
    document = json.loads(original)
    if not isinstance(document, dict):
        raise ValueError("Expected an HTTP store document")
    if update_store(document):
        if backup.exists():
            if backup.is_symlink() or backup.read_bytes() != original:
                raise ValueError("Existing migration backup differs; review before retrying")
        else:
            atomic_private_write(backup, original, exclusive=True)
        # Keep the source mode and ownership. The backup always stays private.
        atomic_private_write(storage, (json.dumps(document, indent=2) + "\n").encode(), mode=mode)
        print("Updated VLAN60 proxy addresses in the HTTP store")
    else:
        print("Verified VLAN60 proxy addresses are already trusted")
    atomic_private_write(marker, b"completed\n", exclusive=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("storage", type=Path)
    args = parser.parse_args()
    try:
        migrate(args.storage)
    except (ValueError, OSError) as error:
        # Report the category only: do not log storage contents or path data.
        if isinstance(error, json.JSONDecodeError):
            print("HTTP proxy migration refused: malformed JSON", file=sys.stderr)
        elif isinstance(error, OSError):
            print("HTTP proxy migration refused: file operation failed", file=sys.stderr)
        else:
            print(f"HTTP proxy migration refused: {error}", file=sys.stderr)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
