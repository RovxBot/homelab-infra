"""Synthetic Kubernetes API shapes and expected physical quantities, no live data."""
import copy
import datetime
import time


def iso(seconds):
    return datetime.datetime.fromtimestamp(seconds, datetime.timezone.utc).isoformat().replace('+00:00', 'Z')


def snapshot():
    now = int(time.time())
    def meta(name, namespace=None):
        result = {'name': name, 'uid': name + '-uid', 'creationTimestamp': iso(now - 3600)}
        if namespace:
            result['namespace'] = namespace
        return result
    def owner(kind, name):
        return [{'kind': kind, 'name': name, 'uid': name + '-uid', 'controller': True}]
    def listing(kind, items):
        return {'apiVersion': 'v1', 'kind': kind, 'metadata': {'resourceVersion': '1'}, 'items': items}
    nodes = [{'metadata': meta('metal' + str(i)), 'status': {
        'capacity': {'cpu': '4', 'memory': '16Gi'},
        'allocatable': {'cpu': '3900m', 'memory': '15Gi'}}} for i in range(8)]
    node_metrics = [{'metadata': {'name': n['metadata']['name']}, 'timestamp': iso(now - 20),
                     'window': '30.25s', 'usage': {'cpu': '1250000000n', 'memory': '128Mi'}} for n in nodes]
    pods, pod_metrics = [], []
    for pod_name, kind, controller in [('web-a', 'ReplicaSet', 'web-abc'),
                                       ('web-b', 'ReplicaSet', 'web-abc'),
                                       ('build-a', 'Job', 'build-123')]:
        m = meta(pod_name, 'test')
        m['ownerReferences'] = owner(kind, controller)
        pods.append({'metadata': m, 'spec': {'nodeName': 'metal0',
            'containers': [{'name': 'app'}, {'name': 'sidecar'}]},
            'status': {'phase': 'Running', 'containerStatuses': [
                {'name': c, 'state': {'running': {'startedAt': iso(now - 3500)}}}
                for c in ('app', 'sidecar')]}})
        pod_metrics.append({'metadata': {'name': pod_name, 'namespace': 'test'},
            'timestamp': iso(now - 20), 'window': '30s', 'containers': [
                {'name': 'app', 'usage': {'cpu': '100m', 'memory': '64Mi'}},
                {'name': 'sidecar', 'usage': {'cpu': '0.2', 'memory': '32Mi'}}]})
    rs = {'metadata': meta('web-abc', 'test')}
    rs['metadata']['ownerReferences'] = owner('Deployment', 'web')
    job = {'metadata': meta('build-123', 'test')}
    job['metadata']['ownerReferences'] = owner('CronJob', 'build')
    return {'started': now, 'finished': now, 'nodes': listing('NodeList', nodes),
        'pods': listing('PodList', pods), 'replicasets': listing('ReplicaSetList', [rs]),
        'jobs': listing('JobList', [job]), 'nodeMetrics': listing('NodeMetricsList', node_metrics),
        'podMetrics': listing('PodMetricsList', pod_metrics)}


def cases():
    """(name, input, expected subset or rejection); run in native Duktape too."""
    base = snapshot()
    result = [('healthy', base, {'node_cpu': 10, 'container_cpu': 0.9, 'workloads': 2,
                                'missing_nodes': 0, 'missing_containers': 0})]
    def case(label, mutate, expected):
        x = copy.deepcopy(base)
        mutate(x)
        result.append((label, x, expected))
    case('missing-node', lambda x: x['nodeMetrics']['items'].pop(), {'missing_nodes': 1, 'node_cpu': None})
    case('missing-container', lambda x: x['podMetrics']['items'][0]['containers'].pop(),
         {'missing_containers': 1, 'container_cpu': None})
    case('missing-pod', lambda x: x['podMetrics']['items'].pop(0), {'missing_containers': 2})
    case('stale-source', lambda x: x['nodeMetrics']['items'][0].update(timestamp=iso(time.time() - 120)),
         {'missing_nodes': 1})
    case('future-source', lambda x: x['nodeMetrics']['items'][0].update(timestamp=iso(time.time() + 60)),
         {'missing_nodes': 1})
    case('bad-quantity', lambda x: x['nodeMetrics']['items'][0]['usage'].update(cpu='NaN'), {'missing_nodes': 1})
    case('negative-quantity', lambda x: x['nodeMetrics']['items'][0]['usage'].update(memory='-1Ki'), {'missing_nodes': 1})
    case('zero-is-valid', lambda x: x['nodeMetrics']['items'][0]['usage'].update(cpu='0', memory='0'),
         {'missing_nodes': 0, 'node_cpu': 8.75})
    case('quantity-exponent', lambda x: x['nodeMetrics']['items'][0]['usage'].update(cpu='1250m', memory='1e6'),
         {'missing_nodes': 0, 'node_cpu': 10})
    case('terminal-pod', lambda x: x['pods']['items'][0]['status'].update(phase='Succeeded'),
         {'containers': 4, 'container_cpu': 0.6})
    case('terminating-running-pod', lambda x: x['pods']['items'][0]['metadata'].update(deletionTimestamp=iso(time.time())),
         {'containers': 6, 'container_cpu': 0.9})
    case('pending-pod', lambda x: x['pods']['items'][0]['status'].update(phase='Pending', containerStatuses=[]),
         {'missing_containers': 2, 'container_cpu': None})
    case('reused-pod-name', lambda x: x['pods']['items'][0]['metadata'].update(
        uid='replacement-uid', creationTimestamp=iso(time.time() - 5)), {'missing_containers': 2})
    case('restarted-container', lambda x: x['pods']['items'][0]['status']['containerStatuses'][0]['state']['running'].update(
        startedAt=iso(time.time() - 5)), {'missing_containers': 1})
    case('owner-uid-mismatch', lambda x: x['replicasets']['items'][0]['metadata'].update(uid='replacement-uid'),
         {'unresolved': 2, 'workloads': 2})
    case('no-name-heuristics', lambda x: x['pods']['items'][0]['metadata'].update(ownerReferences=[]), {'workloads': 3})
    case('pagination', lambda x: x['pods']['metadata'].update(continue_='unused', **{'continue': 'next'}), None)
    case('empty-nodes', lambda x: x['nodes'].update(items=[]), None)
    case('stale-collection', lambda x: x.update(started=x['started'] - 60, finished=x['finished'] - 60), None)
    case('slow-collection', lambda x: x.update(started=x['started'] - 21), None)
    case('wrong-list-kind', lambda x: x['podMetrics'].update(kind='Status'), None)
    def sidecars(x):
        p, m = x['pods']['items'][0], x['podMetrics']['items'][0]
        for status_field, c in [('initContainerStatuses', 'init-sidecar'), ('ephemeralContainerStatuses', 'debug')]:
            p['status'][status_field] = [{'name': c, 'state': {'running': {'startedAt': iso(time.time() - 1000)}}}]
            m['containers'].append({'name': c, 'usage': {'cpu': '50000u', 'memory': '1M'}})
        p['status']['initContainerStatuses'].append({'name': 'finished-init', 'state': {'terminated': {}}})
    case('init-sidecar-and-ephemeral', sidecars, {'containers': 8, 'container_cpu': 1.0})
    return result


def scaled_snapshot():
    """Synthetic 172-Pod/201-container/101-workload/26-namespace cost model.

    Matches the bounded inventory size, not real object contents or production
    CPU/memory demand. Padding represents otherwise unretained Pod metadata.
    """
    result = snapshot()
    pod = result['pods']['items'][0]
    metric = result['podMetrics']['items'][0]
    pods, metrics, replicasets = [], [], []
    for i in range(101):
        rs = copy.deepcopy(result['replicasets']['items'][0])
        rs['metadata'].update(name='work-' + str(i), uid='work-' + str(i) + '-uid', namespace='ns-' + str(i % 26))
        rs['metadata']['ownerReferences'][0].update(name='workload-' + str(i), uid='workload-' + str(i) + '-uid')
        replicasets.append(rs)
    for i in range(172):
        p, m = copy.deepcopy(pod), copy.deepcopy(metric)
        rs = replicasets[i % 101]['metadata']
        name, ns = 'pod-' + str(i), rs['namespace']
        p['metadata'].update(name=name, uid=name + '-uid', namespace=ns, annotations={'fixture/padding': 'x' * 2048})
        p['metadata']['ownerReferences'][0].update(name=rs['name'], uid=rs['uid'])
        m['metadata'].update(name=name, namespace=ns)
        count = 2 if i < 29 else 1
        p['spec']['containers'] = p['spec']['containers'][:count]
        p['status']['containerStatuses'] = p['status']['containerStatuses'][:count]
        m['containers'] = m['containers'][:count]
        for c in m['containers']:
            c['usage'] = {'cpu': '10m', 'memory': '1Mi'}
        pods.append(p)
        metrics.append(m)
    result['pods']['items'], result['podMetrics']['items'] = pods, metrics
    result['replicasets']['items'], result['jobs']['items'] = replicasets, []
    return result


def verify(output, expected):
    assert output['nodes'] == 8
    for field, value in expected.items():
        actual = (output['cluster'][0].get('cpu') if field == 'node_cpu' else
                  output['cluster'][1].get('cpu') if field == 'container_cpu' else
                  len(output['workload']) if field == 'workloads' else
                  len(output['container']) if field == 'containers' else output[field])
        if isinstance(value, float):
            assert abs(actual - value) < 1e-9, (field, actual, value)
        else:
            assert actual == value, (field, actual, value)
    if expected.get('missing_containers') == 0:
        deployment = next(r for r in output['workload'] if r['id'] == 'test/Deployment/web')
        assert abs(deployment['cpu'] - 0.6) < 1e-9
        assert deployment['memory'] == 192 * 1024 ** 2
        assert output['node'][0]['memory'] == 128 * 1024 ** 2
        assert output['node'][0]['capacity_memory'] == 16 * 1024 ** 3
    assert all('spec' not in r and 'status' not in r for r in output['pod'])
