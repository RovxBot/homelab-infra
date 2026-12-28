#!/usr/bin/env python3
"""Test the private ingress's exact host-network exception and Pod boundary."""

import argparse
import copy
import subprocess
from pathlib import Path
import tempfile

import yaml

from test_music_assistant_admission import EXCEPTIONS, POLICY, ROOT, evaluate

NAMESPACE = 'internal-ingress'
GUARD = ROOT / 'infra/internal-ingress/foundation/guard.yaml'
HOST_POLICY = 'platform-pod-standards-disallow-host-network'


def main(kyverno):
    rendered = subprocess.check_output(['kustomize', 'build', str(GUARD.parents[1])], text=True)
    deployment = next(doc for doc in yaml.safe_load_all(rendered) if doc['kind'] == 'Deployment')
    template = deployment['spec']['template']
    pod = {'apiVersion': 'v1', 'kind': 'Pod', 'metadata': dict(
        template['metadata'], name='valid', namespace=NAMESPACE, ownerReferences=[
            {'apiVersion': 'apps/v1', 'kind': 'ReplicaSet', 'name': 'internal-ingress-test',
             'uid': 'test-uid', 'controller': True}]), 'spec': template['spec']}
    cases = {
        'ownerless': lambda d: d['metadata'].pop('ownerReferences'),
        'wrong-node': lambda d: d['spec']['nodeSelector'].update({'kubernetes.io/hostname': 'metal0'}),
        'host-path': lambda d: d['spec']['volumes'].append({'name': 'host', 'hostPath': {'path': '/'}}),
        'credential': lambda d: d['spec']['volumes'][1]['secret'].update(secretName='stackrox-dns01'),
        'extra-capability': lambda d: d['spec']['containers'][0]['securityContext']['capabilities'][
            'add'].append('NET_ADMIN'),
        'privileged': lambda d: d['spec']['containers'][0]['securityContext'].update(privileged=True),
        'arbitrary-exec': lambda d: d['spec']['containers'][0]['readinessProbe']['exec'].update(
            command=['sh', '-c', 'true']),
    }
    candidates = [pod]
    for name, mutate in cases.items():
        candidate = copy.deepcopy(pod)
        candidate['metadata']['name'] = name
        mutate(candidate)
        candidates.append(candidate)
    adjacent = copy.deepcopy(deployment)
    adjacent['metadata']['name'] = 'other'
    policy_name = f'{NAMESPACE}/internal-ingress-pods'
    with tempfile.TemporaryDirectory() as directory:
        work = Path(directory)
        rows = evaluate(kyverno, GUARD, candidates, work)
        expected = {(NAMESPACE, 'valid', policy_name): 'pass'}
        expected.update({(NAMESPACE, name, policy_name): 'fail' for name in cases})
        assert rows == expected, rows
        denied = evaluate(kyverno, GUARD, [pod], work, username='ordinary-user')
        assert denied == {(NAMESPACE, 'valid', policy_name): 'fail'}, denied
        rows = evaluate(kyverno, POLICY, [deployment, adjacent], work, exceptions=EXCEPTIONS)
        assert rows[(NAMESPACE, NAMESPACE, HOST_POLICY)] == 'skip', rows
        assert rows[(NAMESPACE, 'other', HOST_POLICY)] == 'fail', rows
        assert all(result == 'pass' for (ns, name, policy), result in rows.items()
                   if name == NAMESPACE and policy != HOST_POLICY), rows
    print('Internal ingress admission: reviewed Deployment and Pod accepted; unsafe shapes and identities denied.')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--kyverno', required=True)
    main(parser.parse_args().kyverno)
