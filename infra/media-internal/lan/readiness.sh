#!/bin/sh
# Verify hostname, public trust and the projected certificate on every listener.
set -eu
test "$(curl --noproxy '*' --silent --show-error --max-time 1.5 --output /dev/null --write-out '%{http_code}' --resolve jellyfin.internal.cooked.beer:8447:127.0.0.1 https://jellyfin.internal.cooked.beer:8447/__media_tls_ready)" = 204

