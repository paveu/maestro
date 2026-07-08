"""Request and response models for the instance API.

These Pydantic models define the typed contract at the edge of the API: what a
caller must send to create an instance and what shape they get back. Because
FastAPI derives both request validation and the OpenAPI documentation from these
classes, defining them in one place keeps the runtime behavior and the published
docs in lockstep.
"""

from enum import StrEnum

from pydantic import BaseModel, Field


class InstanceStatus(StrEnum):
    """The lifecycle state we report for an instance.

    This is a deliberately small, stable vocabulary derived from the operator's
    own reconciliation conditions:

    - ``Ready``: the operator has confirmed the database is up and serving.
    - ``Pending``: the operator is still bringing the instance up.
    - ``Error``: the operator reported a failure reconciling the instance.
    - ``Unknown``: the operator has not yet reported any status we can read.

    ``Ready`` is only ever reported when the operator explicitly says so, so a
    caller can trust that a ``Ready`` instance is genuinely usable.
    """

    ready = "Ready"
    pending = "Pending"
    error = "Error"
    unknown = "Unknown"


class InstanceSpec(BaseModel):
    """The small, fixed set of knobs a caller may set on a new instance.

    We deliberately expose only a couple of fields rather than passing arbitrary
    operator settings through, so a caller cannot reach into the underlying
    resource. Both fields have sensible defaults, so a caller can omit the spec
    entirely and still get a working instance.
    """

    # Size of the persistent disk the database gets, as a Kubernetes quantity
    # string (for example ``"1Gi"`` for one gibibyte).
    storage_size: str = Field(default="1Gi")

    # How many database replicas the operator should run. At least one is
    # required for the instance to exist at all; the upper bound keeps a single
    # request from asking the cluster to schedule an unreasonable number.
    replicas: int = Field(default=1, ge=1, le=5)


class CreateInstanceRequest(BaseModel):
    """The body a caller sends to ``POST /instances`` to provision an instance.

    ``name`` and ``tenant_id`` together identify the instance. ``tenant_id`` also
    determines which namespace the instance is created in, so it must be able to
    form a valid Kubernetes name after sanitization; the service layer enforces
    that and rejects a tenant id that cannot.
    """

    # The instance name, unique within a tenant. Must be non-empty.
    name: str = Field(min_length=1)

    # Identifies the owning tenant. Non-empty; the service sanitizes it into a
    # namespace name and a label value.
    tenant_id: str = Field(min_length=1)

    # The requested configuration. Defaults are applied when the caller omits it.
    spec: InstanceSpec = Field(default_factory=InstanceSpec)


class UpdateInstanceSpec(BaseModel):
    """The subset of spec fields a caller may change on an existing instance.

    Unlike ``InstanceSpec`` (used when creating an instance), every field here is
    optional and has no default. That difference is deliberate: on create, an
    omitted field means "use the default value", but on update an omitted field
    must mean "leave this field exactly as it is". Giving these fields defaults
    would erase that distinction — the service could not tell a field the caller
    left out from one they explicitly set — so a partial update would silently
    overwrite fields the caller never mentioned. The service reads which fields
    were actually supplied via Pydantic's ``model_fields_set`` and patches only
    those.

    ``storage_size`` is accepted here so a caller who sends it gets a clear,
    explicit rejection from the service layer rather than having the field
    silently ignored; changing a running database's disk size is not currently
    supported (see the service layer for why).
    """

    # How many database replicas the operator should run. Same bounds as on
    # create; ``None`` (the default) means "the caller did not ask to change it".
    replicas: int | None = Field(default=None, ge=1, le=5)

    # Requested disk size. Accepted by the schema but rejected by the service
    # layer, so the caller learns it is unsupported instead of it being dropped.
    storage_size: str | None = Field(default=None)


class UpdateInstanceRequest(BaseModel):
    """The body a caller sends to ``PATCH /instances/{tenant_id}/{name}``.

    The instance's identity (``tenant_id`` and ``name``) travels in the URL path,
    not the body, so this model carries only the partial spec to apply. The
    caller supplies just the fields they want changed.
    """

    spec: UpdateInstanceSpec


class InstanceResponse(BaseModel):
    """What the API returns to describe a single instance.

    ``id`` is the composite ``"<tenant_id>/<name>"`` that uniquely identifies the
    instance across all tenants. ``namespace`` is the Kubernetes namespace the
    instance was placed in (derived from the tenant id), surfaced so a caller can
    correlate the instance with cluster resources.
    """

    id: str
    tenant_id: str
    name: str
    namespace: str
    status: InstanceStatus


class InstanceListResponse(BaseModel):
    """What the API returns when listing instances.

    This is a simple envelope object wrapping the list of instances under an
    ``instances`` key, rather than returning a bare JSON array. Wrapping it this
    way leaves room to add sibling fields later (for example a total count or
    pagination cursor) without changing the response from an array to an object,
    which would break existing callers.
    """

    instances: list[InstanceResponse]
