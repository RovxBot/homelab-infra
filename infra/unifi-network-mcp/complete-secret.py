"""Complete the staged SOPS Secret from a trusted operator terminal."""

import getpass
import hashlib
import hmac
import json
from pathlib import Path
import re
import socket
import ssl
import subprocess
import sys
import tempfile
import warnings

SECRET = Path("secrets/unifi-network-mcp.enc.yaml")
CONTROLLER = "192.168.1.1"


def controller_fingerprint():
    # Read only the presented certificate. The caller authenticates it against
    # the independently trusted fingerprint before any credentials are entered.
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    with socket.create_connection((CONTROLLER, 443), timeout=5) as connection:
        with context.wrap_socket(connection) as tls:
            return hashlib.sha256(tls.getpeercert(binary_form=True)).hexdigest()


def main():
    if not sys.stdin.isatty():
        sys.exit("Run this command from a local interactive terminal in the repository root.")
    warnings.simplefilter("error", getpass.GetPassWarning)

    decoded = subprocess.run(
        ["sops", "decrypt", "--output-type", "json", str(SECRET)],
        stdout=subprocess.PIPE,
        check=True,
    )
    document = json.loads(decoded.stdout)
    values = document["stringData"]
    if set(values) != {"portal-bearer-token"}:
        sys.exit("The staged Secret already has controller fields. Use the credential rotation procedure.")
    if not re.fullmatch(r"[0-9a-f]{64}", values["portal-bearer-token"]):
        sys.exit("The staged Secret has an invalid Portal bearer.")

    trusted = getpass.getpass("Trusted console SHA-256 fingerprint: ").replace(":", "").strip().lower()
    if not re.fullmatch(r"[0-9a-f]{64}", trusted):
        sys.exit("Enter the 64 SHA-256 hex digits, with optional colons.")
    if not hmac.compare_digest(controller_fingerprint(), trusted):
        sys.exit("The controller TLS fingerprint differs from the trusted fingerprint.")

    values.update({
        "controller-tls-fingerprint": trusted,
        "controller-username": getpass.getpass("Dedicated local read-only UniFi username: "),
        "controller-password": getpass.getpass("UniFi password: "),
        "controller-api-key": getpass.getpass("UniFi Network integration API key: "),
    })
    if not all(value.strip() for value in values.values()):
        sys.exit("Every credential field is required.")

    encrypted = subprocess.run(
        ["sops", "encrypt", "--filename-override", str(SECRET),
         "--input-type", "json", "--output-type", "yaml"],
        input=json.dumps(document).encode(),
        stdout=subprocess.PIPE,
        check=True,
    )
    with tempfile.TemporaryDirectory(dir=SECRET.parent) as directory:
        temporary = Path(directory) / SECRET.name
        temporary.write_bytes(encrypted.stdout)
        temporary.chmod(0o600)
        temporary.replace(SECRET)
    print(f"Updated {SECRET} with SOPS ciphertext.")


if __name__ == "__main__":
    try:
        main()
    except (OSError, subprocess.CalledProcessError, getpass.GetPassWarning) as error:
        sys.exit(f"Secret enrollment stopped ({type(error).__name__}).")
