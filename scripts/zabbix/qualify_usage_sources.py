#!/usr/bin/env python3
"""Bounded read-only utilisation source preflight; never changes the cluster.

Requires an already authenticated kubectl context. Reads only nodes, pods,
ReplicaSets, Jobs and Metrics API lists; TLS probes send no credentials.
Output deliberately excludes addresses, Pod specs and all credential material.
"""
import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
import datetime
from decimal import Decimal
import json
from pathlib import Path
import re
import socket
import ssl
import subprocess


def quantity(value):
    match = re.fullmatch(r'([+]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+))([eE][+-]?[0-9]+|[numkKMGTPE]|[KMGTPE]i)?', value)
    if not match:
        raise ValueError('Invalid resource quantity')
    scale = {'n': Decimal('1e-9'), 'u': Decimal('1e-6'), 'm': Decimal('1e-3'), 'k': 1000, 'K': 1000,
             **{s: 1000 ** i for i, s in enumerate('MGTPE', 2)},
             **{s + 'i': 1024 ** i for i, s in enumerate('KMGTPE', 1)}}
    suffix = match[2] or ''
    return Decimal(match[1]) * (Decimal(1) if not suffix else
        Decimal(10) ** int(suffix[1:]) if re.fullmatch(r'[eE][+-]?[0-9]+', suffix) else Decimal(scale[suffix]))


def workload_counts(pods, replicasets, jobs):
    parents = {(p['metadata']['namespace'], kind, p['metadata']['name'], p['metadata']['uid']): p
               for kind, values in [('ReplicaSet', replicasets), ('Job', jobs)] for p in values}
    workloads = set()
    for pod in pods:
        meta = pod['metadata']
        refs = [r for r in meta.get('ownerReferences', []) if r.get('controller')]
        ref = refs[0] if refs else {'kind': 'Pod', 'name': meta['uid']}
        parent = parents.get((meta['namespace'], ref['kind'], ref['name'], ref.get('uid')))
        if parent:
            ref = next((r for r in parent['metadata'].get('ownerReferences', []) if r.get('controller')), ref)
        workloads.add((meta['namespace'], ref['kind'], ref['name']))
    return len(workloads)


def preflight():
    def read(*args):
        # Never emit kubectl diagnostics: exec authentication plugins may include
        # sensitive information. No shell, logging or kubeconfig export is used.
        result = subprocess.run(['kubectl', '--request-timeout=8s', *args],
                                capture_output=True, timeout=20)
        if result.returncode:
            raise RuntimeError('Read-only Kubernetes preflight unavailable; diagnostics withheld')
        return result.stdout
    def api(path):
        doc = json.loads(read('get', '--raw', path))
        if doc.get('metadata', {}).get('continue') or len(doc.get('items', [])) > 500:
            raise RuntimeError('Inventory exceeds bounded preflight')
        return doc['items']
    nodes = api('/api/v1/nodes?limit=500')
    pods = api('/api/v1/pods?limit=500')
    rs = api('/apis/apps/v1/replicasets?limit=500')
    jobs = api('/apis/batch/v1/jobs?limit=500')
    nm = api('/apis/metrics.k8s.io/v1beta1/nodes')
    pm = api('/apis/metrics.k8s.io/v1beta1/pods')
    ca = base64.b64decode(read('config', 'view', '--raw', '--minify',
                             '-o', 'jsonpath={.clusters[0].cluster.certificate-authority-data}'), validate=True).decode()
    context = ssl.create_default_context(cadata=ca)
    def tls(node):
        address = next(a['address'] for a in node['status']['addresses'] if a['type'] == 'InternalIP')
        result = {'node': node['metadata']['name'], 'verification': 'unavailable'}
        try:
            with socket.create_connection((address, 10250), timeout=4) as connection:
                with context.wrap_socket(connection, server_hostname=address):
                    result['verification'] = 'verified'
        except ssl.SSLCertVerificationError as error:
            result.update(verification='failed', verifyCode=error.verify_code,
                          reason=error.verify_message)
        except (OSError, TimeoutError):
            result['reason'] = 'Connection unavailable'
        return result
    with ThreadPoolExecutor(max_workers=8) as pool:
        probes = list(pool.map(tls, nodes))
    active = [p for p in pods if p.get('status', {}).get('phase') not in ('Succeeded', 'Failed')]
    namespaces = len({p['metadata']['namespace'] for p in pods})
    containers = sum(len(p.get('spec', {}).get('containers', [])) for p in active)
    workloads = workload_counts(active, rs, jobs)
    nominal_items = 5 + 13 * len(nodes) + 7 * (len(active) + containers) + 5 * (namespaces + workloads + 2)
    now = datetime.datetime.now(datetime.timezone.utc)
    node_inventory = {n['metadata']['name']: n for n in nodes}
    node_samples = []
    for metric in nm:
        n = node_inventory[metric['metadata']['name']]
        node_samples.append({'node': metric['metadata']['name'], 'timestamp': metric['timestamp'],
            'window': metric['window'], 'cpuCores': float(quantity(metric['usage']['cpu'])),
            'memoryWorkingSetBytes': int(quantity(metric['usage']['memory'])),
            'capacityCPU': float(quantity(n['status']['capacity']['cpu'])),
            'allocatableCPU': float(quantity(n['status']['allocatable']['cpu'])),
            'capacityMemoryBytes': int(quantity(n['status']['capacity']['memory'])),
            'allocatableMemoryBytes': int(quantity(n['status']['allocatable']['memory']))})
    return {'observedAt': now.isoformat(), 'scope': 'Read-only snapshot; not history, accuracy or N-1 acceptance',
        'inventory': {'nodes': len(nodes), 'totalPods': len(pods), 'activePods': len(active),
                      'applicationContainers': containers, 'namespacesWithPods': namespaces, 'logicalWorkloads': workloads},
        'metricsAPI': {'nodesReporting': len(nm), 'podsReporting': len(pm),
            'nodeCPUCoreSnapshot': float(sum(quantity(n['usage']['cpu']) for n in nm)),
            'nodeWorkingSetBytesSnapshot': int(sum(quantity(n['usage']['memory']) for n in nm)),
            'nodeSamples': node_samples,
            'containersReporting': sum(len(p['containers']) for p in pm),
            'containerCPUCoreSnapshot': float(sum(quantity(c['usage']['cpu']) for p in pm for c in p['containers'])),
            'containerWorkingSetBytesSnapshot': int(sum(quantity(c['usage']['memory']) for p in pm for c in p['containers'])),
            'oldestNodeSampleAgeSeconds': round(max((now - datetime.datetime.fromisoformat(
                n['timestamp'].replace('Z', '+00:00'))).total_seconds() for n in nm), 1)},
        'kubeletTLSUsingAPICAAndInternalIP': probes,
        'experimentalBudget': {'numericItems': nominal_items, 'nominalNumericVPS': round(nominal_items / 60, 2),
            'additionalNonNumeric': 'one master + six discovery rules',
            'caveats': 'Estimate excludes init/ephemeral containers, churn and the existing inventory items; not deployed'},
        'decision': 'blocked: Metrics Server excludes accurate monitoring; qualify direct kubelet /metrics/resource with trusted serving certificates first'}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    try:
        args.output.write_text(json.dumps(preflight(), indent=2) + '\n')
    except Exception:
        parser.exit(1, 'Read-only utilisation preflight unavailable; sensitive diagnostics withheld.\n')
    print('Sanitised read-only source preflight written; no production writes')
