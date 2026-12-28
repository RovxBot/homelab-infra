#!/usr/bin/env python3
"""Build the additive internal Jellyfin TLS and availability template."""

import argparse
from pathlib import Path

from build_cert_manager_profile import CERT_MANAGER_URL, GROUP, gauge, master
from build_infrastructure_profile import uid
from build_kubernetes_profile import serialize

TEMPLATE = 'Homelab Internal Jellyfin HTTPS'
ORIGIN = 'https://jellyfin.internal.cooked.beer/health'
METRICS = 'jellyfin.internal.certificate.metrics'
EXPIRY = 'jellyfin.internal.certificate.expiry'
HEALTH = 'jellyfin.internal.https.health'


def build():
    health = master(HEALTH, ORIGIN, tls=True)
    health.update(value_type='UNSIGNED', history='7d', preprocessing=[
        {'type': 'JAVASCRIPT', 'parameters': ['return 1;']},
    ])
    labels = ('namespace="internal-ingress", name="jellyfin-internal", '
              'issuer_name="internal-ingress-acme", issuer_kind="Issuer", issuer_group="cert-manager.io"')
    expiry = gauge(EXPIRY, METRICS,
                   'certmanager_certificate_expiration_timestamp_seconds{' + labels + '}',
                   minimum=1, units='unixtime')
    items = [health, master(METRICS, CERT_MANAGER_URL), expiry]
    trigger_data = [
        ('Internal Jellyfin HTTPS check missing', f'nodata(/{TEMPLATE}/{HEALTH},3m)=1', 'AVERAGE'),
        ('Internal Jellyfin certificate expiry telemetry missing', f'nodata(/{TEMPLATE}/{EXPIRY},5m)=1', 'WARNING'),
        ('Internal Jellyfin certificate expires within 14 days',
         f'nodata(/{TEMPLATE}/{EXPIRY},5m)=0 and last(/{TEMPLATE}/{EXPIRY})-now()<1209600', 'HIGH'),
    ]
    triggers = [{'uuid': uid(name), 'name': name, 'expression': expression, 'priority': priority}
                for name, expression, priority in trigger_data]
    return {'zabbix_export': {
        'version': '8.0',
        'template_groups': [{'name': GROUP, 'uuid': uid('group')}],
        'templates': [{'uuid': uid(TEMPLATE), 'template': TEMPLATE, 'name': TEMPLATE,
                       'groups': [{'name': GROUP}], 'items': items}],
        'triggers': triggers,
    }}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', type=Path, required=True)
    options = parser.parse_args()
    options.output.write_text(serialize(build()))


if __name__ == '__main__':
    main()
