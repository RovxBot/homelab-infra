#!/usr/bin/env python3
"""One-time migration of HA 2026.12's persisted HTTP trusted proxy settings.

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

TARGETS = ("10.70.60.10/32", "10.70.60.13/32")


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
    missing = [target for target in TARGETS
               if not any(ipaddress.ip_network(target).version == network.version
                          and ipaddress.ip_network(target).subnet_of(network)
                          for network in networks)]
    proxies.extend(missing)
    return missing


def atomic_private_write(path, data, *, exclusive=False):
    """Write private bytes atomically; never overwrite the original backup."""
    fd, temporary = tempfile.mkstemp(prefix=".vlan60-http-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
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
    marker = storage.with_name("http.vlan60-proxies-applied")
    backup = storage.with_name("http.pre-vlan60-proxies")
    if marker.exists():
        print("VLAN60 HTTP proxy migration already completed")
        return
    if not storage.exists():
        # A brand-new HA install has no prior settings to preserve. Do not
        # fabricate the store; use the supported HTTP settings on first setup.
        print("No existing HTTP store; skipping existing-instance migration")
        return
    info = storage.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("Expected a regular HTTP store file")
    if (info.st_uid, info.st_gid) != (os.geteuid(), os.getegid()):
        raise ValueError("Unexpected HTTP store ownership; refusing to replace it")
    original = storage.read_bytes()
    document = json.loads(original)
    if not isinstance(document, dict):
        raise ValueError("Expected an HTTP store document")
    missing = update_store(document)
    if missing:
        if backup.exists():
            if backup.is_symlink() or backup.read_bytes() != original:
                raise ValueError("Existing migration backup differs; review before retrying")
        else:
            atomic_private_write(backup, original, exclusive=True)
        # Keep store private, preserve every value except the appended entries.
        atomic_private_write(storage, (json.dumps(document, indent=2) + "\n").encode())
        print("Added verified VLAN60 trusted proxy addresses: " + ", ".join(missing))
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
