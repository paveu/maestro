"""HTTP routes for provisioning and observing MariaDB instances.

Five endpoints live here, all behind the Bearer token gate:

- ``POST /instances`` creates a new instance for a tenant and returns its
  initial representation.
- ``GET /instances`` lists instances live from the cluster, optionally filtered
  to a single tenant.
- ``GET /instances/{tenant_id}/{name}`` reads a single instance's current state
  live from the cluster.
- ``PATCH /instances/{tenant_id}/{name}`` applies a partial spec change to a
  single instance (currently only its replica count) and returns its updated
  representation.
- ``DELETE /instances/{tenant_id}/{name}`` deletes a single instance, returning
  204 No Content on success.

The routes are deliberately thin: they delegate every decision to the instance
service layer (``app.instances``) and let any error — a rejected token, an
invalid tenant id, a duplicate name, a missing instance — flow out to the shared
error contract, which turns it into the structured ``{"code", "message"}`` body.
"""

from fastapi import APIRouter, Depends, Response, status

from app.auth import require_token
from app.errors import ERROR_RESPONSES
from app.instances import (
    create_instance,
    delete_instance,
    get_instance,
    list_instances,
    update_instance,
)
from app.k8s import MariaDBClient
from app.schemas import (
    CreateInstanceRequest,
    InstanceListResponse,
    InstanceResponse,
    UpdateInstanceRequest,
)


def get_client() -> MariaDBClient:
    """Provide the Kubernetes client the routes talk to.

    This is a FastAPI dependency so tests can override it (via
    ``app.dependency_overrides``) with a mock client, exercising the routes
    without a real cluster. In production it builds a live ``MariaDBClient``.
    """
    return MariaDBClient()


# Every route on this router requires a valid Bearer token, and every route
# documents that its errors use the shared structured error shape. Because the
# gate is declared on the router, a request without a valid token is rejected
# before any handler — and before the Kubernetes client is ever built — so an
# unauthenticated caller can neither create nor read anything.
router = APIRouter(
    prefix="/instances",
    tags=["instances"],
    dependencies=[Depends(require_token)],
    responses=ERROR_RESPONSES,
)


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    responses={
        status.HTTP_200_OK: {
            "model": InstanceResponse,
            "description": (
                "An identical instance already existed (for example, this is a retry "
                "of a request whose response was lost); it is returned unchanged."
            ),
        },
    },
)
def create(
    request: CreateInstanceRequest,
    response: Response,
    client: MariaDBClient = Depends(get_client),
) -> InstanceResponse:
    """Provision a new instance for a tenant. Safe to retry.

    Ensures the tenant's namespace exists, creates the ``MariaDB`` resource in
    it, and returns the instance with its initial status (``201 Created``).

    Sending the same request again is safe: if an instance with this
    ``(tenant_id, name)`` already exists with the same replicas and storage size,
    it is returned with ``200 OK`` and nothing new is created. This lets a caller
    simply retry after a timeout. Only a request that asks for a *different*
    configuration under a taken name is refused, with a structured 409 that names
    the differing fields. A tenant id that can't form a valid namespace name, or
    an invalid spec, surfaces as a structured 422.
    """
    instance, created = create_instance(client, request)
    if not created:
        response.status_code = status.HTTP_200_OK
    return instance


@router.get("")
def list_(
    tenant_id: str | None = None,
    client: MariaDBClient = Depends(get_client),
) -> InstanceListResponse:
    """List instances live from the cluster, optionally filtered to a tenant.

    Without a query parameter this returns every maestro-managed instance across
    all tenants; passing ``?tenant_id=<t>`` narrows the result to that tenant via
    a label selector. A tenant that has no instances (or was never seen) yields an
    empty list, not a 404; a ``tenant_id`` that can't form a valid label surfaces
    as a structured 422. The results are wrapped in an envelope object so sibling
    fields can be added later without breaking callers. This shares the mount path
    with the ``POST`` handler above; the two coexist because they differ by HTTP
    method.
    """
    return InstanceListResponse(instances=list_instances(client, tenant_id))


@router.get("/{tenant_id}/{name}")
def read(
    tenant_id: str,
    name: str,
    client: MariaDBClient = Depends(get_client),
) -> InstanceResponse:
    """Read a single instance's current state, live from the cluster.

    The status is derived from what the operator currently reports, so it is
    never stale. A tenant/name that does not exist surfaces as a structured 404.
    """
    return get_instance(client, tenant_id, name)


@router.patch("/{tenant_id}/{name}")
def update(
    tenant_id: str,
    name: str,
    request: UpdateInstanceRequest,
    client: MariaDBClient = Depends(get_client),
) -> InstanceResponse:
    """Apply a partial spec change to a single instance, returning its new state.

    The caller sends only the fields they want changed. Currently the sole
    changeable field is the replica count; a request that asks to change nothing
    we support — an empty spec, or one that only sets ``storage_size`` — surfaces
    as a structured 422, as does a tenant id that can't form a valid namespace. A
    tenant/name that does not exist surfaces as a structured 404. On success the
    response carries the instance's status read live from the patched resource.
    """
    return update_instance(client, tenant_id, name, request)


@router.delete("/{tenant_id}/{name}", status_code=status.HTTP_204_NO_CONTENT)
def delete(
    tenant_id: str,
    name: str,
    client: MariaDBClient = Depends(get_client),
) -> None:
    """Delete a single instance, returning 204 No Content on success.

    Asks the operator to remove the instance's ``MariaDB`` resource; Kubernetes
    then reclaims the pods, volumes, and secrets it owned. There is nothing to
    return once the resource is gone, so a success carries no body. A tenant/name
    that does not exist surfaces as a structured 404, and a tenant id that can't
    form a valid namespace as a structured 422.
    """
    delete_instance(client, tenant_id, name)
