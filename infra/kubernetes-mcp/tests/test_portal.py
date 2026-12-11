import json
from types import SimpleNamespace

import pytest

from portal import load_auth


def test_production_requires_dedicated_issuer_and_enforces_owner_and_entra_role(tmp_path):
    config = {
        'private_host': 'mcp-private.example.invalid',
        'tenant_id': '00000000-0000-0000-0000-000000000002',
        'client_id': '00000000-0000-0000-0000-000000000001',
        'cloudflare_id': 'example-cloudflare-client',
    }
    config_file = tmp_path / 'config.json'
    config_file.write_text(json.dumps(config))
    with pytest.raises(ValueError, match='dedicated public OAuth hostname'):
        load_auth(tmp_path)

    config['public_host'] = 'mcp-oauth.example.invalid'
    config_file.write_text(json.dumps(config))
    with pytest.raises(ValueError, match='explicit Entra owner'):
        load_auth(tmp_path)

    config['owner_id'] = '00000000-0000-0000-0000-000000000003'
    config_file.write_text(json.dumps(config))
    (tmp_path / 'client-secret').write_text('example-entra-secret')
    (tmp_path / 'cloudflare-secret').write_text('example-cloudflare-client-secret')
    (tmp_path / 'signing-key').write_text('example-portal-signing-key')
    auth = load_auth(tmp_path)
    assert str(auth.issuer_url) == 'https://mcp-oauth.example.invalid/kubernetes-portal'
    claims = {'oid': config['owner_id'], 'tid': config['tenant_id'], 'roles': ['Diagnostics.Reader']}
    assert auth.has_diagnostics_identity(SimpleNamespace(claims=claims))
    for change in ({'oid': '00000000-0000-0000-0000-000000000004'}, {'oid': ''},
                   {'tid': 'wrong-tenant'}, {'roles': []}, {'roles': ['Another.Reader']}):
        assert not auth.has_diagnostics_identity(SimpleNamespace(claims=claims | change))
