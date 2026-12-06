"""Kubernetes diagnostics upstream for native Cloudflare MCP portals."""
import asyncio
import json
from pathlib import Path

from diagnostics import Diagnostics, Resource
from pilot import PortalOAuth, configure_logging, make_portal_app, portal_auth_settings, serve_portal

SECRET_DIR = Path('/var/run/portal-oauth')
CERTIFICATE_DIR = Path('/var/run/portal-tls')
NAMESPACES = {'diagnostics', 'flux-system'}
RESOURCES = {Resource.pods, Resource.deployments, Resource.events,
             Resource.kustomizations, Resource.helmreleases}


def load_auth(directory=SECRET_DIR):
    config = json.loads((directory / 'config.json').read_text())
    if not config.get('public_host'):
        raise ValueError('The production portal requires a dedicated public OAuth hostname')
    # The upstream enterprise application must require assignment. The validated
    # Diagnostics.Reader app role controls access after Cloudflare's per-user OAuth.
    return PortalOAuth(allowed_user_ids=None, **portal_auth_settings(directory, config))


async def main():
    auth = load_auth()
    diagnostics = Diagnostics(allowed_namespaces=NAMESPACES, allowed_resources=RESOURCES, allow_logs=False)
    await serve_portal(auth, make_portal_app(auth, diagnostics), CERTIFICATE_DIR)


if __name__ == '__main__':
    configure_logging()
    asyncio.run(main())
