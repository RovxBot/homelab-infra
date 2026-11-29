#!/usr/bin/env python3
"""Run RBAC tests in a fresh disposable native fixture, using extracted pinned images.

Requires bwrap and the frontend, PostgreSQL and server root filesystems identified
in 2026-11-29-rbac-correction.json. No production connection or credential input.
"""
import argparse
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import socket
import subprocess
import sys
import tempfile
import time
import uuid

ROOT = Path(__file__).resolve().parents[4]
PG_BIN = '/usr/lib/postgresql/17/bin/'


def run_fixture(frontend, postgres, server):
    evidence = json.loads((ROOT / 'infra/zabbix/evidence/2026-11-29-rbac-correction.json').read_text())
    schema = (server / 'usr/share/doc/zabbix-server-postgresql/postgresql/create.sql.gz').read_bytes()
    if hashlib.sha256(schema).hexdigest() != evidence['nativeFixture']['schemaGzipSHA256']:
        raise ValueError('Fixture schema does not match the pinned native version')
    # Never inherit another run's fixture credentials or target.
    env = {k: v for k, v in os.environ.items() if not k.startswith('ZABBIX_NATIVE_FIXTURE_')}
    username = 'Disposable-RBAC-Owner-' + uuid.uuid4().hex
    password = secrets.token_urlsafe(48)

    with tempfile.TemporaryDirectory(prefix='zabbix-native-') as directory:
        work = Path(directory)

        def sandbox(root):
            return ['bwrap', '--ro-bind', str(root), '/', '--proc', '/proc', '--dev', '/dev',
                    '--ro-bind', '/etc/passwd', '/etc/passwd', '--bind', directory, '/tmp', '--']

        def command(argv, *, data=None, child_env=env, include_stderr=False):
            result = subprocess.run(argv, input=data, text=True, capture_output=True,
                                    env=child_env, timeout=60)
            if result.returncode:
                raise RuntimeError('Fixture command failed; subprocess output withheld')
            return result.stdout + (result.stderr if include_stderr else '')

        pg, web = sandbox(postgres), sandbox(frontend)
        database = frontend_process = None
        with (work / 'process.log').open('w') as log:
            try:
                command(pg + [PG_BIN + 'initdb', '-D', '/tmp/data', '-U', 'postgres', '--auth=trust'])
                # Unix socket in the private temporary directory only; no TCP DB listener.
                database = subprocess.Popen(pg + [PG_BIN + 'postgres', '-D', '/tmp/data',
                    '-h', '', '-k', '/tmp', '-c', 'log_min_error_statement=panic'],
                    stdout=log, stderr=log, env=env)
                for _ in range(100):
                    ready = subprocess.run(pg + [PG_BIN + 'pg_isready', '-h', '/tmp', '-U', 'postgres'],
                                           capture_output=True, env=env, timeout=5)
                    if ready.returncode == 0:
                        break
                    if database.poll() is not None:
                        raise RuntimeError('Fixture database failed to start')
                    time.sleep(0.05)
                else:
                    raise RuntimeError('Fixture database readiness timed out')
                command(pg + [PG_BIN + 'createdb', '-h', '/tmp', '-U', 'postgres', 'zabbix'])
                psql = pg + [PG_BIN + 'psql', '-h', '/tmp', '-U', 'postgres', '-d', 'zabbix',
                             '-q', '-v', 'ON_ERROR_STOP=1']
                command(psql, data=gzip.decompress(schema).decode())
                credential_env = env | {'ZABBIX_NATIVE_FIXTURE_PASSWORD': password}
                hashed = command(web + ['/usr/bin/php', '-r',
                    "echo password_hash(getenv('ZABBIX_NATIVE_FIXTURE_PASSWORD'), PASSWORD_BCRYPT);"],
                    child_env=credential_env)
                # These generated values contain no SQL quotes. Replace the seeded
                # administrator before any HTTP server or native login is started.
                if not re.fullmatch(r'\$2[aby]\$[0-9]{2}\$[./A-Za-z0-9]{53}', hashed):
                    raise RuntimeError('Fixture password hashing failed')
                command(psql, data="UPDATE users SET username='" + username + "',passwd='" + hashed
                        + "' WHERE userid=1;\n")
                with socket.socket() as listener:
                    listener.bind(('127.0.0.1', 0))
                    port = listener.getsockname()[1]
                frontend_env = env | {'DB_SERVER_TYPE': 'POSTGRESQL', 'DB_SERVER_HOST': '/tmp',
                    'DB_SERVER_DBNAME': 'zabbix', 'DB_SERVER_USER': 'postgres'}
                frontend_process = subprocess.Popen(web + ['/usr/bin/php', '-S', '127.0.0.1:' + str(port),
                    '-t', '/usr/share/zabbix'], stdout=log, stderr=log, env=frontend_env)
                for _ in range(100):
                    if frontend_process.poll() is not None:
                        raise RuntimeError('Fixture frontend failed to start')
                    with socket.socket() as probe:
                        if probe.connect_ex(('127.0.0.1', port)) == 0:
                            break
                    time.sleep(0.05)
                else:
                    raise RuntimeError('Fixture frontend readiness timed out')
                fixture_env = credential_env | {
                    'ZABBIX_NATIVE_FIXTURE_URL': f'http://127.0.0.1:{port}/api_jsonrpc.php',
                    'ZABBIX_NATIVE_FIXTURE_USERNAME': username, 'ZABBIX_NATIVE_FIXTURE_DISPOSABLE': '1'}
                result = command([sys.executable, '-m', 'unittest', 'discover', '-s',
                    str(ROOT / 'scripts/tests'), '-p', 'test_zabbix*.py'],
                    child_env=fixture_env, include_stderr=True)
                # Report only a sanitized count, including an executed native test.
                if any(value in result for value in (username, password, hashed)):
                    raise RuntimeError('Fixture test output contained credential material')
                summary = re.search(r'\nRan ([0-9]+) tests', result)
                if not summary or '\nOK\n' not in result or 'skipped' in result:
                    raise RuntimeError('Fixture qualification did not execute every test')
                count = int(summary[1])
            finally:
                for process in (frontend_process, database):
                    if process is not None and process.poll() is None:
                        process.terminate()
                        try:
                            process.wait(timeout=10)
                        except subprocess.TimeoutExpired:
                            process.kill()
                            process.wait(timeout=10)
    print(f'Disposable native Zabbix: {count} tests passed; temporary credentials and database removed.')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for component in ('frontend', 'postgres', 'server'):
        parser.add_argument('--' + component + '-root', type=Path, required=True)
    args = parser.parse_args()
    try:
        run_fixture(args.frontend_root.resolve(), args.postgres_root.resolve(), args.server_root.resolve())
    except Exception:
        parser.exit(1, 'Disposable native fixture failed; subprocess details withheld to protect credentials.\n')
