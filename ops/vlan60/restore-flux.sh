#!/usr/bin/env bash
# Run from the approved merge checkout on Arch. See docs/runbooks/vlan60-restoration.md.
set -euo pipefail
umask 077
exec python3 "$(dirname "$0")/restore_flux.py" "$@"
