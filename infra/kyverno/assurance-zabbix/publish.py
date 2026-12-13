"""Run the independent assurance and stage its bounded aggregate for delivery."""
import json
import os
from pathlib import Path
import subprocess
import sys
import time

COUNTS = (
    "policyInventory", "policyConfiguration", "policyReadiness", "exceptionInventory",
    "exceptionMetadata", "exceptionDue", "exceptionExpired",
)
MAX_COUNT = 100_000


def envelope(stdout, code, observed_at):
    snapshot = {"schemaVersion": 1, "observedAt": observed_at, "status": "unknown", "counts": None}
    try:
        result = json.loads(stdout)
        if not isinstance(result, dict) or set(result) != {"status", *COUNTS}:
            return snapshot
        status = result["status"]
        if (status, code) not in (("ok", 0), ("warning", 0), ("failed", 1)):
            return snapshot
        counts = {key: result[key] for key in COUNTS}
        if all(type(count) is int and 0 <= count <= MAX_COUNT for count in counts.values()):
            snapshot.update(status=status, counts=counts)
    except ValueError:
        pass
    return snapshot


def main(assurance="/opt/assurance/assurance.py", output=Path("/run/assurance/snapshot")):
    result = subprocess.run([sys.executable, "-B", assurance], stdout=subprocess.PIPE, text=True)
    observed_at = int(time.time())
    print(result.stdout, end="", flush=True)
    try:
        snapshot = envelope(result.stdout, result.returncode, observed_at)
        pending = output.with_suffix(".pending")
        pending.write_text(json.dumps(snapshot, separators=(",", ":")) + "\n")
        os.replace(pending, output)
    except OSError:
        print('{"assuranceExport":"unavailable"}', flush=True)
    return result.returncode if result.returncode >= 0 else 128 - result.returncode


if __name__ == "__main__":
    raise SystemExit(main())
