"""Fixed annotation operations for the owner-only Portal."""
from datetime import datetime, timezone
from typing import Literal, get_args

import httpx2 as httpx

import diagnostics as kube
from diagnostics import Query, ReadError, Resource

FluxResource = Literal['gitrepositories', 'kustomizations', 'helmreleases']
RESTART_TARGETS = {'homepage': {'homepage'}}
FLUX_NAMESPACE = 'flux-system'
FLUX_REQUEST = 'reconcile.fluxcd.io/requestedAt'
RESTART_REQUEST = 'kubectl.kubernetes.io/restartedAt'


class PortalOperations:
    def __init__(self, diagnostics):
        self.diagnostics = diagnostics

    def capabilities(self):
        return {'reconcile_flux': {'namespace': FLUX_NAMESPACE, 'resources': list(get_args(FluxResource))},
                'restart_workload': {ns: sorted(names) for ns, names in RESTART_TARGETS.items()},
                'dry_run_default': True}

    async def request_annotation(self, resource, query, annotation, dry_run):
        path = self.diagnostics.path(resource, query)
        value = datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z')
        metadata = {'annotations': {annotation: value}}
        patch = ({'spec': {'template': {'metadata': metadata}}} if annotation == RESTART_REQUEST
                 else {'metadata': metadata})
        try:
            # Stream without reading the response. A successful PATCH can return
            # the entire object with fields that are excluded from diagnostic reads.
            async with self.diagnostics.client.stream(
                'PATCH', path, params={'dryRun': 'All'} if dry_run else None, json=patch,
                headers={'Authorization': 'Bearer ' + kube.TOKEN.read_text().strip(),
                         'Content-Type': 'application/merge-patch+json'},
            ) as response:
                if response.status_code != 200:
                    raise ReadError(f'Kubernetes rejected the request (HTTP {response.status_code})')
        except httpx.RequestError:
            raise ReadError('Kubernetes did not confirm the request; inspect the target before retrying') from None
        return {'status': 'dry_run_accepted' if dry_run else 'requested', 'namespace': query.namespace,
                'resource': resource.value, 'name': query.name, 'requested_at': value}

    def register(self, mcp, meta):
        annotations = {'readOnlyHint': False, 'destructiveHint': True, 'idempotentHint': False,
                       'openWorldHint': False}

        @mcp.tool(meta=meta, annotations=annotations)
        async def reconcile_flux(resource: FluxResource, name: str, dry_run: bool = True) -> dict:
            """Request one Flux reconciliation in flux-system. Set dry_run=false to apply. Inspect status separately."""
            return await self.request_annotation(Resource(resource), Query(namespace=FLUX_NAMESPACE, name=name),
                                                 FLUX_REQUEST, dry_run)

        @mcp.tool(meta=meta, annotations=annotations)
        async def restart_workload(namespace: str, name: str, dry_run: bool = True) -> dict:
            """Request a rollout restart of the allowlisted Homepage Deployment. Set dry_run=false to apply."""
            if name not in RESTART_TARGETS.get(namespace, ()):
                raise PermissionError('Deployment is outside the rollout restart allowlist')
            return await self.request_annotation(Resource.deployments, Query(namespace=namespace, name=name),
                                                 RESTART_REQUEST, dry_run)
