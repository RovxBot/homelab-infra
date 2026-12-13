#!/usr/bin/env python3
"""Export the dedicated Kyverno assurance template for native Zabbix import."""
import argparse
from pathlib import Path
import uuid

from build_kubernetes_profile import serialize

NAME = 'Homelab Security - Kyverno Policy Assurance'
HOST = 'homelab-kyverno-assurance'
GROUP = 'Templates/Homelab'
KEY = 'security.kyverno.assurance.'
SNAPSHOT = KEY + 'snapshot'
UNAVAILABLE = 'Kyverno assurance evidence is unavailable'
COUNTS = {
    'policyInventory': 'Policy inventory differences',
    'policyConfiguration': 'Policy configuration differences',
    'policyReadiness': 'Policies with unready status',
    'exceptionInventory': 'Exception inventory differences',
    'exceptionMetadata': 'Exceptions with invalid metadata',
    'exceptionDue': 'Exceptions due for review',
    'exceptionExpired': 'Expired exceptions',
}
RECOVERY_PREREQUISITES = {
    'policyConfiguration': ('policyInventory',),
    'policyReadiness': ('policyInventory',),
    'exceptionMetadata': ('exceptionInventory',),
    'exceptionExpired': ('exceptionInventory', 'exceptionMetadata'),
    'exceptionDue': ('exceptionInventory', 'exceptionMetadata', 'exceptionExpired'),
}
SOURCE = '{$KYVERNO.ASSURANCE.SENDER.SOURCE}'
AGE = '{$KYVERNO.ASSURANCE.AGE}'


def uid(key):
    return uuid.UUID(bytes=uuid.uuid5(uuid.NAMESPACE_URL, NAME + '/' + key).bytes, version=4).hex


def item(key, name, kind, value_type='UNSIGNED', **fields):
    return {'uuid': uid(key), 'name': name, 'key': key, 'type': kind, 'value_type': value_type,
            'history': '7d', 'trends': '0', **fields}


def trigger(name, problem, recovery, description, priority, signal):
    return {'uuid': uid(name), 'name': name, 'priority': priority, 'expression': problem,
            'recovery_mode': 'RECOVERY_EXPRESSION', 'recovery_expression': recovery,
            'description': description, 'tags': [
                {'tag': 'scope', 'value': 'security-operations'},
                {'tag': 'signal', 'value': signal},
            ]}


def build():
    ref = f'/{NAME}/{SNAPSHOT}'

    def read(path):
        return f'max(jsonpath({ref},#1,"$.{path}"))'

    observed = read('observedAt')
    # The server is UTC. Count receipts in the observation's current or preceding
    # hour using durable history. Processing an extra receipt disqualifies its
    # whole slot, including same-second repeats and restarts of the server.
    current = f'floor({observed}/3600)=floor(now()/3600) and count({ref},1h:now/h+1h-1s)=1'
    previous = f'floor({observed}/3600)=floor(now()/3600)-1 and count({ref},1h:now/h-1s)=1'
    valid = (f'nodata({ref},{AGE},"strict")=0 and {observed}>0 and now()>={observed} '
             f'and now()-{observed}<={AGE} and (({current}) or ({previous}))')
    eligible = f'({valid})'
    triggers = [trigger(UNAVAILABLE, f'not {eligible}', eligible,
                        'Inspect the independent assurance Job output and the sender result. '
                        'Missing, late, malformed or repeated evidence cannot resolve finding problems.',
                        'WARNING', 'evidence')]
    items = [item(SNAPSHOT, 'Kyverno assurance: Latest received envelope', 'TRAP', 'TEXT',
                  allowed_hosts=SOURCE, preprocessing=[{'type': 'JAVASCRIPT', 'parameters': [
                      Path(__file__).with_name('kyverno_assurance_snapshot.js').read_text()]}],
                  description='Validated shape only. Check the evidence problem for freshness and uniqueness.')]
    fields = {'observedAt': 'Observation timestamp', **{f'counts.{key}': label for key, label in COUNTS.items()}}
    for field, label in fields.items():
        items.append(item(KEY + field, 'Kyverno assurance: ' + label, 'DEPENDENT',
                          master_item={'key': SNAPSHOT},
                          preprocessing=[{'type': 'JSONPATH', 'parameters': ['$.' + field],
                                          'error_handler': 'DISCARD_VALUE'}],
                          description='Last received value. Interpret with the evidence problem and observation timestamp.',
                          **({'units': 'unixtime'} if field == 'observedAt' else {})))
    for key, label in COUNTS.items():
        count = read('counts.' + key)
        # Missing resources and invalid exception metadata can hide other
        # findings. Expiry moves a due exception into a critical category.
        clear = ' and '.join(f'{read("counts." + category)}=0'
                             for category in (key, *RECOVERY_PREREQUISITES.get(key, ())))
        triggers.append(trigger(
            'Kyverno assurance: ' + label, f'{eligible} and {count}>0', f'{eligible} and {clear}',
            'Review the authorized independent assurance evidence and policy source. '
            'Recovery requires a current observation with clear prerequisites and zero findings in this category.',
            'WARNING' if key == 'exceptionDue' else 'AVERAGE', key,
        ))
    return {'zabbix_export': {
        'version': '8.0', 'template_groups': [{'uuid': uid(GROUP), 'name': GROUP}],
        'templates': [{'uuid': uid(NAME), 'template': NAME, 'name': NAME,
                       'description': 'Hourly aggregate findings on a dedicated PSK-only host. See #2139.',
                       'groups': [{'name': GROUP}], 'items': items,
                       'macros': [
                           {'macro': SOURCE, 'value': '127.0.0.1,::1',
                            'description': 'Set on the dedicated host to the verified source range seen by the server.'},
                           {'macro': AGE, 'value': '4500',
                            'description': 'Observation lifetime in seconds. Keep above one hourly interval and below two.'},
                       ]}],
        'triggers': triggers,
    }}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()
    args.output.write_text(serialize(build()))
