import asyncio
import base64
import hashlib
import re
import time
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import parse_qs, urlsplit

import httpx2 as httpx
import jwt
import pytest
import yaml
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastmcp.server.auth.jwt_issuer import JWTIssuer
from key_value.aio.stores.memory import MemoryStore

import diagnostics
from diagnostics import LogQuery
from pilot import (
    AUTH_METADATA, CLOUDFLARE_CALLBACK, FIXTURE_NAMESPACE, MCP_PATH, PILOT_ISSUER, PILOT_RESOURCES,
    PILOT_PATH, PRIVATE_PATHS, PUBLIC_HOST, PUBLIC_PATHS, RESOURCE_METADATA, PilotOAuth, make_pilot_app,
)
from server import CHATGPT_CALLBACK, PUBLIC_BASE, StrictAzureJWTVerifier

PRIVATE_HOST = 'pilot.example.invalid'
CLIENT_ID = 'test-cloudflare-client'
CLIENT_SECRET = 'test-only-cloudflare-client-secret-fixture'
OWNER = '00000000-0000-0000-0000-000000000003'
TENANT = '00000000-0000-0000-0000-000000000002'
ENTRA_CLIENT = '00000000-0000-0000-0000-000000000001'
ENTRA_ISSUER = f'https://login.microsoftonline.com/{TENANT}/v2.0'
VERIFIER = 'a' * 43


def challenge(verifier):
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip('=')


@pytest.fixture
def auth():
    return PilotOAuth(
        private_host=PRIVATE_HOST, cloudflare_id=CLIENT_ID, cloudflare_secret=CLIENT_SECRET, owner_id=OWNER,
        tenant_id=TENANT, client_id=ENTRA_CLIENT, client_secret='test-only-entra-secret',
        jwt_signing_key='test-only-signing-key-for-pilot', client_storage=MemoryStore(),
    )


@pytest.fixture
def backend(tmp_path, monkeypatch):
    token = tmp_path / 'service-token'
    token.write_text('fixture-backend-identity')
    monkeypatch.setattr(diagnostics, 'TOKEN', token)
    paths = []

    def serve(request):
        assert request.method == 'GET'
        assert request.headers['authorization'] == 'Bearer fixture-backend-identity'
        paths.append(request.url.path)
        return httpx.Response(200, json={'items': [{
            'metadata': {'name': 'fixture', 'namespace': FIXTURE_NAMESPACE}, 'status': {'phase': 'Running'},
        }]})

    client = httpx.AsyncClient(base_url='https://kubernetes.default.svc', transport=httpx.MockTransport(serve))
    return client, paths


@pytest.fixture
def app(auth, backend):
    return make_pilot_app(auth, backend[0])


@pytest.fixture
def browser(app):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url=PILOT_ISSUER)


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


def stub_entra(auth, claims_overrides, monkeypatch):
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public_key = private_key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode()
    claims = {'iss': ENTRA_ISSUER, 'aud': ENTRA_CLIENT, 'tid': TENANT, 'oid': OWNER, 'sub': OWNER,
              'exp': int(time.time()) + 600, 'scp': 'diagnostics.read', 'roles': ['Diagnostics.Reader']}
    auth._token_validator = StrictAzureJWTVerifier(
        public_key=public_key, issuer=ENTRA_ISSUER, audience=ENTRA_CLIENT,
        algorithm='RS256', required_scopes=['diagnostics.read'],
    )
    fetch_token = AsyncMock(return_value={
        'access_token': jwt.encode({**claims, **claims_overrides}, private_key, algorithm='RS256'),
        'expires_in': 600, 'token_type': 'Bearer', 'scope': 'diagnostics.read', 'refresh_token': 'fixture-refresh',
    })

    @asynccontextmanager
    async def upstream_client():
        yield SimpleNamespace(fetch_token=fetch_token)

    monkeypatch.setattr(auth, '_upstream_oauth_client', upstream_client)
    return fetch_token


async def get_grant(browser, auth, fetch_token, app):
    upstream = await begin_login(browser, auth)
    callback = PILOT_ISSUER + '/auth/callback'
    params = {'code': 'fixture-entra-code', 'state': upstream['state'][0]}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app)) as unrelated_browser:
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
async def test_pilot_rejects_wrong_entra_identity_before_issuing_tokens(app, auth, browser, monkeypatch, changes):
    async with browser:
        grant = await get_grant(browser, auth, stub_entra(auth, changes, monkeypatch), app)
        response = await browser.post(PILOT_ISSUER + '/token', data=grant)
        assert response.status_code == 400
        assert response.json() == {'error': 'invalid_grant', 'error_description': 'Upstream diagnostics identity was denied'}


@pytest.mark.asyncio
async def test_pilot_grant_and_tool_calls(app, auth, browser, backend, monkeypatch):
    async with browser:
        grant = await get_grant(browser, auth, stub_entra(auth, {}, monkeypatch), app)
        token_endpoint = PILOT_ISSUER + '/token'
        for changes, error in (
            ({'client_secret': 'wrong-secret'}, 'invalid_client'),
            ({'client_secret': ''}, 'invalid_client'),
            ({'code_verifier': 'b' * 43}, 'invalid_grant'),
            ({'redirect_uri': CLOUDFLARE_CALLBACK + '/'}, 'invalid_request'),
            ({'resource': PUBLIC_BASE + '/mcp'}, 'invalid_target'),
            ({'resource': [auth.resource, auth.resource]}, 'invalid_target'),
        ):
            response = await browser.post(token_endpoint, data={**grant, **changes})
            assert response.status_code in (400, 401)
            assert response.json()['error'] == error

        # Omitted resource indicators still bind the token to the single configured resource.
        exchange = {key: value for key, value in grant.items() if key != 'resource'}
        responses = await asyncio.gather(*(browser.post(token_endpoint, data=exchange) for _ in range(2)))
        issued, duplicate = sorted(responses, key=lambda response: response.status_code)
        assert issued.status_code == 200, issued.text
        assert duplicate.json()['error'] == 'invalid_grant'
        token = issued.json()['access_token']
        claims = auth.jwt_issuer.verify_token(token)
        assert claims['aud'] == auth.resource
        assert claims['iss'] == PILOT_ISSUER
        assert (await browser.post(token_endpoint, data=grant)).json()['error'] == 'invalid_grant'
        refresh = await browser.post(token_endpoint, data={
            'grant_type': 'refresh_token', 'client_id': CLIENT_ID, 'client_secret': CLIENT_SECRET,
            'refresh_token': issued.json()['refresh_token'], 'resource': PUBLIC_BASE + '/mcp',
        })
        assert (refresh.status_code, refresh.json()['error']) == (400, 'invalid_target')

        async def call(method, params=None, bearer=token):
            return await browser.post(auth.resource, headers={
                'Authorization': f'Bearer {bearer}', 'Accept': 'application/json, text/event-stream',
            }, json={'jsonrpc': '2.0', 'id': 1, 'method': method, 'params': params or {}})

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
            result = (await call('tools/call', {'name': 'list_resources', 'arguments': {
                'resource': 'pods', 'namespace': FIXTURE_NAMESPACE,
            }})).json()['result']
            assert 'fixture' == result['structuredContent']['items'][0]['name']
            assert backend[1] == [f'/api/v1/namespaces/{FIXTURE_NAMESPACE}/pods']


def test_pilot_manifests_match_backend_scope_and_start_scaled_to_zero():
    root = Path(__file__).resolve().parents[1] / 'pilot'
    account, role, binding = yaml.safe_load_all((root / 'rbac.yaml').read_text())
    deployment, service = yaml.safe_load_all((root / 'deployment.yaml').read_text())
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
    assert service['spec']['type'] == 'ClusterIP'
    assert service['spec']['ports'] == [{'name': 'https', 'port': 443, 'targetPort': 'https'}]


def test_proposed_public_ingress_exposes_only_oauth():
    path = Path(__file__).resolve().parents[1] / 'pilot' / 'cloudflared-ingress.example.yaml'
    oauth, deny = yaml.safe_load(path.read_text())
    assert oauth['hostname'] == deny['hostname'] == PUBLIC_HOST
    assert oauth['originRequest'] == {
        'originServerName': '<private-origin-fqdn>', 'httpHostHeader': PUBLIC_HOST, 'noTLSVerify': False,
    }
    assert deny['service'] == 'http_status:404'
    assert all(re.fullmatch(oauth['path'], path) for path in PUBLIC_PATHS)
    assert all(not re.fullmatch(oauth['path'], path) and re.fullmatch(deny['path'], path) for path in PRIVATE_PATHS)
    for path in ('/mcp', '/kubernetes/mcp', '/kubernetes/authorize', '/.well-known/oauth-authorization-server/kubernetes'):
        assert not re.fullmatch(oauth['path'], path)
        assert not re.fullmatch(deny['path'], path)
