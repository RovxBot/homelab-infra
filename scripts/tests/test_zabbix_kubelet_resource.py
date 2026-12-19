"""Security boundary tests for the inactive direct-kubelet canary."""
import http.server
import importlib.util
from pathlib import Path
import ssl
import subprocess
import tempfile
import threading
import unittest

import yaml


ROOT = Path(__file__).resolve().parents[2]
CANARY = ROOT / 'ops/kubelet-serving-trust/canary'
spec = importlib.util.spec_from_file_location('kubelet_probe', CANARY / 'probe.py')
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)


def payload(now=1000):
    return (f'node_cpu_usage_seconds_total 12 {now * 1000}\n'
            f'node_memory_working_set_bytes 1234 {now * 1000}\n'
            'resource_scrape_error 0\n').encode()


class DirectTransportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.directory = Path(cls.temp.name)
        for name, address in (('valid', '127.0.0.1'), ('wrong-san', '127.0.0.2')):
            subprocess.run([
                'openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes',
                '-days', '1', '-subj', '/CN=Disposable kubelet test',
                '-addext', f'subjectAltName=IP:{address}',
                '-keyout', str(cls.directory / f'{name}.key'),
                '-out', str(cls.directory / f'{name}.crt'),
            ], check=True, capture_output=True)

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def setUp(self):
        self.requests = []
        self.status = 200
        self.body = payload()
        owner = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                owner.requests.append((self.path, self.headers.get('Authorization')))
                self.send_response(owner.status)
                self.send_header('Content-Type', 'text/plain; version=0.0.4')
                self.send_header('Location', 'https://127.0.0.2/credential-sink')
                self.end_headers()
                self.wfile.write(owner.body)

            def log_message(self, *_args):
                pass

        class Server(http.server.ThreadingHTTPServer):
            def handle_error(self, _request, _client_address):
                # Closing an authenticated connection before HTTP is deliberate
                # in the invalid-token test; never dump request diagnostics.
                pass

        self.server = Server(('127.0.0.1', 0), Handler)
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.context.load_cert_chain(self.directory / 'valid.crt', self.directory / 'valid.key')
        self.server.socket = self.context.wrap_socket(self.server.socket, server_side=True)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.token = self.directory / 'token'
        self.token.write_text('fixture.first.jwt')

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()

    def get(self, ca='valid', token=True, path='/metrics/resource'):
        return probe.request('127.0.0.1', self.directory / f'{ca}.crt',
                             self.token if token else None, path,
                             port=self.server.server_address[1])

    def test_trusted_ip_san_and_projected_credential_reopened(self):
        self.assertEqual(self.get()[1], self.body)
        replacement = self.directory / 'replacement'
        replacement.write_text('fixture.rotated.jwt')
        replacement.replace(self.token)
        self.get()
        self.assertEqual([r[1] for r in self.requests],
                         ['Bearer fixture.first.jwt', 'Bearer fixture.rotated.jwt'])

    def test_wrong_ca_rejects_before_credential_read_or_http(self):
        self.token.unlink()
        with self.assertRaises(ssl.SSLCertVerificationError):
            self.get(ca='wrong-san')
        self.assertEqual(self.requests, [])

    def test_wrong_ip_san_rejects_before_http(self):
        self.context.load_cert_chain(self.directory / 'wrong-san.crt', self.directory / 'wrong-san.key')
        with self.assertRaises(ssl.SSLCertVerificationError):
            self.get(ca='wrong-san')
        self.assertEqual(self.requests, [])

    def test_redirect_never_followed_and_auth_status_preserved(self):
        for status in (302, 401, 403):
            self.status = status
            result, body = self.get()
            self.assertEqual(result['httpStatus'], status)
            self.assertIsNone(body)
        self.assertEqual(len(self.requests), 3)

    def test_anonymous_sends_no_authorization(self):
        self.status = 401
        self.get(token=False)
        self.assertEqual(self.requests, [('/metrics/resource', None)])

    def test_bounded_response(self):
        self.body = b'x' * (probe.LIMIT + 1)
        with self.assertRaises(ValueError):
            self.get()

    def test_token_header_injection_and_arbitrary_paths_rejected(self):
        self.token.write_text('token\nInjected: value')
        with self.assertRaises(ValueError):
            self.get()
        with self.assertRaises(ValueError):
            self.get(path='/api/v1/nodes/metal5/proxy/metrics/resource')
        self.assertEqual(self.requests, [])


class SourceAndManifestTests(unittest.TestCase):
    def test_required_node_source_metrics_and_freshness(self):
        self.assertEqual(probe.summarise(payload(), now=1000)['series'], 3)
        invalid = [payload(800), payload(1100), payload() + payload(),
                   payload().replace(b'resource_scrape_error 0', b'resource_scrape_error 1'),
                   payload().replace(b'12 1000000', b'NaN 1000000'),
                   payload().replace(b'12 1000000', b'-1 1000000'),
                   payload().replace(b'12 1000000', b'12'), b'']
        for body in invalid:
            with self.subTest(body=body), self.assertRaises(ValueError):
                probe.summarise(body, now=1000)

    def test_single_node_grant_and_dedicated_projected_token(self):
        access = list(yaml.safe_load_all((CANARY / 'access.yaml').read_text()))
        sa, role, binding = access
        self.assertFalse(sa['automountServiceAccountToken'])
        self.assertEqual(role['rules'], [{'apiGroups': [''], 'resources': ['nodes/metrics'],
                                         'resourceNames': ['metal5'], 'verbs': ['get']}])
        self.assertEqual(binding['subjects'], [{'kind': 'ServiceAccount',
            'name': sa['metadata']['name'], 'namespace': sa['metadata']['namespace']}])
        self.assertEqual(binding['roleRef'], {'apiGroup': 'rbac.authorization.k8s.io',
            'kind': 'ClusterRole', 'name': role['metadata']['name']})
        job = yaml.safe_load((CANARY / 'job.yaml').read_text())
        self.assertEqual(job['metadata']['namespace'], sa['metadata']['namespace'])
        self.assertTrue(job['spec']['suspend'])
        pod = job['spec']['template']['spec']
        self.assertFalse(pod['automountServiceAccountToken'])
        self.assertEqual(pod['serviceAccountName'], sa['metadata']['name'])
        self.assertEqual(pod['nodeSelector']['kubernetes.io/hostname'], 'metal5')
        self.assertEqual(pod['containers'][0]['env'], [{'name': 'NODE_IP', 'valueFrom': {
            'fieldRef': {'fieldPath': 'status.hostIP'}}}])
        sources = pod['volumes'][0]['projected']['sources']
        self.assertEqual(sources, [
            {'serviceAccountToken': {'path': 'token', 'expirationSeconds': 3600}},
            {'configMap': {'name': 'kube-root-ca.crt', 'items': [{'key': 'ca.crt', 'path': 'ca.crt'}]}},
        ])
        self.assertFalse(any(v.get('secret') for v in pod['volumes']))


if __name__ == '__main__':
    unittest.main()
