"""Kubernetes diagnostics upstream for native Cloudflare MCP portals."""
import asyncio
import json
from pathlib import Path

from diagnostics import Diagnostics
from pilot import PilotOAuth, configure_logging, make_portal_app, portal_auth_settings, serve_portal
from portal_operations import PortalOperations

SECRET_DIR = Path('/var/run/portal-oauth')
CERTIFICATE_DIR = Path('/var/run/portal-tls')


def load_auth(directory=SECRET_DIR):
    config = json.loads((directory / 'config.json').read_text())
    if not config.get('public_host'):
        raise ValueError('The production portal requires a dedicated public OAuth hostname')
    if not config.get('owner_id'):
        raise ValueError('The production portal requires an explicit Entra owner object ID')
    return PilotOAuth(owner_id=config['owner_id'], **portal_auth_settings(directory, config))


async def main():
    auth = load_auth()
    diagnostics = Diagnostics(allowed_namespaces={'*'})
    app = make_portal_app(auth, diagnostics, operations=PortalOperations(diagnostics))
    await serve_portal(auth, app, CERTIFICATE_DIR)


if __name__ == '__main__':
    configure_logging()
    asyncio.run(main())
