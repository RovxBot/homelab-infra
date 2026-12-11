"""Owner-only Cloudflare portal pilot using the existing diagnostic adapter."""
from __future__ import annotations

import json
import logging
import re
import socket
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID

from anyio import Lock
from fastmcp.server.auth.handlers.authorize import AuthorizationHandler
from mcp.server.auth.handlers.metadata import MetadataHandler
from mcp.server.auth.handlers.token import TokenHandler
from mcp.server.auth.middleware.client_auth import ClientAuthenticator
from mcp.server.auth.provider import TokenError
from mcp.server.auth.routes import build_metadata, cors_middleware
from mcp.server.auth.settings import RevocationOptions
from mcp.shared.auth import OAuthClientInformationFull
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from diagnostics import Diagnostics, NAMESPACE, Resource
from server import PUBLIC_BASE, RestrictedAzureProvider, make_app

PILOT_PATH = '/kubernetes-portal'
PUBLIC_HOST = urlsplit(PUBLIC_BASE).hostname
AUTH_METADATA = '/.well-known/oauth-authorization-server' + PILOT_PATH
MCP_PATH = PILOT_PATH + '/mcp'
RESOURCE_METADATA = '/.well-known/oauth-protected-resource' + MCP_PATH
CLOUDFLARE_CALLBACK = 'https://oauth-callbacks.cloudflareaccess.com/cdn-cgi/access/outbound-oauth-callback'
SCOPE = 'diagnostics.read'
FIXTURE_NAMESPACE = 'mcp-pilot-fixtures'
PILOT_RESOURCES = {Resource.pods, Resource.deployments, Resource.events}
PUBLIC_PATHS = {AUTH_METADATA, *(PILOT_PATH + p for p in ('/authorize', '/token', '/consent', '/auth/callback'))}
PRIVATE_PATHS = {MCP_PATH, RESOURCE_METADATA}
PRIVATE_PORT = 8443
OAUTH_PORT = 8444


def is_dns_hostname(host):
    labels = host.split('.')
    return (len(host) <= 253 and len(labels) >= 2 and not labels[-1].isdigit() and
            all(re.fullmatch(NAMESPACE, label) for label in labels))


def oauth_error(error):
    return JSONResponse({'error': error}, status_code=400, headers={'Cache-Control': 'no-store'})


class PortalOAuth(RestrictedAzureProvider):
    """One confidential portal client. Every grant still requires Entra user auth."""

    def __init__(self, *, private_host, cloudflare_id, cloudflare_secret, allowed_user_ids,
                 public_host=PUBLIC_HOST, **kwargs):
        if not is_dns_hostname(private_host) or not is_dns_hostname(public_host) or private_host == public_host:
            raise ValueError('Distinct exact public and private DNS hostnames are required')
        if (not re.fullmatch(r'[A-Za-z0-9_-]{16,128}', cloudflare_id) or
                not re.fullmatch(r'[A-Za-z0-9_-]{32,128}', cloudflare_secret)):
            raise ValueError('A confidential portal OAuth client is required')
        self.private_host = private_host
        self.public_host = public_host
        self.resource = f'https://{private_host}{MCP_PATH}'
        self.token_exchange_lock = Lock()
        self.portal_client = OAuthClientInformationFull(
            client_id=cloudflare_id, client_secret=cloudflare_secret,
            redirect_uris=[CLOUDFLARE_CALLBACK], token_endpoint_auth_method='client_secret_post',
            grant_types=['authorization_code', 'refresh_token'], response_types=['code'], scope=SCOPE,
        )
        super().__init__(
            allowed_user_ids=allowed_user_ids, required_scopes=[SCOPE], base_url=f'https://{public_host}{PILOT_PATH}',
            resource_base_url=f'https://{private_host}{PILOT_PATH}',
            allowed_client_redirect_uris=[CLOUDFLARE_CALLBACK], require_authorization_consent=True,
            enable_cimd=False, forward_resource=False,
            additional_authorize_scopes=['openid', 'profile', 'offline_access'],
            fastmcp_access_token_expiry_seconds=900, fallback_refresh_token_expiry_seconds=86400,
            **kwargs,
        )
        self.client_registration_options.enabled = False

    async def get_client(self, client_id):
        if client_id == self.portal_client.client_id:
            return self.portal_client
        return None

    async def exchange_authorization_code(self, client, authorization_code):
        # AzureProvider validates on resource use. Verify the assigned user before issuance as well.
        # A single writer guards the library's read-and-delete operation against concurrent exchanges.
        async with self.token_exchange_lock:
            code = await self._code_store.get(key=authorization_code.code)
            token = code.idp_tokens.get('access_token') if code else None
            if not token or not self.has_diagnostics_identity(await self._token_validator.verify_token(token)):
                raise TokenError('invalid_grant', 'Upstream diagnostics identity was denied')
            return await super().exchange_authorization_code(client, authorization_code)

    async def exchange_refresh_token(self, client, refresh_token, scopes):
        # FastMCP reads the grant before rotating it. Serialize explicit exchanges
        # so a replay cannot rotate the same refresh token a second time.
        async with self.token_exchange_lock:
            return await super().exchange_refresh_token(client, refresh_token, scopes)

    def _get_refresh_lock(self, token_id):
        # The pinned FastMCP proxy holds this lock while re-reading and updating
        # upstream state for transparent refresh. Explicit refresh writes the
        # same state. The owner-only pilot runs in a single process.
        return self.token_exchange_lock

    async def _extract_upstream_claims(self, idp_tokens):
        # The pinned proxy calls this hook before returning explicit grants. On
        # refresh, retained access tokens already reference the latest token set.
        token = idp_tokens.get('access_token')
        if not token or not self.has_diagnostics_identity(await self._token_validator.verify_token(token)):
            raise TokenError('invalid_grant', 'Upstream diagnostics identity was denied')
        return await super()._extract_upstream_claims(idp_tokens)

    async def handle_authorize(self, request):
        query = request.query_params
        if query.getlist('resource') not in ([], [self.resource]):
            return oauth_error('invalid_target')
        if query.getlist('redirect_uri') != [CLOUDFLARE_CALLBACK]:
            return oauth_error('invalid_request')
        challenges = query.getlist('code_challenge')
        if (query.getlist('code_challenge_method') != ['S256'] or len(challenges) != 1 or
                not re.fullmatch(r'[A-Za-z0-9_-]{43}', challenges[0])):
            return oauth_error('invalid_request')
        return await AuthorizationHandler(provider=self, base_url=self.base_url, issuer_url=self.issuer_url,
                                          server_name=None, server_icon_url=None).handle(request)

    async def handle_token(self, request):
        if request.headers.get('content-type', '').split(';', 1)[0].lower() != 'application/x-www-form-urlencoded':
            return oauth_error('invalid_request')
        form = await request.form()
        if form.getlist('resource') not in ([], [self.resource]):
            return oauth_error('invalid_target')
        if form.get('grant_type') == 'authorization_code':
            verifiers = form.getlist('code_verifier')
            if (form.getlist('redirect_uri') != [CLOUDFLARE_CALLBACK] or len(verifiers) != 1 or
                    not re.fullmatch(r'[A-Za-z0-9._~-]{43,128}', verifiers[0])):
                return oauth_error('invalid_request')
        return await TokenHandler(provider=self, client_authenticator=ClientAuthenticator(self)).handle(request)

    def get_routes(self, mcp_path=None):
        routes = super().get_routes(mcp_path)
        metadata = build_metadata(self.issuer_url, None, self.client_registration_options, RevocationOptions())
        metadata.token_endpoint_auth_methods_supported = ['client_secret_post']
        metadata.authorization_response_iss_parameter_supported = True
        replacements = {
            '/authorize': Route('/authorize', self.handle_authorize, methods=['GET']),
            '/token': Route('/token', cors_middleware(self.handle_token, ['POST', 'OPTIONS']),
                            methods=['POST', 'OPTIONS']),
        }
        result = []
        for route in routes:
            if route.path.startswith('/.well-known/oauth-authorization-server'):
                result.append(Route(route.path, MetadataHandler(metadata).handle, methods=['GET']))
            else:
                result.append(replacements.get(route.path, route))
        return result


class PilotOAuth(PortalOAuth):
    def __init__(self, *, owner_id, **kwargs):
        super().__init__(allowed_user_ids={str(UUID(owner_id))}, **kwargs)


class PilotHosts:
    def __init__(self, app, private_host, public_host, private_port, oauth_port):
        self.app = app
        self.private_port = private_port
        self.paths = {
            (private_port, private_host.encode()): PRIVATE_PATHS,
            (oauth_port, public_host.encode()): PUBLIC_PATHS,
        }

    async def __call__(self, scope, receive, send):
        if scope['type'] == 'http':
            # Bind each host and path allowlist to the local TLS port. A caller
            # on either connector cannot select the other listener via Host.
            server = scope.get('server')
            port = server[1] if server else None
            path = scope['path']
            if path != '/healthz' or port != self.private_port:
                hosts = [value.lower().removesuffix(b':443') for key, value in scope['headers'] if key == b'host']
                if (len(hosts) != 1 or path not in self.paths.get((port, hosts[0]), ()) or
                        scope.get('raw_path', path.encode()) != path.encode()):
                    return await Response(status_code=404)(scope, receive, send)
        return await self.app(scope, receive, send)


def make_pilot_app(auth, client=None):
    diagnostics = Diagnostics(allowed_namespaces={FIXTURE_NAMESPACE}, allowed_resources=PILOT_RESOURCES,
                              allow_logs=False, client=client)
    return make_portal_app(auth, diagnostics)


def make_portal_app(auth, diagnostics, operations=None):
    app = make_app(auth, diagnostics, operations=operations)
    return PilotHosts(app, auth.private_host, auth.public_host, PRIVATE_PORT, OAUTH_PORT)


def load_pilot_auth(directory=Path('/var/run/pilot-oauth')):
    config = json.loads((directory / 'config.json').read_text())
    return PilotOAuth(owner_id=config['owner_id'], **portal_auth_settings(directory, config))


def portal_auth_settings(directory, config):
    return dict(
        private_host=config['private_host'], tenant_id=config['tenant_id'],
        public_host=config.get('public_host', PUBLIC_HOST),
        client_id=config['client_id'], cloudflare_id=config['cloudflare_id'],
        client_secret=(directory / 'client-secret').read_text().strip(),
        cloudflare_secret=(directory / 'cloudflare-secret').read_text().strip(),
        jwt_signing_key=(directory / 'signing-key').read_text().strip(),
    )


async def serve_pilot():
    auth = load_pilot_auth()
    await serve_portal(auth, make_pilot_app(auth), Path('/var/run/pilot-tls'))


async def serve_portal(auth, app, certificate_dir):
    import uvicorn
    from anyio import create_task_group
    from pilot_tls import PilotTLS

    tls = PilotTLS(certificate_dir, auth.private_host)
    server = uvicorn.Server(uvicorn.Config(
        app, access_log=False,
        log_level='warning', proxy_headers=False,
        ssl_context_factory=lambda config, default: tls.listener,
    ))
    # One ASGI server owns both sockets and shares OAuth and MCP state.
    with (
        socket.create_server(('0.0.0.0', PRIVATE_PORT)) as private,
        socket.create_server(('0.0.0.0', OAUTH_PORT)) as oauth,
    ):
        async with create_task_group() as tasks:
            tasks.start_soon(tls.watch)
            try:
                await server.serve(sockets=[private, oauth])
            finally:
                tasks.cancel_scope.cancel()


def configure_logging():
    logging.basicConfig(level=logging.INFO, format='%(message)s')
    # OAuth exceptions can include transaction data. Keep only the adapter's body-free request audit.
    for logger in ('fastmcp', 'mcp', 'httpx', 'httpx2', 'authlib'):
        logging.getLogger(logger).setLevel(logging.CRITICAL)


if __name__ == '__main__':
    import asyncio

    configure_logging()
    asyncio.run(serve_pilot())
