#!/bin/sh
# This one-shot container shares the Job deadline. Its result is delivery
# evidence, while the collector container supplies the Job's assurance result.
set -eu
spool=${ASSURANCE_SPOOL:-/run/assurance/snapshot}
psk=${ASSURANCE_PSK_DIR:-/run/sender}
server=${ASSURANCE_ZABBIX_SERVER:-zabbix-server.zabbix.svc}
remaining=150
while [ ! -s "$spool" ] && [ "$remaining" -gt 0 ]; do
    sleep 1
    remaining=$((remaining - 1))
done
if [ ! -s "$spool" ]; then
    printf '%s\n' '{"assuranceDelivery":"missing_snapshot"}'
elif [ ! -r "$psk/key" ] || [ ! -s "$psk/identity" ]; then
    printf '%s\n' '{"assuranceDelivery":"missing_credentials"}'
elif zabbix_sender -z "$server" -p 10051 -t 5 \
    -s 'homelab-kyverno-assurance' -k 'security.kyverno.assurance.snapshot' \
    --tls-connect psk --tls-psk-identity "$(cat "$psk/identity")" --tls-psk-file "$psk/key" \
    -o "$(cat "$spool")" >/dev/null 2>&1; then
    printf '%s\n' '{"assuranceDelivery":"accepted_for_processing"}'
else
    printf '%s\n' '{"assuranceDelivery":"failed"}'
fi
