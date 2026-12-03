"""Instance domain logic: turning requests into resources and back again.

This module owns everything that sits between the HTTP layer and the raw
Kubernetes client: deriving a tenant's namespace and labels, building the custom
resource the operator understands, reading the operator's reported conditions
back into a simple status, and orchestrating the create/read flows. Keeping this
logic here — away from both FastAPI and the Kubernetes client details — lets it
be unit-tested without a running cluster.
"""

import logging
import re

from fastapi import HTTPException
from kubernetes.client.rest import ApiException

from app.config import get_settings
from app.schemas import (
    CreateInstanceRequest,
    InstanceResponse,
    InstanceStatus,
    UpdateInstanceRequest,
)

# Kubernetes label attached to every resource this service creates, marking who
# manages it. The key follows the well-known Kubernetes convention so tooling
# that understands standard labels recognizes it.
MANAGED_BY_LABEL = "app.kubernetes.io/managed-by"
MANAGED_BY_VALUE = "maestro"

# Label recording which tenant owns a resource. A later listing feature selects
# on this label to show a tenant only their own instances, so it is stamped on
# every instance from the start.
TENANT_LABEL = "maestro/tenant"

logger = logging.getLogger(__name__)

# The longest a Kubernetes namespace name (a DNS-1123 label) may be.
_MAX_LABEL_LENGTH = 63

# A valid DNS-1123 label: lowercase letters, digits, and hyphens, starting and
# ending with a letter or digit. Kubernetes namespace names must match this.
_DNS_1123_LABEL = re.compile(r"^[a-z0-9]([-a-z0-9]*[a-z0-9])?$")

# The spec fields an update is allowed to change. ``storage_size`` is present on
# the update schema (so a caller who sends it gets a clear rejection rather than
# a silent drop) but is deliberately absent here — see ``update_instance`` for
# why a running database's disk size cannot be changed safely.
_UPDATABLE_SPEC_FIELDS = frozenset({"replicas"})

# Characters we forgivingly rewrite to a hyphen when sanitizing a tenant id:
# underscores and any whitespace. Anything outside the allowed set that is *not*
# one of these is treated as un-sanitizable, so two genuinely different tenant
# ids can never be silently mangled into the same namespace.
_REWRITE_TO_HYPHEN = re.compile(r"[\s_]+")


def _sanitize_tenant(tenant_id: str) -> str:
    """Turn a raw tenant id into a safe DNS-1123 label fragment.

    Kubernetes namespace names and label values are restrictive, so we normalize
    a caller-supplied tenant id into that shape: lowercase it, rewrite
    underscores and whitespace to hyphens, and trim hyphens from the ends. We do
    *not* strip or drop other punctuation — doing so could quietly turn two
    different tenant ids into the same name — so anything that still contains a
    disallowed character afterwards is rejected by the caller.

    Returns the sanitized fragment, which may be empty if nothing usable
    remained; the caller decides how to handle that.
    """
    lowered = tenant_id.strip().lower()
    hyphenated = _REWRITE_TO_HYPHEN.sub("-", lowered)
    # Trim leading/trailing hyphens: a DNS label must start and end with a
    # letter or digit.
    return hyphenated.strip("-")


def _reject_tenant(tenant_id: str) -> HTTPException:
    """Build the 422 error raised when a tenant id can't form a valid name."""
    return HTTPException(
        status_code=422,
        detail=(
            f"tenant_id '{tenant_id}' cannot be turned into a valid namespace name; "
            "use letters, digits, hyphens, underscores, or spaces."
        ),
    )


def namespace_for_tenant(tenant_id: str) -> str:
    """Derive the Kubernetes namespace a tenant's instances live in.

    The name is ``<prefix><sanitized-tenant-id>`` — for example ``tenant-acme``.
    The prefix (from settings) keeps tenant namespaces clear of system
    namespaces and guarantees a valid leading character. If the tenant id cannot
    be sanitized into a valid namespace name — it is empty, or contains
    characters we refuse to silently drop — this raises a 422 error rather than
    inventing a name, so two different tenant ids can never collide.
    """
    sanitized = _sanitize_tenant(tenant_id)
    if not sanitized:
        raise _reject_tenant(tenant_id)

    namespace = f"{get_settings().namespace_prefix}{sanitized}"
    if len(namespace) > _MAX_LABEL_LENGTH or not _DNS_1123_LABEL.match(namespace):
        raise _reject_tenant(tenant_id)
    return namespace


def tenant_label_value(tenant_id: str) -> str:
    """Derive the value stamped in the tenant-ownership label.

    Uses the same sanitization as the namespace so the label and the namespace
    agree on what "this tenant" means. A tenant id that can't be sanitized is
    rejected with the same 422 as namespace derivation.
    """
    sanitized = _sanitize_tenant(tenant_id)
    if not sanitized or len(sanitized) > _MAX_LABEL_LENGTH or not _DNS_1123_LABEL.match(sanitized):
        raise _reject_tenant(tenant_id)
    return sanitized


def validate_instance_name(name: str) -> str:
    """Ensure an instance name is a valid Kubernetes resource name.

    The name becomes the custom resource's ``metadata.name``, which Kubernetes
    requires to be a DNS-1123 label (lowercase letters, digits, and hyphens,
    starting and ending alphanumeric, at most 63 characters). Unlike the tenant
    id we do *not* rewrite the name — it is the caller's chosen identifier — so
    an invalid name is rejected with a clear 422 rather than left for the API
    server to reject with an opaque error.
    """
    if len(name) > _MAX_LABEL_LENGTH or not _DNS_1123_LABEL.match(name):
        raise HTTPException(
            status_code=422,
            detail=(
                f"name '{name}' is not a valid instance name; use lowercase "
                "letters, digits, and hyphens, starting and ending with a "
                "letter or digit (at most 63 characters)."
            ),
        )
    return name


def build_mariadb_body(req: CreateInstanceRequest) -> dict:
    """Build the ``MariaDB`` custom resource the operator will reconcile.

    The shape mirrors what the operator expects: a single replica by default
    backed by a persistent volume of the requested size. ``rootEmptyPassword``
    leaves the database credential-free — acceptable only for the development and
    test environments this service targets, never production. The tenant and
    managed-by labels are stamped on so the resource can be attributed later.
    """
    return {
        "apiVersion": "k8s.mariadb.com/v1alpha1",
        "kind": "MariaDB",
        "metadata": {
            "name": req.name,
            "labels": {
                MANAGED_BY_LABEL: MANAGED_BY_VALUE,
                TENANT_LABEL: tenant_label_value(req.tenant_id),
            },
        },
        "spec": {
            "rootEmptyPassword": True,
            "replicas": req.spec.replicas,
            "storage": {"size": req.spec.storage_size},
        },
    }


def status_from_cr(cr: dict) -> InstanceStatus:
    """Read the operator's reported conditions into our simple status.

    The operator publishes reconciliation progress in ``status.conditions``: a
    list of entries, each with a ``type`` (such as ``Ready``), a ``status`` of
    ``"True"``/``"False"``/``"Unknown"``, and often a ``reason`` explaining why.

    The mapping is deliberately conservative about ``Ready`` — we only ever
    report it when the operator explicitly says ``Ready`` is ``"True"``, so a
    caller can trust it:

    - No status yet, or no conditions to read → ``Unknown``.
    - A ``Ready`` condition with status ``"True"`` → ``Ready``.
    - Any condition that signals a failure → ``Error``.
    - Otherwise (the operator is still working) → ``Pending``.
    """
    status = cr.get("status") or {}
    conditions = status.get("conditions") or []
    # The operator may publish a malformed shape (a null status, or conditions
    # that aren't a list of dicts); treat anything we can't read as "not Ready"
    # rather than crashing, so a bad payload never becomes a 500.
    conditions = (
        [c for c in conditions if isinstance(c, dict)] if isinstance(conditions, list) else []
    )
    if not conditions:
        return InstanceStatus.unknown

    for condition in conditions:
        if condition.get("type") == "Ready" and condition.get("status") == "True":
            return InstanceStatus.ready

    if any(_condition_signals_failure(condition) for condition in conditions):
        return InstanceStatus.error

    # Conditions exist but none reports Ready or a failure: the operator is still
    # reconciling the instance toward Ready.
    return InstanceStatus.pending


def _condition_signals_failure(condition: dict) -> bool:
    """Return whether a single condition looks like a reported failure.

    The operator names failure states in a condition's ``type`` or ``reason``
    (for example a reason containing "Failed"). We match those keywords rather
    than guessing from the absence of ``Ready``, so a merely-still-starting
    instance is reported as ``Pending``, not ``Error``.
    """
    text = f"{condition.get('type', '')} {condition.get('reason', '')}".lower()
    return "failed" in text or "error" in text


def _field(resource: object, *path: str) -> object:
    """Read a nested value from a resource dict, or ``None`` if any step is missing.

    Resources read back from the cluster can have sections that are absent or
    set to ``null``; walking the path defensively means a malformed resource is
    simply "not a match" instead of a crash.
    """
    current = resource
    for key in path:
        if not isinstance(current, dict):
            return None
        current = current.get(key)
    return current


# The parts of a ``MariaDB`` resource that this service itself sets on create,
# as paths into the resource. Only these are compared when deciding whether an
# existing resource is the one a request asks for. Fields the operator fills in
# on its own are left out, and so is ``rootEmptyPassword``: we always set it to
# the same value, so comparing it tells us nothing and would only risk a false
# mismatch if the operator ever rewrote it.
_COMPARED_FIELDS: dict[str, tuple[str, ...]] = {
    "managed-by label": ("metadata", "labels", MANAGED_BY_LABEL),
    "tenant label": ("metadata", "labels", TENANT_LABEL),
    "replicas": ("spec", "replicas"),
    "storage size": ("spec", "storage", "size"),
}


def differing_fields(existing: dict, desired: dict) -> list[str]:
    """List the compared fields on which an existing resource differs from ``desired``.

    ``desired`` is the body this service would send on create (see
    ``build_mariadb_body``). An empty list means the existing resource is exactly
    what the request asks for. A field missing on the existing resource counts
    as different.
    """
    return [
        label
        for label, path in _COMPARED_FIELDS.items()
        if _field(existing, *path) is None or _field(existing, *path) != _field(desired, *path)
    ]


def matches_request(existing: dict, desired: dict) -> bool:
    """Return whether an existing resource is the one the create request asks for."""
    return not differing_fields(existing, desired)


def create_instance(client: object, req: CreateInstanceRequest) -> tuple[InstanceResponse, bool]:
    """Provision an instance, treating a repeat of the same request as success.

    The tenant's namespace is created if it does not already exist, then the
    ``MariaDB`` custom resource is created inside it. Returns the instance plus
    ``True`` when this call created it.

    A caller whose first request timed out on their side will often send the
    same request again, even though the first one did create the instance. The
    API server answers that second create with a conflict, because the name is
    taken. Instead of passing the conflict on, we read the existing resource: if
    it is exactly what this request asks for (same tenant, replicas and storage
    size), the repeat is a success and we return the existing instance with
    ``False``. If it differs, someone asked for a different instance under a
    taken name, which is a genuine conflict and becomes a 409 that says so. If
    the resource disappears between the conflict and our read (deleted in the
    meantime), or still exists but is being deleted, the caller gets a 409 asking
    them to retry, rather than us creating the instance a second time.

    The client is passed in rather than constructed here so tests can supply a
    mock.
    """
    namespace = namespace_for_tenant(req.tenant_id)
    validate_instance_name(req.name)
    client.ensure_namespace(namespace)
    desired = build_mariadb_body(req)
    try:
        created = client.create_mariadb(namespace, desired)
    except ApiException as conflict:
        if conflict.status != 409:
            raise
        try:
            existing = client.get_mariadb(namespace, req.name)
        except ApiException as read_error:
            if read_error.status == 404:
                # The instance was deleted between our create and this read. We
                # do not try the create again (that could bring back an instance
                # someone just removed); the caller can simply retry.
                raise HTTPException(
                    status_code=409,
                    detail=(
                        f"instance '{req.name}' for tenant '{req.tenant_id}' was being "
                        "removed while this request ran; retry the request."
                    ),
                ) from None
            raise

        # Kubernetes keeps a resource visible while it is being deleted (its
        # cleanup hooks, called finalizers, are still running), and the name stays
        # taken until it is fully gone. Such an instance is about to disappear, so
        # answering "here is your instance" would be wrong even if every field
        # matches: tell the caller to retry once the deletion has finished.
        if _field(existing, "metadata", "deletionTimestamp") is not None:
            logger.info("Refused create of %s/%s: instance is being deleted", namespace, req.name)
            raise HTTPException(
                status_code=409,
                detail=(
                    f"instance '{req.name}' for tenant '{req.tenant_id}' is being deleted; "
                    "retry once it is gone."
                ),
            ) from None

        differences = differing_fields(existing, desired)
        if differences:
            logger.info(
                "Refused create of %s/%s: an instance with that name exists with different %s",
                namespace,
                req.name,
                ", ".join(differences),
            )
            raise HTTPException(
                status_code=409,
                detail=(
                    f"instance '{req.name}' already exists for tenant '{req.tenant_id}' "
                    f"with a different configuration ({', '.join(differences)})."
                ),
            ) from None

        logger.info(
            "Create of %s/%s repeated an earlier request; returning it", namespace, req.name
        )
        return _to_response(req.tenant_id, req.name, namespace, existing), False

    return _to_response(req.tenant_id, req.name, namespace, created), True


def get_instance(client: object, tenant_id: str, name: str) -> InstanceResponse:
    """Read a single instance's current state live from the cluster.

    Every read goes straight to the cluster — there is no cached copy — so the
    reported status always reflects what the operator currently sees. A missing
    instance surfaces as the client's not-found error, which becomes a structured
    404 downstream.
    """
    namespace = namespace_for_tenant(tenant_id)
    cr = client.get_mariadb(namespace, name)
    return _to_response(tenant_id, name, namespace, cr)


def delete_instance(client: object, tenant_id: str, name: str) -> None:
    """Delete a single instance, letting Kubernetes reclaim what it owns.

    Derives the tenant's namespace (rejecting an unsanitizable tenant id with a
    422 before the cluster is touched) and asks the operator to remove the named
    ``MariaDB`` resource. The operator plus Kubernetes garbage collection then
    reclaim the underlying pods, volumes, and secrets. A missing instance is not
    handled here — the client's not-found error flows out to become a structured
    404. There is nothing to return once the resource is gone.
    """
    namespace = namespace_for_tenant(tenant_id)
    client.delete_mariadb(namespace, name)


def update_instance(
    client: object, tenant_id: str, name: str, req: UpdateInstanceRequest
) -> InstanceResponse:
    """Apply a partial spec change to an existing instance and return its state.

    Mirrors ``get_instance``/``delete_instance``: derive the tenant's namespace
    and validate the name first (rejecting an unsanitizable tenant id or invalid
    name with a 422 before the cluster is touched), then make a single cluster
    call and map the result to the shared ``InstanceResponse``.

    Only ``replicas`` is changeable. ``storage_size`` is refused because resizing
    a running database's persistent volume is not safely reconcilable in the
    general case — it depends on the StorageClass supporting volume expansion,
    and shrinking is never allowed — so allowing it here could leave the instance
    in a half-applied state. A request that asks to change nothing we support —
    an empty spec, or one that sets only ``storage_size`` — is rejected with a
    422 rather than sending a no-op or unsupported patch to the operator.

    The patch body carries only the fields the caller actually set (read via
    Pydantic's ``exclude_unset``), so a partial update never disturbs a field the
    caller left out. A missing instance surfaces as the client's not-found error,
    which becomes a structured 404 downstream.
    """
    namespace = namespace_for_tenant(tenant_id)
    validate_instance_name(name)

    # A caller may only change fields we explicitly support. If they sent a
    # field we know about but do not allow changing (e.g. storage_size), reject
    # it outright rather than silently ignoring it — the caller should learn
    # their request was not honoured, not assume a resize happened. This holds
    # even when the request also sets an allowed field like replicas.
    provided = req.spec.model_dump(exclude_unset=True)
    unsupported = set(provided) - _UPDATABLE_SPEC_FIELDS
    if unsupported:
        raise HTTPException(
            status_code=422,
            detail=(
                f"cannot change {', '.join(sorted(unsupported))}; "
                "'replicas' is the only field that can be changed."
            ),
        )

    # Keep only the fields the caller actually supplied (not schema defaults).
    # What remains is the set of allowed, requested changes.
    changes = {key: value for key, value in provided.items() if key in _UPDATABLE_SPEC_FIELDS}
    if not changes:
        raise HTTPException(
            status_code=422,
            detail=(
                "no updatable field in request; 'replicas' is the only field that can be changed."
            ),
        )

    patched = client.patch_mariadb(namespace, name, {"spec": changes})
    return _to_response(tenant_id, name, namespace, patched)


def list_instances(client: object, tenant_id: str | None = None) -> list[InstanceResponse]:
    """List instances live from the cluster, optionally filtered to one tenant.

    Reads every ``MariaDB`` resource this service manages in a single cluster-wide
    call, letting the Kubernetes API server do the filtering via a label selector.
    The selector always constrains to maestro-managed resources; when a
    ``tenant_id`` is given it also constrains to that tenant's label, so the
    caller sees only that tenant's instances. An invalid ``tenant_id`` is rejected
    with the same 422 as the create and get paths, keeping "what is a valid tenant
    id" a single rule across all three endpoints.

    Each returned resource is mapped to the same ``InstanceResponse`` shape the
    single-instance endpoints use, with its live status derived from the
    operator's conditions. The results are sorted by ``(tenant_id, name)`` so the
    order is stable — Kubernetes does not guarantee any particular list order.
    """
    selector = f"{MANAGED_BY_LABEL}={MANAGED_BY_VALUE}"
    if tenant_id is not None:
        # Reuse the create-time sanitizer so the selector matches exactly the
        # label value stamped on the resource, and so an unsanitizable filter is
        # rejected here rather than silently matching nothing.
        selector += f",{TENANT_LABEL}={tenant_label_value(tenant_id)}"

    responses = [_response_from_listed_cr(cr) for cr in client.list_mariadb(selector)]
    return sorted(responses, key=lambda r: (r.tenant_id, r.name))


def _response_from_listed_cr(cr: dict) -> InstanceResponse:
    """Build an ``InstanceResponse`` from a resource returned by a list call.

    Unlike the single-instance read, a listed resource does not come with the
    caller's original tenant id — we only know what is on the resource itself. So
    the identity is read back from the resource's own metadata: the tenant from
    the ownership label (the sanitized form stamped at create), and the name and
    namespace from the standard metadata. A missing tenant label falls back to an
    empty string rather than raising, so one oddly-labelled resource can't fail
    the whole list.
    """
    metadata = cr.get("metadata") or {}
    labels = metadata.get("labels") or {}
    tenant_id = labels.get(TENANT_LABEL, "")
    name = metadata.get("name", "")
    namespace = metadata.get("namespace", "")
    return _to_response(tenant_id, name, namespace, cr)


def _to_response(tenant_id: str, name: str, namespace: str, cr: dict) -> InstanceResponse:
    """Assemble the caller-facing representation of an instance."""
    return InstanceResponse(
        id=f"{tenant_id}/{name}",
        tenant_id=tenant_id,
        name=name,
        namespace=namespace,
        status=status_from_cr(cr),
    )
