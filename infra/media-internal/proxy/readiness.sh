#!/bin/sh
# Verify hostname, public trust and the projected certificate on every listener.
set -eu
test "$(curl --noproxy '*' --silent --show-error --max-time 1.5 --output /dev/null --write-out '%{http_code}' --resolve radarr.internal.cooked.beer:8443:127.0.0.1 https://radarr.internal.cooked.beer:8443/__media_tls_ready)" = 204
test "$(curl --noproxy '*' --silent --show-error --max-time 1.5 --output /dev/null --write-out '%{http_code}' --resolve sonarr.internal.cooked.beer:8444:127.0.0.1 https://sonarr.internal.cooked.beer:8444/__media_tls_ready)" = 204
test "$(curl --noproxy '*' --silent --show-error --max-time 1.5 --output /dev/null --write-out '%{http_code}' --resolve prowlarr.internal.cooked.beer:8445:127.0.0.1 https://prowlarr.internal.cooked.beer:8445/__media_tls_ready)" = 204
test "$(curl --noproxy '*' --silent --show-error --max-time 1.5 --output /dev/null --write-out '%{http_code}' --resolve seer.internal.cooked.beer:8446:127.0.0.1 https://seer.internal.cooked.beer:8446/__media_tls_ready)" = 204
test "$(curl --noproxy '*' --silent --show-error --max-time 1.5 --output /dev/null --write-out '%{http_code}' --resolve jellyfin.internal.cooked.beer:8447:127.0.0.1 https://jellyfin.internal.cooked.beer:8447/__media_tls_ready)" = 204
test "$(curl --noproxy '*' --silent --show-error --max-time 1.5 --output /dev/null --write-out '%{http_code}' --resolve sabnzbd.internal.cooked.beer:8448:127.0.0.1 https://sabnzbd.internal.cooked.beer:8448/__media_tls_ready)" = 204
