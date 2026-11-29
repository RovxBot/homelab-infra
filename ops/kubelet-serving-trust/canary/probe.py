#!/usr/bin/env python3
"""Bounded direct kubelet qualification; no cluster writes or raw metric output.

Run only after certificate and canary approval. Does not approve CSRs, discover
targets, follow redirects, consult proxy settings, or offer a TLS bypass.
This verifies transport/authentication and sample shape, not collector accuracy.
"""
import collections
import hashlib
import http.client
import ipaddress
import json
import math
import os
from pathlib import Path
import re
import ssl
import time


LIMIT = 2 * 1024 * 1024
PATHS = ('/metrics/resource', '/pods', '/stats/summary')
SAMPLE = re.compile(r'([a-zA-Z_:][a-zA-Z0-9_:]*)(\{.*\})?\s+'
                    r'([^\s]+)(?:\s+([0-9]+))?')


def request(address, ca_file, token_file, path='/metrics/resource', *, port=10250):
    """Read the projected symlink afresh, only after authenticated TLS connects."""
    ipaddress.ip_address(address)
    if path not in PATHS:
        raise ValueError('Unqualified endpoint')
    context = ssl.create_default_context(cafile=str(ca_file))
    connection = http.client.HTTPSConnection(address, port, timeout=5, context=context)
    try:
        connection.connect()  # CA + IP SAN validation before reading/sending token
        fingerprint = hashlib.sha256(connection.sock.getpeercert(binary_form=True)).hexdigest()
        headers = {'Accept': 'text/plain', 'Accept-Encoding': 'identity'}
        if token_file is not None:
            with Path(token_file).open() as credential:
                token = credential.read(8193).strip()
            if len(token) > 8192 or not re.fullmatch(r'[A-Za-z0-9_.-]+', token):
                raise ValueError('Credential format')
            headers['Authorization'] = 'Bearer ' + token
        connection.request('GET', path, headers=headers)
        response = connection.getresponse()
        if response.status != 200:
            return {'httpStatus': response.status, 'peerSHA256': fingerprint}, None
        if response.getheader('Content-Encoding', 'identity') != 'identity':
            raise ValueError('Unexpected response encoding')
        if response.getheader('Content-Type', '').split(';')[0].strip() != 'text/plain':
            raise ValueError('Unexpected response type')
        payload = response.read(LIMIT + 1)
        if len(payload) > LIMIT:
            raise ValueError('Response exceeds qualification bound')
        return {'httpStatus': 200, 'peerSHA256': fingerprint, 'bytes': len(payload)}, payload
    finally:
        connection.close()


def summarise(payload, *, now=None):
    """Count series without emitting names, namespaces, labels, or sample values."""
    now = time.time() if now is None else now
    counts = collections.Counter()
    seen = set()
    for line in payload.decode('utf-8').splitlines():
        if not line or line.startswith('#'):
            continue
        match = SAMPLE.fullmatch(line)
        if match is None:
            raise ValueError('Malformed sample')
        name, labels, value, timestamp = match.groups()
        identity = (name, labels)
        if identity in seen:
            raise ValueError('Duplicate series')
        seen.add(identity)
        number = float(value)
        if not math.isfinite(number) or number < 0:
            raise ValueError('Invalid sample')
        if timestamp is not None and not -15 <= now - int(timestamp) / 1000 <= 120:
            raise ValueError('Stale or future sample')
        if name in ('node_cpu_usage_seconds_total', 'node_memory_working_set_bytes'):
            if labels is not None or timestamp is None:
                raise ValueError('Invalid node sample')
        if name == 'resource_scrape_error' and (number != 0 or labels is not None):
            raise ValueError('Source scrape failure')
        counts[name] += 1
    for name in ('node_cpu_usage_seconds_total', 'node_memory_working_set_bytes',
                 'resource_scrape_error'):
        if counts[name] != 1:
            raise ValueError('Required source metric missing')
    return {'series': sum(counts.values()), 'familyCount': len(counts),
            'nodeCPUSeries': counts['node_cpu_usage_seconds_total'],
            'podCPUSeries': counts['pod_cpu_usage_seconds_total'],
            'containerCPUSeries': counts['container_cpu_usage_seconds_total']}


def main():
    address = os.environ['NODE_IP']
    ca = Path('/credential/ca.crt')
    token = Path('/credential/token')
    started = time.monotonic()
    cpu = time.process_time()
    positive, payload = request(address, ca, token)
    if payload is None:
        raise ValueError('Authenticated metrics request failed')
    result = {'status': 'verified', 'scope': 'one direct read; no rate/rotation acceptance',
              'transport': positive, 'samples': summarise(payload)}
    negative = {}
    for path in ('/pods', '/stats/summary'):
        response, _ = request(address, ca, token, path)
        negative[path] = response['httpStatus']
        if response['httpStatus'] != 403:
            raise ValueError('Negative authorization control failed')
    anonymous, _ = request(address, ca, None)
    if anonymous['httpStatus'] != 401:
        raise ValueError('Anonymous authentication control failed')
    result.update(negative=negative, anonymousHTTPStatus=anonymous['httpStatus'],
                  wallSeconds=round(time.monotonic() - started, 4),
                  cpuSeconds=round(time.process_time() - cpu, 4))
    print(json.dumps(result, sort_keys=True))


if __name__ == '__main__':
    try:
        main()
    except Exception:
        # No exception detail, request URLs, bearer headers, or body in logs.
        print(json.dumps({'status': 'failed', 'reason': 'TLS/auth/source qualification gate'}))
        raise SystemExit(1) from None
