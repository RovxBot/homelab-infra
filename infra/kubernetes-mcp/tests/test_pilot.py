import asyncio
import base64
import hashlib
import json
import re
import socket
import ssl
import time
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import parse_qs, urlsplit

import httpx2 as httpx
import jwt
import pytest
import uvicorn
import yaml
from authlib.integrations.base_client.errors import OAuthError
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from fastmcp.server.auth.jwt_issuer import JWTIssuer
from key_value.aio.stores.memory import MemoryStore

import diagnostics
from diagnostics import Diagnostics, LogQuery
from pilot import (
    AUTH_METADATA, CLOUDFLARE_CALLBACK, FIXTURE_NAMESPACE, MCP_PATH, PILOT_RESOURCES,
    OAUTH_PORT, PILOT_PATH, PRIVATE_PATHS, PRIVATE_PORT, PUBLIC_HOST, PUBLIC_PATHS, RESOURCE_METADATA,
    SCOPE, PilotHosts, PilotOAuth, make_pilot_app, make_portal_app,
)
from pilot_tls import PilotTLS
from portal_operations import PortalOperations
from server import CHATGPT_CALLBACK, PUBLIC_BASE, StrictAzureJWTVerifier

PRIVATE_HOST = 'pilot.example.invalid'
PILOT_ISSUER = f'https://{PUBLIC_HOST}{PILOT_PATH}'
CLIENT_ID = 'test-cloudflare-client'
CLIENT_SECRET = 'test-only-cloudflare-client-secret-fixture'
OWNER = '00000000-0000-0000-0000-000000000003'
TENANT = '00000000-0000-0000-0000-000000000002'
ENTRA_CLIENT = '00000000-0000-0000-0000-000000000001'
ENTRA_ISSUER = f'https://login.microsoftonline.com/{TENANT}/v2.0'
VERIFIER = 'a' * 43
TOKEN_ENDPOINT = PILOT_ISSUER + '/token'
FIXTURE_POD = 'fixture-web-544596b956-h9sd6'
FIXTURE_DEPLOYMENT = 'fixture-web'


def challenge(verifier):
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip('=')


@pytest.fixture
def auth():
    return new_pilot_auth()


def new_pilot_auth(**kwargs):
    return PilotOAuth(
        private_host=PRIVATE_HOST, cloudflare_id=CLIENT_ID, cloudflare_secret=CLIENT_SECRET, owner_id=OWNER,
        tenant_id=TENANT, client_id=ENTRA_CLIENT, client_secret='test-only-entra-secret',
        jwt_signing_key='test-only-signing-key-for-pilot', client_storage=MemoryStore(), **kwargs,
    )


@pytest.fixture
def backend(tmp_path, monkeypatch):
    token = tmp_path / 'service-token'
    token.write_text('fixture-backend-identity')
    monkeypatch.setattr(diagnostics, 'TOKEN', token)
    paths = []

    def metadata(name):
        return {'name': name, 'namespace': FIXTURE_NAMESPACE, 'annotations': {'fixture': 'omit-annotation'}}

    container = {'name': 'web', 'image': 'example.invalid/fixture:1',
                 'env': [{'name': 'SYNTHETIC', 'value': 'omit-environment'}],
                 'readinessProbe': {'httpGet': {'path': '/ready', 'port': 8080}}}
    pod = {'kind': 'Pod', 'metadata': metadata(FIXTURE_POD), 'spec': {'containers': [container]},
           'status': {'phase': 'Running', 'containerStatuses': [{'name': 'web', 'ready': True, 'restartCount': 1}]}}
    deployment = {'kind': 'Deployment', 'metadata': metadata(FIXTURE_DEPLOYMENT),
                  'spec': {'replicas': 2, 'template': {'spec': {'containers': [container]}}},
                  'status': {'readyReplicas': 1, 'availableReplicas': 1,
                             'conditions': [{'type': 'Available', 'status': 'False', 'reason': 'MinimumReplicasUnavailable'}]}}
    now = datetime.now(timezone.utc)

    def event(name, age):
        return {'kind': 'Event', 'metadata': metadata(name), 'type': 'Warning', 'reason': 'Unhealthy',
                'message': 'Synthetic readiness probe failure', 'lastTimestamp': (now - timedelta(seconds=age)).isoformat(),
                'involvedObject': {'kind': 'Pod', 'name': FIXTURE_POD, 'namespace': FIXTURE_NAMESPACE,
                                   'uid': 'omit-object-uid'}}

    pods = f'/api/v1/namespaces/{FIXTURE_NAMESPACE}/pods'
    deployments = f'/apis/apps/v1/namespaces/{FIXTURE_NAMESPACE}/deployments'
    events = f'/api/v1/namespaces/{FIXTURE_NAMESPACE}/events'
    responses = {pods: {'items': [pod]}, f'{pods}/{FIXTURE_POD}': pod,
                 deployments: {'items': [deployment]}, f'{deployments}/{FIXTURE_DEPLOYMENT}': deployment,
                 events: {'items': [event('fixture-earlier', 45), event('fixture-expired', 300), event('fixture-recent', 5)]}}

    def serve(request):
        assert request.method == 'GET'
        assert request.headers['authorization'] == 'Bearer fixture-backend-identity'
        if request.url.path == events:
            assert request.url.params['fieldSelector'] == f'type=Warning,involvedObject.kind=Pod,involvedObject.name={FIXTURE_POD}'
        paths.append(request.url.path)
        if request.url.path == events:
            assert request.url.params['fieldSelector'] == f'type=Warning,involvedObject.kind=Pod,involvedObject.name={FIXTURE_POD}'
        return httpx.Response(200, json=responses[request.url.path])

    client = httpx.AsyncClient(base_url='https://kubernetes.default.svc', transport=httpx.MockTransport(serve))
    return client, paths


@pytest.fixture
def app(auth, backend):
    return make_pilot_app(auth, backend[0])


@pytest.fixture
def browser(app):
    return httpx.AsyncClient(transport=pilot_transport(app), base_url=PILOT_ISSUER)


def pilot_transport(app):
    async def connect(scope, receive, send):
        host, _ = scope['server']
        port = PRIVATE_PORT if host == PRIVATE_HOST else OAUTH_PORT
        await app({**scope, 'server': (host, port)}, receive, send)

    return httpx.ASGITransport(connect)


def authorize_params(auth):
    return {'client_id': CLIENT_ID, 'redirect_uri': CLOUDFLARE_CALLBACK, 'response_type': 'code',
            'code_challenge_method': 'S256', 'code_challenge': challenge(VERIFIER), 'state': 'fixture-state',
            'resource': auth.resource, 'scope': 'diagnostics.read'}


async def begin_login(browser, auth):
    authorized = await browser.get(PILOT_ISSUER + '/authorize', params=authorize_params(auth))
    consent = await browser.get(authorized.headers['location'])
    fields = dict(re.findall(r'name="(txn_id|csrf_token)" value="([^"]+)"', consent.text))
    assert fields.keys() == {'txn_id', 'csrf_token'}
    approved = await browser.post(PILOT_ISSUER + '/consent', data={**fields, 'action': 'approve'})
    upstream_url = urlsplit(approved.headers['location'])
    upstream = parse_qs(upstream_url.query)
    assert upstream_url.hostname == 'login.microsoftonline.com'
    assert upstream['redirect_uri'] == [PILOT_ISSUER + '/auth/callback']
    assert upstream['code_challenge_method'] == ['S256']
    assert upstream['code_challenge'] != [challenge(VERIFIER)]
    assert 'resource' not in upstream
    return upstream


@pytest.fixture
def entra(auth, monkeypatch):
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public_key = private_key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode()
    auth._token_validator = StrictAzureJWTVerifier(
        public_key=public_key, issuer=ENTRA_ISSUER, audience=ENTRA_CLIENT,
        algorithm='RS256', required_scopes=['diagnostics.read'],
    )

    def response(*, refresh_token='fixture-refresh', **overrides):
        claims = {'iss': ENTRA_ISSUER, 'aud': ENTRA_CLIENT, 'tid': TENANT, 'oid': OWNER, 'sub': OWNER,
                  'exp': int(time.time()) + 600, 'scp': SCOPE, 'roles': ['Diagnostics.Reader']}
        return {'access_token': jwt.encode({**claims, **overrides}, private_key, algorithm='RS256'),
                'expires_in': 600, 'token_type': 'Bearer', 'scope': SCOPE, 'refresh_token': refresh_token}

    fetch_token = AsyncMock(return_value=response())
    refresh_token = AsyncMock(return_value=response(refresh_token='fixture-refresh-rotated'))

    @asynccontextmanager
    async def upstream_client():
        yield SimpleNamespace(fetch_token=fetch_token, refresh_token=refresh_token)

    monkeypatch.setattr(auth, '_upstream_oauth_client', upstream_client)
    return SimpleNamespace(fetch_token=fetch_token, refresh_token=refresh_token, response=response)


async def get_grant(browser, auth, fetch_token, app):
    upstream = await begin_login(browser, auth)
    callback = PILOT_ISSUER + '/auth/callback'
    params = {'code': 'fixture-entra-code', 'state': upstream['state'][0]}
    async with httpx.AsyncClient(transport=pilot_transport(app)) as unrelated_browser:
        assert (await unrelated_browser.get(callback, params=params)).status_code == 403
    fetch_token.assert_not_awaited()
    response = await browser.get(callback, params=params)
    assert response.status_code == 302
    fetch_token.assert_awaited_once()
    assert challenge(fetch_token.call_args.kwargs['code_verifier']) == upstream['code_challenge'][0]
    location = response.headers['location']
    assert location.split('?', 1)[0] == CLOUDFLARE_CALLBACK
    redirect = parse_qs(urlsplit(location).query)
    assert redirect['iss'] == [PILOT_ISSUER]
    assert redirect['state'] == ['fixture-state']
    return {'grant_type': 'authorization_code', 'code': redirect['code'][0], 'client_id': CLIENT_ID,
            'client_secret': CLIENT_SECRET, 'code_verifier': VERIFIER, 'redirect_uri': CLOUDFLARE_CALLBACK,
            'resource': auth.resource}


async def issue_tokens(browser, auth, entra, app):
    grant = await get_grant(browser, auth, entra.fetch_token, app)
    response = await browser.post(TOKEN_ENDPOINT, data=grant)
    assert response.status_code == 200, response.text
    return response.json()


def refresh_grant(auth, tokens):
    return {'grant_type': 'refresh_token', 'client_id': CLIENT_ID, 'client_secret': CLIENT_SECRET,
            'refresh_token': tokens['refresh_token'], 'resource': auth.resource}


async def mcp_call(browser, auth, bearer, method, params=None):
    return await browser.post(auth.resource, headers={
        'Authorization': f'Bearer {bearer}', 'Accept': 'application/json, text/event-stream',
    }, json={'jsonrpc': '2.0', 'id': 1, 'method': method, 'params': params or {}})


@pytest.mark.asyncio
async def test_owner_portal_clusters_reads_and_fixed_annotation_patches(auth, entra, tmp_path, monkeypatch):
    token_file = tmp_path / 'api-token'
    token_file.write_text('fixture-api-token')
    monkeypatch.setattr(diagnostics, 'TOKEN', token_file)
    requests = []

    def serve(request):
        assert request.headers['authorization'] == 'Bearer fixture-api-token'
        requests.append(request)
        if request.method == 'GET':
            return httpx.Response(200, json={'items': []})
        return httpx.Response(200, json={'private': 'do not return'})

    api = httpx.AsyncClient(base_url='https://kubernetes.default.svc', transport=httpx.MockTransport(serve))
    access = Diagnostics(allowed_namespaces={'*'}, client=api)
    app = make_portal_app(auth, access, operations=PortalOperations(access))
    async with httpx.AsyncClient(transport=pilot_transport(app)) as browser:
        token = (await issue_tokens(browser, auth, entra, app))['access_token']
        async with app.app.app.router.lifespan_context(app.app.app):
            assert (await mcp_call(browser, auth, 'invalid', 'tools/list')).status_code == 401
            response = await mcp_call(browser, auth, token, 'tools/list')
            assert {tool['name'] for tool in response.json()['result']['tools']} == {
                'list_resources', 'inspect_resource', 'get_pod_logs', 'get_events', 'diagnostic_capabilities',
                'reconcile_flux', 'restart_workload',
            }

            async def call(tool, **arguments):
                response = await mcp_call(browser, auth, token, 'tools/call', {'name': tool, 'arguments': arguments})
                assert response.status_code == 200
                return response.json().get('result', {})

            assert not (await call('list_resources', resource='pods')).get('isError')
            assert requests[-1].url.path == '/api/v1/pods'
            flux = await call('reconcile_flux', resource='kustomizations', name='fixture-flux')
            assert flux['structuredContent']['status'] == 'dry_run_accepted'
            assert 'private' not in json.dumps(flux)
            req = requests[-1]
            assert req.url.path == '/apis/kustomize.toolkit.fluxcd.io/v1/namespaces/flux-system/kustomizations/fixture-flux'
            assert req.url.params['dryRun'] == 'All'
            assert json.loads(req.content) == {'metadata': {'annotations': {
                'reconcile.fluxcd.io/requestedAt': flux['structuredContent']['requested_at'],
            }}}

            restart = await call('restart_workload', namespace='homepage', name='homepage', dry_run=False)
            assert restart['structuredContent']['status'] == 'requested'
            req = requests[-1]
            assert (req.method, req.url.path) == ('PATCH', '/apis/apps/v1/namespaces/homepage/deployments/homepage')
            assert 'dryRun' not in req.url.params
            assert json.loads(req.content) == {'spec': {'template': {'metadata': {'annotations': {
                'kubectl.kubernetes.io/restartedAt': restart['structuredContent']['requested_at'],
            }}}}}
            for tool, args in (
                ('reconcile_flux', {'resource': 'secrets', 'name': 'fixture'}),
                ('reconcile_flux', {'resource': 'gitrepositories', 'name': '../../fixture'}),
                ('restart_workload', {'namespace': 'kube-system', 'name': 'homepage'}),
            ):
                assert (await call(tool, **args)).get('isError')
            assert len(requests) == 3


@pytest.mark.asyncio
async def test_pilot_discovery_and_host_boundaries(auth, browser):
    async with browser:
        metadata = (await browser.get(f'https://{PUBLIC_HOST}{AUTH_METADATA}')).json()
        assert metadata['issuer'] == PILOT_ISSUER
        assert metadata['authorization_endpoint'] == PILOT_ISSUER + '/authorize'
        assert metadata['token_endpoint'] == PILOT_ISSUER + '/token'
        assert metadata['code_challenge_methods_supported'] == ['S256']
        assert metadata['token_endpoint_auth_methods_supported'] == ['client_secret_post']
        assert metadata['authorization_response_iss_parameter_supported'] is True
        assert 'registration_endpoint' not in metadata
        assert 'revocation_endpoint' not in metadata
        resource_metadata = f'https://{PRIVATE_HOST}{RESOURCE_METADATA}'
        resource = (await browser.get(resource_metadata)).json()
        assert resource['resource'] == auth.resource
        assert resource['authorization_servers'] == [PILOT_ISSUER]
        for method in ('GET', 'HEAD', 'POST'):
            response = await browser.request(method, auth.resource)
            assert response.status_code == 401
            assert f'resource_metadata="{resource_metadata}"' in response.headers['www-authenticate']

        for url in (PILOT_ISSUER + '/mcp', auth.resource + '/', f'https://{PUBLIC_HOST}{RESOURCE_METADATA}',
                    f'https://{PRIVATE_HOST}{AUTH_METADATA}', f'https://{PRIVATE_HOST}{PILOT_PATH}/token',
                    f'https://{PRIVATE_HOST}{PILOT_PATH}/%6dcp',
                    f'https://unexpected.example.invalid{MCP_PATH}'):
            assert (await browser.get(url, headers={'X-Forwarded-Host': PRIVATE_HOST})).status_code == 404
        assert (await browser.post(PILOT_ISSUER + '/register', json=authorize_params(auth))).status_code == 404


@pytest.mark.asyncio
async def test_pilot_has_a_dedicated_public_issuer(backend):
    public_host = 'oauth.example.invalid'
    auth = new_pilot_auth(public_host=public_host)
    issuer = f'https://{public_host}{PILOT_PATH}'
    async with httpx.AsyncClient(transport=pilot_transport(make_pilot_app(auth, backend[0]))) as client:
        metadata = (await client.get(f'https://{public_host}{AUTH_METADATA}')).json()
        assert metadata['issuer'] == issuer
        assert metadata['authorization_endpoint'] == issuer + '/authorize'
        assert metadata['token_endpoint'] == issuer + '/token'
        resource = (await client.get(f'https://{PRIVATE_HOST}{RESOURCE_METADATA}')).json()
        assert resource['authorization_servers'] == [issuer]
        for url in (f'https://{PUBLIC_HOST}{AUTH_METADATA}', f'https://{public_host}{MCP_PATH}',
                    f'https://{PRIVATE_HOST}{AUTH_METADATA}'):
            assert (await client.get(url)).status_code == 404


@pytest.mark.parametrize('public_host', [PRIVATE_HOST, 'oauth.example.invalid/path', '*.example.invalid', '127.0.0.1'])
def test_pilot_rejects_invalid_public_hostnames(public_host):
    with pytest.raises(ValueError, match='Distinct exact public and private DNS hostnames'):
        new_pilot_auth(public_host=public_host)


@pytest.mark.asyncio
async def test_pilot_rejects_inexact_callbacks_resources_and_pkce(auth, browser):
    params = authorize_params(auth)
    async with browser:
        for changes in (
            {'redirect_uri': CHATGPT_CALLBACK}, {'redirect_uri': CLOUDFLARE_CALLBACK + '/'},
            {'redirect_uri': CLOUDFLARE_CALLBACK + '?extra=1'},
            {'redirect_uri': CLOUDFLARE_CALLBACK.replace('https:', 'http:')},
            {'redirect_uri': 'https://pilot.example.invalid/servers-callback'},
            {'resource': PUBLIC_BASE + '/mcp'}, {'resource': auth.resource + '?extra=1'},
            {'resource': [auth.resource, PUBLIC_BASE + '/mcp']},
            {'code_challenge_method': 'plain'}, {'code_challenge': 'too-short'},
        ):
            assert (await browser.get(PILOT_ISSUER + '/authorize', params={**params, **changes})).status_code == 400
        for missing in ('redirect_uri', 'code_challenge_method', 'code_challenge'):
            assert (await browser.get(PILOT_ISSUER + '/authorize', params={
                key: value for key, value in params.items() if key != missing
            })).status_code == 400
        assert (await browser.get(PILOT_ISSUER + '/authorize',
                                  params={**params, 'client_id': ENTRA_CLIENT})).status_code == 400


@pytest.mark.asyncio
@pytest.mark.parametrize('changes', [
    {'oid': 'unassigned-user'}, {'roles': []}, {'roles': 'Diagnostics.Reader'}, {'aud': 'legacy-app'},
    {'iss': 'https://unexpected.example.invalid'}, {'tid': 'different-tenant'}, {'scp': 'different-scope'},
])
async def test_pilot_rejects_wrong_entra_identity_before_issuing_tokens(app, auth, browser, entra, changes):
    entra.fetch_token.return_value = entra.response(**changes)
    async with browser:
        grant = await get_grant(browser, auth, entra.fetch_token, app)
        response = await browser.post(TOKEN_ENDPOINT, data=grant)
        assert response.status_code == 400
        assert response.json() == {'error': 'invalid_grant', 'error_description': 'Upstream diagnostics identity was denied'}


@pytest.mark.asyncio
async def test_pilot_grant_and_tool_calls(app, auth, browser, backend, entra):
    async with browser:
        grant = await get_grant(browser, auth, entra.fetch_token, app)
        for changes, error in (
            ({'client_secret': 'wrong-secret'}, 'invalid_client'),
            ({'client_secret': ''}, 'invalid_client'),
            ({'code_verifier': 'b' * 43}, 'invalid_grant'),
            ({'redirect_uri': CLOUDFLARE_CALLBACK + '/'}, 'invalid_request'),
            ({'resource': PUBLIC_BASE + '/mcp'}, 'invalid_target'),
            ({'resource': [auth.resource, auth.resource]}, 'invalid_target'),
        ):
            response = await browser.post(TOKEN_ENDPOINT, data={**grant, **changes})
            assert response.status_code in (400, 401)
            assert response.json()['error'] == error

        # Omitted resource indicators still bind the token to the single configured resource.
        exchange = {key: value for key, value in grant.items() if key != 'resource'}
        responses = await asyncio.gather(*(browser.post(TOKEN_ENDPOINT, data=exchange) for _ in range(2)))
        issued, duplicate = sorted(responses, key=lambda response: response.status_code)
        assert issued.status_code == 200, issued.text
        assert duplicate.json()['error'] == 'invalid_grant'
        token = issued.json()['access_token']
        claims = auth.jwt_issuer.verify_token(token)
        assert claims['aud'] == auth.resource
        assert claims['iss'] == PILOT_ISSUER
        assert (await browser.post(TOKEN_ENDPOINT, data=grant)).json()['error'] == 'invalid_grant'
        refresh = await browser.post(TOKEN_ENDPOINT, data={**refresh_grant(auth, issued.json()),
                                                           'resource': PUBLIC_BASE + '/mcp'})
        assert (refresh.status_code, refresh.json()['error']) == (400, 'invalid_target')
        entra.refresh_token.assert_not_awaited()

        async def call(method, params=None, bearer=token):
            return await mcp_call(browser, auth, bearer, method, params)

        async with app.app.app.router.lifespan_context(app.app.app):
            for issuer, audience in [(PUBLIC_BASE, auth.resource), (PILOT_ISSUER, PUBLIC_BASE + '/mcp')]:
                other_token = JWTIssuer(issuer, audience, auth.jwt_issuer._signing_key).issue_access_token(
                    CLIENT_ID, ['diagnostics.read'], claims['jti'],
                )
                assert (await call('tools/list', bearer=other_token)).status_code == 401
            assert (await call('tools/list', bearer=issued.json()['refresh_token'])).status_code == 401
            assert (await call('initialize', {'protocolVersion': '2025-06-18', 'capabilities': {},
                                                 'clientInfo': {'name': 'fixture', 'version': '1'}})).status_code == 200
            tools = (await call('tools/list')).json()['result']['tools']
            assert {tool['name'] for tool in tools} == {
                'diagnostic_capabilities', 'list_resources', 'inspect_resource', 'get_events',
            }
            for name, args in (
                ('get_pod_logs', {'namespace': FIXTURE_NAMESPACE, 'pod': 'fixture', 'container': 'app'}),
                ('list_resources', {'resource': 'pods'}),
                ('list_resources', {'resource': 'pods', 'namespace': 'outside-pilot'}),
                ('list_resources', {'resource': 'secrets', 'namespace': FIXTURE_NAMESPACE}),
                ('list_resources', {'resource': 'nodes'}),
                ('list_resources', {'resource': 'longhorn_volumes', 'namespace': FIXTURE_NAMESPACE}),
                ('get_events', {'namespace': 'outside-pilot'}),
            ):
                denied = (await call('tools/call', {'name': name, 'arguments': args})).json()
                assert denied['result']['isError'], denied
            assert backend[1] == []
            with pytest.raises(PermissionError, match='logs are disabled'):
                await diagnostics.Diagnostics(allowed_namespaces={FIXTURE_NAMESPACE},
                    allow_logs=False, client=backend[0]).logs(
                    LogQuery(namespace=FIXTURE_NAMESPACE, pod='fixture', container='app'))
            assert backend[1] == []


@pytest.mark.asyncio
async def test_pilot_refresh_rotates_grants_and_retains_valid_access(app, auth, browser, entra, monkeypatch):
    async with browser, app.app.app.router.lifespan_context(app.app.app):
        original = await issue_tokens(browser, auth, entra, app)
        grant = refresh_grant(auth, original)
        for changes, error in (({'client_secret': 'wrong-secret'}, 'invalid_client'),
                               ({'scope': 'diagnostics.write'}, 'invalid_scope')):
            response = await browser.post(TOKEN_ENDPOINT, data={**grant, **changes})
            assert response.status_code in (400, 401)
            assert response.json()['error'] == error
        entra.refresh_token.assert_not_awaited()

        refresh_started = asyncio.Event()
        replay_loaded = asyncio.Event()
        load_refresh_token = auth.load_refresh_token

        async def upstream_refresh(**kwargs):
            refresh_started.set()
            await asyncio.wait_for(replay_loaded.wait(), timeout=5)
            return entra.refresh_token.return_value

        async def load_overlapping_grant(client, token):
            stored = await load_refresh_token(client, token)
            if refresh_started.is_set():
                replay_loaded.set()
            return stored

        monkeypatch.setattr(auth, 'load_refresh_token', load_overlapping_grant)
        entra.refresh_token.side_effect = upstream_refresh
        first = asyncio.create_task(browser.post(TOKEN_ENDPOINT, data=grant))
        await asyncio.wait_for(refresh_started.wait(), timeout=5)
        responses = await asyncio.gather(first, browser.post(TOKEN_ENDPOINT, data=grant))
        accepted, replay = sorted(responses, key=lambda response: response.status_code)
        assert accepted.status_code == 200, accepted.text
        assert (replay.status_code, replay.json()['error']) == (400, 'invalid_grant')
        entra.refresh_token.assert_awaited_once()
        upstream = entra.refresh_token.call_args.kwargs
        assert upstream['url'] == f'https://login.microsoftonline.com/{TENANT}/oauth2/v2.0/token'
        assert upstream['refresh_token'] == 'fixture-refresh'
        assert set(upstream['scope'].split()) == {f'api://{ENTRA_CLIENT}/{SCOPE}', 'openid', 'profile', 'offline_access'}
        assert 'resource' not in upstream

        rotated = accepted.json()
        assert rotated['scope'] == SCOPE
        assert rotated['expires_in'] == 900
        assert rotated['access_token'] != original['access_token']
        assert rotated['refresh_token'] != original['refresh_token']
        claims = auth.jwt_issuer.verify_token(rotated['access_token'])
        assert (claims['aud'], claims['iss']) == (auth.resource, PILOT_ISSUER)
        for tokens in (original, rotated):
            assert (await mcp_call(browser, auth, tokens['access_token'], 'tools/list')).status_code == 200
            assert (await mcp_call(browser, auth, tokens['refresh_token'], 'tools/list')).status_code == 401

        next_grant = refresh_grant(auth, rotated)
        del next_grant['resource']  # Cloudflare may omit RFC 8707 resource indicators.
        refreshed = await browser.post(TOKEN_ENDPOINT, data=next_grant)
        assert refreshed.status_code == 200, refreshed.text
        assert entra.refresh_token.call_args.kwargs['refresh_token'] == 'fixture-refresh-rotated'
        assert auth.jwt_issuer.verify_token(refreshed.json()['access_token'])['aud'] == auth.resource


@pytest.fixture
def pilot_sockets():
    with socket.create_server(('127.0.0.1', 0)) as private, socket.create_server(('127.0.0.1', 0)) as oauth:
        yield private, oauth


@pytest.mark.asyncio
async def test_projected_tls_rotation_preserves_grants(app, auth, browser, entra, tmp_path, caplog, pilot_sockets):
    key_a = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    key_b = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now = datetime.now(timezone.utc)

    def certificate(key, hostname, serial):
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, hostname)])
        return (x509.CertificateBuilder().subject_name(name).issuer_name(name)
                .public_key(key.public_key()).serial_number(serial)
                .not_valid_before(now - timedelta(minutes=1)).not_valid_after(now + timedelta(days=1))
                .add_extension(x509.SubjectAlternativeName([x509.DNSName(hostname)]), critical=False)
                .sign(key, hashes.SHA256()).public_bytes(serialization.Encoding.PEM))

    first = certificate(key_a, PRIVATE_HOST, 1)
    second = certificate(key_b, PRIVATE_HOST, 2)
    wrong_san = certificate(key_b, 'unexpected.example.invalid', 3)

    def project(name, cert, key):
        generation = tmp_path / name
        generation.mkdir()
        (generation / 'tls.crt').write_bytes(cert)
        (generation / 'tls.key').write_bytes(key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
        replacement = tmp_path / '..data_tmp'
        replacement.symlink_to(generation.name)
        replacement.replace(tmp_path / '..data')

    project('..first', first, key_a)
    tls = PilotTLS(tmp_path, PRIVATE_HOST)
    port, oauth_port = (listener.getsockname()[1] for listener in pilot_sockets)
    network_app = PilotHosts(app.app, PRIVATE_HOST, PUBLIC_HOST, port, oauth_port)
    server = uvicorn.Server(uvicorn.Config(
        network_app, log_level='warning', proxy_headers=False,
        ssl_context_factory=lambda config, default: tls.listener,
    ))
    serving = asyncio.create_task(server.serve(sockets=list(pilot_sockets)))
    watching = asyncio.create_task(tls.watch(interval=0.02))

    async def wait_for(condition):
        async with asyncio.timeout(5):
            while not condition():
                await asyncio.sleep(0.02)

    try:
        await wait_for(lambda: server.started)
        trust = ssl.create_default_context(cadata=(first + second).decode())

        async def connection(hostname):
            return await asyncio.open_connection('127.0.0.1', port, ssl=trust, server_hostname=hostname)

        async def served_serial(hostname):
            _, writer = await connection(hostname)
            try:
                peer = writer.get_extra_info('ssl_object')
                return x509.load_der_x509_certificate(peer.getpeercert(binary_form=True)).serial_number
            finally:
                writer.close()
                await writer.wait_closed()

        async with browser:
            original = await issue_tokens(browser, auth, entra, app)
        reader, original_connection = await connection(PRIVATE_HOST)
        try:
            assert await served_serial(PRIVATE_HOST) == 1
            def handshake(context, session=None):
                with socket.create_connection(('127.0.0.1', port), timeout=3) as peer:
                    with context.wrap_socket(peer, server_hostname=PRIVATE_HOST, session=session) as client:
                        client.sendall(b'GET /healthz HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n')
                        assert client.recv(4096).startswith(b'HTTP/1.1 200')
                        leaf = x509.load_der_x509_certificate(client.getpeercert(binary_form=True))
                        return leaf.serial_number, client.session, client.session_reused

            tls_12 = ssl.create_default_context(cadata=(first + second).decode())
            tls_12.maximum_version = ssl.TLSVersion.TLSv1_2
            with pytest.raises(ssl.SSLError):
                await asyncio.to_thread(handshake, tls_12)
            serial, session, reused = await asyncio.to_thread(handshake, trust)
            assert serial == 1 and not reused and not session.has_ticket

            project('..mismatched-key', second, key_a)
            await wait_for(lambda: tls.reload_failed)
            assert await served_serial(PRIVATE_HOST) == 1
            assert 'Retaining the previous certificate' in caplog.text
            project('..second', second, key_b)
            await wait_for(lambda: tls.generation.name == '..second')
            assert await served_serial(PRIVATE_HOST) == 2
            serial, _, reused = await asyncio.to_thread(handshake, trust, session)
            assert serial == 2 and not reused
            project('..wrong-san', wrong_san, key_b)
            await wait_for(lambda: tls.reload_failed)
            assert await served_serial(PRIVATE_HOST) == 2
            # Port/health probes omit SNI. Their new handshake should get the
            # rotated leaf as well. Keep chain verification enabled.
            trust.check_hostname = False
            assert await served_serial('') == 2
            trust.check_hostname = True
            original_connection.write(b'GET /healthz HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n')
            assert (await reader.read()).startswith(b'HTTP/1.1 200')
        finally:
            original_connection.close()
            await original_connection.wait_closed()

        async with httpx.AsyncClient(base_url=f'https://127.0.0.1:{port}', verify=trust, trust_env=False) as client:
            request = {'extensions': {'sni_hostname': PRIVATE_HOST}}
            authorization = {'Host': PRIVATE_HOST, 'Authorization': f'Bearer {original["access_token"]}',
                             'Accept': 'application/json, text/event-stream'}
            response = await client.post(MCP_PATH, headers=authorization, **request,
                                         json={'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'})
            assert response.status_code == 200
            assert 'tools' in response.json()['result']
            assert (await client.get(AUTH_METADATA, headers={'Host': PUBLIC_HOST}, **request)).status_code == 404
            oauth_url = f'https://127.0.0.1:{oauth_port}'
            response = await client.post(oauth_url + PILOT_PATH + '/token', headers={'Host': PUBLIC_HOST},
                                         data=refresh_grant(auth, original), **request)
            assert response.status_code == 200
            assert response.json()['refresh_token'] != original['refresh_token']
            assert (await client.post(oauth_url + MCP_PATH, headers=authorization,
                                      json={}, **request)).status_code == 404
    finally:
        watching.cancel()
        server.should_exit = True
        await asyncio.gather(serving, watching, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize('explicit_first', [True, False], ids=['explicit-first', 'transparent-first'])
async def test_pilot_transparent_and_explicit_refresh_share_rotation(app, auth, browser, entra, monkeypatch,
                                                                   explicit_first):
    async with browser, app.app.app.router.lifespan_context(app.app.app):
        original = await issue_tokens(browser, auth, entra, app)
        grant = refresh_grant(auth, original)
        # The Entra JWT has expired. The proxy access token is still valid.
        future = time.time() + 601
        monkeypatch.setattr(time, 'time', lambda: future)
        upstream_started = asyncio.Event()
        competing_request = asyncio.Event()
        finish_first_refresh = asyncio.Event()

        async def upstream_refresh(*, refresh_token, **kwargs):
            if refresh_token == 'fixture-refresh':
                upstream_started.set()
                await asyncio.wait_for(finish_first_refresh.wait(), timeout=5)
                return entra.response(refresh_token='fixture-refresh-rotated')
            assert refresh_token == 'fixture-refresh-rotated'
            return entra.response(refresh_token='fixture-refresh-next')

        get_refresh_lock = auth._get_refresh_lock
        load_refresh_token = auth.load_refresh_token

        def observe_transparent_refresh(token_id):
            if explicit_first:
                competing_request.set()
            return get_refresh_lock(token_id)

        async def observe_explicit_refresh(client, token):
            result = await load_refresh_token(client, token)
            if not explicit_first:
                competing_request.set()
            return result

        monkeypatch.setattr(auth, '_get_refresh_lock', observe_transparent_refresh)
        monkeypatch.setattr(auth, 'load_refresh_token', observe_explicit_refresh)
        entra.refresh_token.side_effect = upstream_refresh
        explicit = browser.post(TOKEN_ENDPOINT, data=grant)
        transparent = mcp_call(browser, auth, original['access_token'], 'tools/list')
        async with asyncio.TaskGroup() as requests:
            if explicit_first:
                exchange = requests.create_task(explicit)
                await asyncio.wait_for(upstream_started.wait(), timeout=5)
                access = requests.create_task(transparent)
            else:
                access = requests.create_task(transparent)
                await asyncio.wait_for(upstream_started.wait(), timeout=5)
                exchange = requests.create_task(explicit)
            await asyncio.wait_for(competing_request.wait(), timeout=5)
            finish_first_refresh.set()

        assert access.result().status_code == 200
        assert exchange.result().status_code == 200, exchange.result().text
        used = [call.kwargs['refresh_token'] for call in entra.refresh_token.await_args_list]
        assert used == (['fixture-refresh'] if explicit_first else ['fixture-refresh', 'fixture-refresh-rotated'])
        replay = await browser.post(TOKEN_ENDPOINT, data=grant)
        assert (replay.status_code, replay.json()['error']) == (400, 'invalid_grant')
        rotated = exchange.result().json()
        assert (await mcp_call(browser, auth, rotated['access_token'], 'tools/list')).status_code == 200
        assert entra.refresh_token.await_count == len(used)


@pytest.mark.asyncio
@pytest.mark.parametrize('claims', [{'oid': None}, {'oid': 'different-user'}, {'roles': []}, {'exp': 0}])
async def test_pilot_refresh_denies_removed_identity_or_role(app, auth, browser, entra, claims):
    async with browser, app.app.app.router.lifespan_context(app.app.app):
        original = await issue_tokens(browser, auth, entra, app)
        entra.refresh_token.return_value = entra.response(**claims)
        bearer = original['access_token']
        # Changing Entra claims does not change the signed JWT already in storage.
        assert (await mcp_call(browser, auth, bearer, 'tools/list')).status_code == 200
        entra.refresh_token.assert_not_awaited()

        response = await browser.post(TOKEN_ENDPOINT, data=refresh_grant(auth, original))
        assert response.status_code == 400
        assert response.json() == {'error': 'invalid_grant', 'error_description': 'Upstream diagnostics identity was denied'}
        assert (await mcp_call(browser, auth, bearer, 'tools/list')).status_code == 401


@pytest.mark.asyncio
async def test_pilot_upstream_refresh_revocation_leaves_unexpired_access_until_upstream_expiry(
        app, auth, browser, entra, monkeypatch):
    async with browser, app.app.app.router.lifespan_context(app.app.app):
        original = await issue_tokens(browser, auth, entra, app)
        assert (await browser.post(PILOT_ISSUER + '/revoke', data={'token': original['refresh_token']})).status_code == 404
        entra.refresh_token.side_effect = OAuthError(error='invalid_grant')
        response = await browser.post(TOKEN_ENDPOINT, data=refresh_grant(auth, original))
        assert (response.status_code, response.json()['error']) == (400, 'invalid_grant')
        bearer = original['access_token']
        assert (await mcp_call(browser, auth, bearer, 'tools/list')).status_code == 200

        # Move past the upstream JWT expiry while the 900-second proxy token still lives.
        future = time.time() + 601
        monkeypatch.setattr(time, 'time', lambda: future)
        assert auth.jwt_issuer.verify_token(bearer)['exp'] > future
        assert (await mcp_call(browser, auth, bearer, 'tools/list')).status_code == 401
        assert entra.refresh_token.await_count == 2  # Explicit and then transparent refresh.


@pytest.mark.asyncio
async def test_pilot_replacement_loses_ephemeral_grants(app, auth, browser, entra, backend):
    async with browser:
        tokens = await issue_tokens(browser, auth, entra, app)
    replacement = new_pilot_auth()  # Same configuration and signing key, empty state.
    app = make_pilot_app(replacement, backend[0])
    async with httpx.AsyncClient(transport=pilot_transport(app)) as new_browser:
        assert (await mcp_call(new_browser, replacement, tokens['access_token'], 'tools/list')).status_code == 401
        response = await new_browser.post(TOKEN_ENDPOINT, data=refresh_grant(replacement, tokens))
        assert (response.status_code, response.json()['error']) == (400, 'invalid_grant')
    entra.refresh_token.assert_not_awaited()
    assert backend[1] == []


@pytest.mark.asyncio
async def test_pilot_reads_synthetic_pods_deployments_and_events(app, auth, browser, backend, entra):
    async with browser, app.app.app.router.lifespan_context(app.app.app):
        tokens = await issue_tokens(browser, auth, entra, app)

        async def read(tool, **arguments):
            response = await mcp_call(browser, auth, tokens['access_token'], 'tools/call', {
                'name': tool, 'arguments': {'namespace': FIXTURE_NAMESPACE, **arguments},
            })
            assert response.status_code == 200
            result = response.json()['result']
            assert not result.get('isError'), result
            return result['structuredContent']['items']

        for resource, name in (('pods', FIXTURE_POD), ('deployments', FIXTURE_DEPLOYMENT)):
            listed = await read('list_resources', resource=resource)
            inspected = await read('inspect_resource', resource=resource, name=name)
            assert listed == inspected
            [item] = inspected
            assert (item['name'], item['namespace']) == (name, FIXTURE_NAMESPACE)
            assert item['containers'][0]['probes']['readinessProbe']['handler'] == 'httpGet'
            assert 'omit-' not in str(item)
            if resource == 'pods':
                assert item['phase'] == 'Running'
                assert item['containerStatus'][0]['restartCount'] == 1
            else:
                assert item['desired']['replicas'] == 2
                assert item['status']['readyReplicas'] == 1
                assert item['conditions'][0]['reason'] == 'MinimumReplicasUnavailable'

        events = await read('get_events', involved_kind='Pod', involved_name=FIXTURE_POD, since_seconds=120)
        assert [item['name'] for item in events] == ['fixture-recent', 'fixture-earlier']
        assert all(item['type'] == 'Warning' and item['reason'] == 'Unhealthy' for item in events)
        assert all(item['involvedObject'] == {'kind': 'Pod', 'name': FIXTURE_POD, 'namespace': FIXTURE_NAMESPACE}
                   for item in events)
        assert backend[1] == [
            f'/api/v1/namespaces/{FIXTURE_NAMESPACE}/pods',
            f'/api/v1/namespaces/{FIXTURE_NAMESPACE}/pods/{FIXTURE_POD}',
            f'/apis/apps/v1/namespaces/{FIXTURE_NAMESPACE}/deployments',
            f'/apis/apps/v1/namespaces/{FIXTURE_NAMESPACE}/deployments/{FIXTURE_DEPLOYMENT}',
            f'/api/v1/namespaces/{FIXTURE_NAMESPACE}/events',
        ]


def test_pilot_manifests_match_backend_scope_and_start_scaled_to_zero():
    root = Path(__file__).resolve().parents[1] / 'pilot'
    account, role, binding = yaml.safe_load_all((root / 'rbac.yaml').read_text())
    deployment, private_service, oauth_service = yaml.safe_load_all((root / 'deployment.yaml').read_text())
    assert (account['kind'], role['kind'], binding['kind']) == ('ServiceAccount', 'Role', 'RoleBinding')
    assert role['metadata']['namespace'] == binding['metadata']['namespace'] == FIXTURE_NAMESPACE
    assert binding['roleRef']['kind'] == 'Role'
    assert binding['roleRef']['name'] == role['metadata']['name']
    assert binding['subjects'] == [{'kind': 'ServiceAccount', **account['metadata']}]
    assert role['rules'] == [
        {'apiGroups': [''], 'resources': ['pods', 'events'], 'verbs': ['get', 'list']},
        {'apiGroups': ['apps'], 'resources': ['deployments'], 'verbs': ['get', 'list']},
    ]
    assert {name for rule in role['rules'] for name in rule['resources']} == set(PILOT_RESOURCES)
    assert deployment['spec']['replicas'] == 0
    assert deployment['spec']['template']['spec']['serviceAccountName'] == account['metadata']['name']
    template = deployment['spec']['template']
    container_ports = {item['name']: item['containerPort'] for item in template['spec']['containers'][0]['ports']}
    for service, name, target, port in [
        (private_service, 'kubernetes-mcp-pilot', 'https', PRIVATE_PORT),
        (oauth_service, 'kubernetes-mcp-pilot-oauth', 'oauth-https', OAUTH_PORT),
    ]:
        assert service['metadata']['name'] == name
        assert service['spec']['type'] == 'ClusterIP'
        assert service['spec']['selector'] == template['metadata']['labels']
        assert service['spec']['ports'] == [{'name': 'https', 'port': 443, 'targetPort': target}]
        assert container_ports[target] == port


def test_proposed_public_ingress_exposes_only_oauth():
    root = Path(__file__).resolve().parents[1] / 'pilot'
    certificate = yaml.safe_load((root / 'certificates/production/certificate/certificate.yaml').read_text())
    private_host, = certificate['spec']['dnsNames']
    oauth, deny = yaml.safe_load((root / 'cloudflared-ingress.example.yaml').read_text())
    assert oauth['hostname'] == deny['hostname'] == PUBLIC_HOST
    assert oauth['service'] == 'https://kubernetes-mcp-pilot-oauth.diagnostics-pilot.svc.cluster.local:443'
    assert oauth['originRequest'] == {
        'originServerName': private_host, 'httpHostHeader': PUBLIC_HOST, 'noTLSVerify': False,
    }
    assert deny['service'] == 'http_status:404'
    assert all(re.fullmatch(oauth['path'], path) for path in PUBLIC_PATHS)
    assert all(not re.fullmatch(oauth['path'], path) and re.fullmatch(deny['path'], path) for path in PRIVATE_PATHS)
    for path in ('/mcp', '/kubernetes/mcp', '/kubernetes/authorize', '/.well-known/oauth-authorization-server/kubernetes'):
        assert not re.fullmatch(oauth['path'], path)
        assert not re.fullmatch(deny['path'], path)


def test_pilot_policy_grants_each_connector_only_its_listener():
    root = Path(__file__).resolve().parents[1] / 'pilot'
    policy, api_policy = yaml.safe_load_all((root / 'networkpolicies.yaml').read_text())
    deployment, *_ = yaml.safe_load_all((root / 'deployment.yaml').read_text())
    labels = deployment['spec']['selector']['matchLabels']
    assert policy['spec']['podSelector']['matchLabels'] == labels
    assert api_policy['spec']['endpointSelector']['matchLabels'] == labels
    assert set(policy['spec']['policyTypes']) == {'Ingress', 'Egress'}
    assert policy['spec']['ingress'] == [
        {
            'from': [{
                'namespaceSelector': {'matchLabels': {'kubernetes.io/metadata.name': connector}},
                'podSelector': {'matchLabels': {'app': connector}},
            }],
            'ports': [{'port': port, 'protocol': 'TCP'}],
        }
        for connector, port in [('cloudflared-mcp', PRIVATE_PORT), ('cloudflared', OAUTH_PORT)]
    ]


def test_dormant_networking_candidates_match_certificate_service_and_private_paths():
    root = Path(__file__).resolve().parents[1] / 'pilot'
    certificate = yaml.safe_load((root / 'certificates/production/certificate/certificate.yaml').read_text())
    private_host, = certificate['spec']['dnsNames']
    _, service, _ = yaml.safe_load_all((root / 'deployment.yaml').read_text())
    service_host = f"{service['metadata']['name']}.{service['metadata']['namespace']}.svc.cluster.local"
    name, namespace, baseline, candidate = yaml.safe_load((root / 'coredns.patch.example.yaml').read_text())
    assert name == {'op': 'test', 'path': '/metadata/name', 'value': 'coredns'}
    assert namespace == {'op': 'test', 'path': '/metadata/namespace', 'value': 'kube-system'}
    assert baseline['op'] == 'test' and candidate['op'] == 'replace'
    assert baseline['path'] == candidate['path'] == '/data/Corefile'
    rewrite = f'    rewrite stop name exact {private_host}. {service_host}.\n'
    assert candidate['value'].count(rewrite) == 1
    assert candidate['value'].replace(rewrite, '') == baseline['value']

    allow, block = yaml.safe_load((root / 'gateway-http-policies.example.yaml').read_text())
    assert all(rule['enabled'] is False and rule['filters'] == ['http'] for rule in (allow, block))
    assert [allow['action'], block['action']] == ['allow', 'block']
    host_match = f'http.request.host == "{private_host}"'
    paths = ' '.join(f'"{path}"' for path in sorted(PRIVATE_PATHS))
    assert allow['traffic'] == (
        f'{host_match} and net.onramp.type == "mcp_portal" and http.request.uri.path in {{{paths}}}'
    )
    assert allow['rule_settings']['untrusted_cert']['action'] == 'block'
    assert block['traffic'] == host_match
