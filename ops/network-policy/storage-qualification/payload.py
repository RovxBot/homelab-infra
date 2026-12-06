"""Emit deterministic, non-secret bytes for one storage checkpoint."""

import argparse
from hashlib import shake_256
import sys


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("checkpoint", help="recorded run identifier and checkpoint")
    parser.add_argument("--mib", type=int, default=32)
    args = parser.parse_args()
    if not 1 <= args.mib <= 512:
        parser.error("--mib must be between 1 and 512")

    seed = args.checkpoint.encode("utf-8")
    for index in range(args.mib):
        block = shake_256(seed + b"\0" + index.to_bytes(4, "big"))
        sys.stdout.buffer.write(block.digest(1024 * 1024))


if __name__ == "__main__":
    main()
