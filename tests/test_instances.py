"""Unit tests for the instance domain and service layer.

These need no cluster — they exercise the pure logic (namespace/label
derivation, resource building, condition-to-status mapping) and the create/read
orchestration against a mock client. They always run in continuous integration,
so the core rules — above all "never report a false Ready" — are proven on every
change.
"""

import pytest
from fastapi import HTTPException
from kubernetes.client.rest import ApiException
from pydantic import ValidationError

from app.instances import (
    MANAGED_BY_LABEL,
    MANAGED_BY_VALUE,
    TENANT_LABEL,
    build_mariadb_body,
    create_instance,
    delete_instance,
    differing_fields,
    get_instance,
    list_instances,
    matches_request,
    namespace_for_tenant,
    status_from_cr,
    tenant_label_value,
    update_instance,
)
from app.schemas import (
    CreateInstanceRequest,
    InstanceSpec,
    InstanceStatus,
    UpdateInstanceRequest,
)


class _FakeClient:
    """A stand-in for ``MariaDBClient`` recording calls and returning canned data.

    Tests configure ``created``/``fetched`` (the resources the operator would
    return) and optionally an exception to raise, then assert on the recorded
    call arguments. This keeps the service tests entirely cluster-free.
    """

    def __init__(
        self,
        *,
        created: dict | None = None,
        fetched: dict | None = None,
        patched: dict | None = None,
    ) -> None:
        self._created = created if created is not None else {}
        self._fetched = fetched if fetched is not None else {}
        self._patched = patched if patched is not None else {}
        self.ensured_namespaces: list[str] = []
        self.create_calls: list[tuple[str, dict]] = []
        self.get_calls: list[tuple[str, str]] = []
        self.delete_calls: list[tuple[str, str]] = []
        self.patch_calls: list[tuple[str, str, dict]] = []
        self.create_exception: Exception | None = None
        self.get_exception: Exception | None = None
        self.delete_exception: Exception | None = None
        self.patch_exception: Exception | None = None

    def ensure_namespace(self, name: str) -> None:
        self.ensured_namespaces.append(name)

    def create_mariadb(self, namespace: str, body: dict) -> dict:
        self.create_calls.append((namespace, body))
        if self.create_exception is not None:
            raise self.create_exception
        return self._created

    def get_mariadb(self, namespace: str, name: str) -> dict:
        self.get_calls.append((namespace, name))
        if self.get_exception is not None:
            raise self.get_exception
        return self._fetched

    def delete_mariadb(self, namespace: str, name: str) -> None:
        self.delete_calls.append((namespace, name))
        if self.delete_exception is not None:
            raise self.delete_exception

    def patch_mariadb(self, namespace: str, name: str, body: dict) -> dict:
        self.patch_calls.append((namespace, name, body))
        if self.patch_exception is not None:
            raise self.patch_exception
        return self._patched


# --- namespace_for_tenant / tenant_label_value -------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("acme", "tenant-acme"),
        ("ACME", "tenant-acme"),
        ("acme_corp", "tenant-acme-corp"),
        ("acme corp", "tenant-acme-corp"),
        ("  Acme  ", "tenant-acme"),
    ],
)
def test_namespace_for_tenant_sanitizes_legibly(raw: str, expected: str) -> None:
    """Uppercase, underscores, and spaces normalize to a readable ``tenant-`` name."""
    assert namespace_for_tenant(raw) == expected


def test_namespace_for_tenant_is_deterministic() -> None:
    """The same tenant id always maps to the same namespace (no hashing/randomness)."""
    assert namespace_for_tenant("acme") == namespace_for_tenant("acme")


@pytest.mark.parametrize(
    "raw",
    [
        "",  # empty
        "   ",  # whitespace only
        "___",  # collapses to nothing usable
        "acme!",  # disallowed punctuation we refuse to silently drop
        "a.b",  # dots are not allowed in a DNS label
    ],
)
def test_namespace_for_tenant_rejects_unusable_ids(raw: str) -> None:
    """An id that can't form a valid namespace name is rejected with a 422."""
    with pytest.raises(HTTPException) as exc_info:
        namespace_for_tenant(raw)
    assert exc_info.value.status_code == 422


def test_namespace_for_tenant_enforces_length_cap() -> None:
    """A tenant id long enough to overflow the DNS label limit is rejected."""
    with pytest.raises(HTTPException) as exc_info:
        namespace_for_tenant("a" * 64)
    assert exc_info.value.status_code == 422


def test_tenant_label_value_matches_sanitization() -> None:
    """The label value uses the same sanitized fragment as the namespace."""
    assert tenant_label_value("Acme_Corp") == "acme-corp"


# --- build_mariadb_body ------------------------------------------------------


def test_build_mariadb_body_shape_and_labels() -> None:
    """The built resource carries the name, both labels, and the spec fields."""
    req = CreateInstanceRequest(
        name="db1",
        tenant_id="acme",
        spec=InstanceSpec(storage_size="5Gi", replicas=3),
    )

    body = build_mariadb_body(req)

    assert body["apiVersion"] == "k8s.mariadb.com/v1alpha1"
    assert body["kind"] == "MariaDB"
    assert body["metadata"]["name"] == "db1"
    assert body["metadata"]["labels"][MANAGED_BY_LABEL] == MANAGED_BY_VALUE
    assert body["metadata"]["labels"][TENANT_LABEL] == "acme"
    assert body["spec"]["replicas"] == 3
    assert body["spec"]["storage"]["size"] == "5Gi"
    assert body["spec"]["rootEmptyPassword"] is True


def test_build_mariadb_body_applies_spec_defaults() -> None:
    """An omitted spec yields the default single replica and 1Gi of storage."""
    req = CreateInstanceRequest(name="db1", tenant_id="acme")

    body = build_mariadb_body(req)

    assert body["spec"]["replicas"] == 1
    assert body["spec"]["storage"]["size"] == "1Gi"


# --- status_from_cr (the "never a false Ready" guard) ------------------------


def test_status_from_cr_absent_status_is_unknown() -> None:
    """A resource with no status block maps to Unknown, never Ready."""
    assert status_from_cr({}) == InstanceStatus.unknown
    assert status_from_cr({"status": {}}) == InstanceStatus.unknown


def test_status_from_cr_malformed_shapes_are_unknown() -> None:
    """A malformed status payload maps to Unknown rather than crashing.

    The operator can emit an explicitly null status, conditions that aren't a
    list, or entries that aren't dicts. None of these should raise — a bad
    payload must never surface as a 500.
    """
    assert status_from_cr({"status": None}) == InstanceStatus.unknown
    assert status_from_cr({"status": {"conditions": None}}) == InstanceStatus.unknown
    assert status_from_cr({"status": {"conditions": "oops"}}) == InstanceStatus.unknown
    assert status_from_cr({"status": {"conditions": ["not-a-dict"]}}) == InstanceStatus.unknown


def test_status_from_cr_ready_false_is_pending() -> None:
    """Conditions present but Ready not yet True maps to Pending, never Ready."""
    cr = {"status": {"conditions": [{"type": "Ready", "status": "False", "reason": "Reconciling"}]}}
    assert status_from_cr(cr) == InstanceStatus.pending


def test_status_from_cr_ready_true_is_ready() -> None:
    """An explicit Ready=True condition is the only path to Ready."""
    cr = {"status": {"conditions": [{"type": "Ready", "status": "True"}]}}
    assert status_from_cr(cr) == InstanceStatus.ready


def test_status_from_cr_failure_condition_is_error() -> None:
    """A condition signalling a failure maps to Error."""
    cr = {"status": {"conditions": [{"type": "Ready", "status": "False", "reason": "Failed"}]}}
    assert status_from_cr(cr) == InstanceStatus.error


# --- create_instance / get_instance orchestration ----------------------------


def test_create_instance_ensures_namespace_then_creates() -> None:
    """Create derives the namespace, ensures it, then creates the built body."""
    client = _FakeClient(created={"status": {"conditions": [{"type": "Ready", "status": "True"}]}})
    req = CreateInstanceRequest(name="db1", tenant_id="acme")

    result, created = create_instance(client, req)

    assert created is True
    assert client.get_calls == []
    assert client.ensured_namespaces == ["tenant-acme"]
    ((namespace, body),) = client.create_calls
    assert namespace == "tenant-acme"
    assert body["metadata"]["name"] == "db1"
    assert result.id == "acme/db1"
    assert result.tenant_id == "acme"
    assert result.name == "db1"
    assert result.namespace == "tenant-acme"
    assert result.status == InstanceStatus.ready


def _existing_cr(req: CreateInstanceRequest, *, ready: bool = True) -> dict:
    """The resource the cluster would hold after an earlier, identical create.

    Starts from the body we would send and adds what the cluster itself fills in
    (a namespace, operator-defaulted spec fields and a status), so a match has to
    ignore those extra fields to pass.
    """
    cr = build_mariadb_body(req)
    cr["metadata"]["namespace"] = "tenant-acme"
    cr["spec"]["image"] = "mariadb:11"
    cr["spec"]["storage"]["storageClassName"] = "standard"
    cr["status"] = {"conditions": [{"type": "Ready", "status": "True" if ready else "False"}]}
    return cr


def _conflict() -> ApiException:
    return ApiException(status=409, reason="AlreadyExists")


def test_create_instance_repeat_of_identical_request_returns_existing() -> None:
    """A retried identical create is a success that reports nothing was created."""
    req = CreateInstanceRequest(name="db1", tenant_id="acme")
    client = _FakeClient(fetched=_existing_cr(req, ready=False))
    client.create_exception = _conflict()

    result, created = create_instance(client, req)

    assert created is False
    assert client.get_calls == [("tenant-acme", "db1")]
    assert result.id == "acme/db1"
    # The status is read from the existing resource, not assumed.
    assert result.status == InstanceStatus.pending


@pytest.mark.parametrize(
    ("change", "field"),
    [
        (lambda cr: cr["spec"].update(replicas=3), "replicas"),
        (lambda cr: cr["spec"]["storage"].update(size="5Gi"), "storage size"),
        (lambda cr: cr["metadata"]["labels"].update({TENANT_LABEL: "other"}), "tenant label"),
    ],
)
def test_create_instance_existing_with_different_config_is_409(change, field: str) -> None:
    """A taken name holding a different instance is a real conflict that names the field."""
    req = CreateInstanceRequest(name="db1", tenant_id="acme")
    existing = _existing_cr(req)
    change(existing)
    client = _FakeClient(fetched=existing)
    client.create_exception = _conflict()

    with pytest.raises(HTTPException) as exc_info:
        create_instance(client, req)
    assert exc_info.value.status_code == 409
    assert field in exc_info.value.detail


def test_create_instance_existing_being_deleted_is_409_not_success() -> None:
    """An identical instance that is being deleted is not returned as a success.

    It still blocks the name, but it is about to disappear, so reporting it (maybe
    even as Ready) would tell the caller they have an instance they won't have.
    """
    req = CreateInstanceRequest(name="db1", tenant_id="acme")
    existing = _existing_cr(req, ready=True)
    existing["metadata"]["deletionTimestamp"] = "2026-12-03T12:00:00Z"
    client = _FakeClient(fetched=existing)
    client.create_exception = _conflict()

    with pytest.raises(HTTPException) as exc_info:
        create_instance(client, req)
    assert exc_info.value.status_code == 409
    assert "being deleted" in exc_info.value.detail


def test_create_instance_conflict_then_vanished_is_retryable_409() -> None:
    """If the instance is deleted between the conflict and the read, the caller gets a 409.

    The message says the instance was being removed and the request can be
    retried; the create itself is never attempted a second time.
    """
    req = CreateInstanceRequest(name="db1", tenant_id="acme")
    client = _FakeClient()
    client.create_exception = _conflict()
    client.get_exception = ApiException(status=404, reason="NotFound")

    with pytest.raises(HTTPException) as exc_info:
        create_instance(client, req)
    assert exc_info.value.status_code == 409
    assert "retry" in exc_info.value.detail
    # Only one create attempt: we never try to recreate a just-deleted instance.
    assert len(client.create_calls) == 1


def test_create_instance_non_conflict_error_propagates_without_read() -> None:
    """Any other create failure flows out unchanged and triggers no read."""
    req = CreateInstanceRequest(name="db1", tenant_id="acme")
    client = _FakeClient()
    client.create_exception = ApiException(status=500, reason="InternalError")

    with pytest.raises(ApiException) as exc_info:
        create_instance(client, req)
    assert exc_info.value.status == 500
    assert client.get_calls == []


def test_create_instance_read_error_after_conflict_propagates() -> None:
    """A failure reading the existing instance (other than not-found) flows out."""
    req = CreateInstanceRequest(name="db1", tenant_id="acme")
    client = _FakeClient()
    client.create_exception = _conflict()
    client.get_exception = ApiException(status=503, reason="Unavailable")

    with pytest.raises(ApiException) as exc_info:
        create_instance(client, req)
    assert exc_info.value.status == 503


@pytest.mark.parametrize(
    "existing",
    [
        {},
        {"metadata": None, "spec": None},
        {"metadata": {"labels": None}, "spec": {"storage": None}},
        {"metadata": "not-a-dict", "spec": ["not", "a", "dict"]},
    ],
)
def test_matches_request_malformed_existing_is_no_match(existing: dict) -> None:
    """A malformed existing resource is "not a match" and never raises."""
    desired = build_mariadb_body(CreateInstanceRequest(name="db1", tenant_id="acme"))

    assert matches_request(existing, desired) is False
    assert differing_fields(existing, desired)


def test_matches_request_ignores_root_password_flag() -> None:
    """The constant root-password flag is not compared, so a rewrite cannot block retries."""
    req = CreateInstanceRequest(name="db1", tenant_id="acme")
    existing = _existing_cr(req)
    existing["spec"]["rootEmptyPassword"] = False

    assert matches_request(existing, build_mariadb_body(req)) is True


def test_get_instance_reads_and_maps_status() -> None:
    """Get reads by derived namespace/name and maps the live status."""
    client = _FakeClient(fetched={"status": {"conditions": [{"type": "Ready", "status": "False"}]}})

    result = get_instance(client, "acme", "db1")

    assert client.get_calls == [("tenant-acme", "db1")]
    assert result.id == "acme/db1"
    assert result.namespace == "tenant-acme"
    assert result.status == InstanceStatus.pending


# --- delete_instance ----------------------------------------------------------


def test_delete_instance_calls_client_with_derived_namespace() -> None:
    """Delete derives the namespace and asks the client to remove that name."""
    client = _FakeClient()

    result = delete_instance(client, "acme", "db1")

    assert client.delete_calls == [("tenant-acme", "db1")]
    assert result is None


def test_delete_instance_rejects_unsanitizable_tenant_before_cluster_call() -> None:
    """An unsanitizable tenant id is rejected with a 422 before any delete call."""
    client = _FakeClient()

    with pytest.raises(HTTPException) as exc_info:
        delete_instance(client, "___", "db1")
    assert exc_info.value.status_code == 422
    # The invalid tenant is caught before we ever hit the cluster.
    assert client.delete_calls == []


# --- update_instance ----------------------------------------------------------


def test_update_instance_patches_only_the_set_allowed_field() -> None:
    """The patch body carries just ``replicas`` and the mapped response comes back."""
    client = _FakeClient(patched={"status": {"conditions": [{"type": "Ready", "status": "True"}]}})
    req = UpdateInstanceRequest(spec={"replicas": 3})

    result = update_instance(client, "acme", "db1", req)

    assert client.patch_calls == [("tenant-acme", "db1", {"spec": {"replicas": 3}})]
    assert result.id == "acme/db1"
    assert result.namespace == "tenant-acme"
    assert result.status == InstanceStatus.ready


def test_update_instance_rejects_storage_only_patch_before_cluster_call() -> None:
    """A request that sets only ``storage_size`` is rejected 422, cluster untouched."""
    client = _FakeClient()
    req = UpdateInstanceRequest(spec={"storage_size": "2Gi"})

    with pytest.raises(HTTPException) as exc_info:
        update_instance(client, "acme", "db1", req)
    assert exc_info.value.status_code == 422
    assert client.patch_calls == []


def test_update_instance_rejects_storage_with_replicas_before_cluster_call() -> None:
    """Sending ``storage_size`` alongside ``replicas`` is rejected, not silently dropped."""
    client = _FakeClient()
    req = UpdateInstanceRequest(spec={"replicas": 3, "storage_size": "10Gi"})

    with pytest.raises(HTTPException) as exc_info:
        update_instance(client, "acme", "db1", req)
    assert exc_info.value.status_code == 422
    assert client.patch_calls == []


def test_update_instance_rejects_empty_spec_before_cluster_call() -> None:
    """An empty spec asks for no supported change, so it is rejected 422 before patching."""
    client = _FakeClient()
    req = UpdateInstanceRequest(spec={})

    with pytest.raises(HTTPException) as exc_info:
        update_instance(client, "acme", "db1", req)
    assert exc_info.value.status_code == 422
    assert client.patch_calls == []


def test_update_instance_rejects_unsanitizable_tenant_before_cluster_call() -> None:
    """An unsanitizable tenant id is rejected 422 before any patch call."""
    client = _FakeClient()
    req = UpdateInstanceRequest(spec={"replicas": 2})

    with pytest.raises(HTTPException) as exc_info:
        update_instance(client, "___", "db1", req)
    assert exc_info.value.status_code == 422
    assert client.patch_calls == []


def test_update_instance_reflects_patched_cr_status() -> None:
    """The returned response derives its status live from the patched CR."""
    client = _FakeClient(patched={"status": {"conditions": [{"type": "Ready", "status": "False"}]}})
    req = UpdateInstanceRequest(spec={"replicas": 2})

    result = update_instance(client, "acme", "db1", req)

    assert result.status == InstanceStatus.pending


# --- list_instances -----------------------------------------------------------


class _FakeListClient:
    """A stand-in for ``MariaDBClient`` that records the selector it was asked for.

    ``list_instances`` is the only method these tests drive, so this fake records
    the label selector it was called with (for asserting selector construction)
    and returns whatever canned resources the test configured.
    """

    def __init__(self, items: list[dict]) -> None:
        self._items = items
        self.selectors: list[str] = []

    def list_mariadb(self, label_selector: str) -> list[dict]:
        self.selectors.append(label_selector)
        return self._items


def _listed_cr(tenant: str, name: str, *, ready: bool = False) -> dict:
    """Build a minimal listed ``MariaDB`` resource with the labels a list returns.

    Mirrors the shape ``list_cluster_custom_object`` yields per item: metadata
    with the tenant label and a namespace, plus an optional Ready condition.
    """
    conditions = [{"type": "Ready", "status": "True"}] if ready else []
    return {
        "metadata": {
            "name": name,
            "namespace": f"tenant-{tenant}",
            "labels": {MANAGED_BY_LABEL: MANAGED_BY_VALUE, TENANT_LABEL: tenant},
        },
        "status": {"conditions": conditions},
    }


def test_list_instances_unfiltered_selector_is_managed_by_only() -> None:
    """With no tenant filter, the selector constrains to managed-by resources only."""
    client = _FakeListClient([])

    list_instances(client)

    assert client.selectors == [f"{MANAGED_BY_LABEL}={MANAGED_BY_VALUE}"]


def test_list_instances_filtered_selector_appends_sanitized_tenant() -> None:
    """A tenant filter appends the tenant label using the sanitized value."""
    client = _FakeListClient([])

    list_instances(client, tenant_id="Acme_Corp")

    expected = f"{MANAGED_BY_LABEL}={MANAGED_BY_VALUE},{TENANT_LABEL}=acme-corp"
    assert client.selectors == [expected]


def test_list_instances_maps_each_item() -> None:
    """Each listed resource maps to the right id/tenant/name/namespace/status."""
    client = _FakeListClient([_listed_cr("acme", "db1", ready=True)])

    (result,) = list_instances(client)

    assert result.id == "acme/db1"
    assert result.tenant_id == "acme"
    assert result.name == "db1"
    assert result.namespace == "tenant-acme"
    assert result.status == InstanceStatus.ready


def test_list_instances_sorts_by_tenant_then_name() -> None:
    """Results come back sorted by (tenant, name) regardless of API-server order."""
    client = _FakeListClient(
        [
            _listed_cr("beta", "db2"),
            _listed_cr("acme", "db2"),
            _listed_cr("acme", "db1"),
        ]
    )

    results = list_instances(client)

    assert [(r.tenant_id, r.name) for r in results] == [
        ("acme", "db1"),
        ("acme", "db2"),
        ("beta", "db2"),
    ]


@pytest.mark.parametrize("bad_tenant", ["___", "a,b", "a=b"])
def test_list_instances_rejects_unsanitizable_tenant_filter(bad_tenant: str) -> None:
    """An unsanitizable tenant filter is rejected with a 422 before any list call."""
    client = _FakeListClient([])

    with pytest.raises(HTTPException) as exc_info:
        list_instances(client, tenant_id=bad_tenant)
    assert exc_info.value.status_code == 422
    # The invalid filter is caught before we ever hit the cluster.
    assert client.selectors == []


# --- ensure_namespace client primitive ---------------------------------------


def test_ensure_namespace_swallows_already_exists(monkeypatch: pytest.MonkeyPatch) -> None:
    """A 409 (namespace already exists) is treated as success — no error raised."""
    calls: list[object] = []

    class _FakeCoreApi:
        def create_namespace(self, body: object, **kwargs: object) -> None:
            calls.append(body)
            raise ApiException(status=409, reason="AlreadyExists")

    client = _make_client_with_core_api(monkeypatch, _FakeCoreApi())

    # Must not raise: an existing namespace is exactly the desired end state.
    client.ensure_namespace("tenant-acme")
    assert len(calls) == 1


def test_ensure_namespace_propagates_other_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    """Any non-409 API error propagates so genuine failures aren't hidden."""

    class _FakeCoreApi:
        def create_namespace(self, body: object, **kwargs: object) -> None:
            raise ApiException(status=403, reason="Forbidden")

    client = _make_client_with_core_api(monkeypatch, _FakeCoreApi())

    with pytest.raises(ApiException) as exc_info:
        client.ensure_namespace("tenant-acme")
    assert exc_info.value.status == 403


def _make_client_with_core_api(monkeypatch: pytest.MonkeyPatch, core_api: object):
    """Build a ``MariaDBClient`` without touching a cluster, with a fake core API.

    The real constructor loads cluster config and builds live API handles, so we
    stub the config load and the two API classes it instantiates. The returned
    client's ``ensure_namespace`` then drives the supplied fake core API.
    """
    from app import k8s

    monkeypatch.setattr(k8s, "load_cluster_config", lambda: None)
    monkeypatch.setattr(k8s.client, "CustomObjectsApi", lambda: object())
    monkeypatch.setattr(k8s.client, "CoreV1Api", lambda: core_api)
    return k8s.MariaDBClient()


def _make_client_with_custom_objects_api(monkeypatch: pytest.MonkeyPatch, custom_api: object):
    """Build a ``MariaDBClient`` without touching a cluster, with a fake objects API.

    Like ``_make_client_with_core_api`` but injects a fake ``CustomObjectsApi``,
    so a test can drive the ``MariaDB`` primitives (create/get/patch/…) without a
    live cluster and assert on how the underlying Kubernetes call was made.
    """
    from app import k8s

    monkeypatch.setattr(k8s, "load_cluster_config", lambda: None)
    monkeypatch.setattr(k8s.client, "CustomObjectsApi", lambda: custom_api)
    monkeypatch.setattr(k8s.client, "CoreV1Api", lambda: object())
    return k8s.MariaDBClient()


# --- patch_mariadb client primitive -------------------------------------------


def test_patch_mariadb_forwards_body_and_returns_patched(monkeypatch: pytest.MonkeyPatch) -> None:
    """The primitive forwards the merge-patch body and returns the patched resource."""
    calls: list[dict] = []
    patched = {"spec": {"replicas": 3}}

    class _FakeCustomApi:
        def patch_namespaced_custom_object(self, **kwargs: object) -> dict:
            calls.append(kwargs)
            return patched

    client = _make_client_with_custom_objects_api(monkeypatch, _FakeCustomApi())

    result = client.patch_mariadb("tenant-acme", "db1", {"spec": {"replicas": 3}})

    assert result is patched
    (call,) = calls
    assert call["namespace"] == "tenant-acme"
    assert call["name"] == "db1"
    assert call["body"] == {"spec": {"replicas": 3}}


def test_patch_mariadb_propagates_api_exception(monkeypatch: pytest.MonkeyPatch) -> None:
    """A not-found (or any) ``ApiException`` propagates unchanged for the error layer."""

    class _FakeCustomApi:
        def patch_namespaced_custom_object(self, **kwargs: object) -> dict:
            raise ApiException(status=404, reason="NotFound")

    client = _make_client_with_custom_objects_api(monkeypatch, _FakeCustomApi())

    with pytest.raises(ApiException) as exc_info:
        client.patch_mariadb("tenant-acme", "missing", {"spec": {"replicas": 2}})
    assert exc_info.value.status == 404


# --- UpdateInstanceRequest schema ---------------------------------------------


def test_update_spec_omitted_fields_are_unset() -> None:
    """A field the caller omits is absent from ``model_fields_set`` (not defaulted)."""
    req = UpdateInstanceRequest(spec={"replicas": 3})

    assert req.spec.replicas == 3
    # Only ``replicas`` was supplied, so the service can tell it apart from a
    # field the caller never mentioned.
    assert req.spec.model_fields_set == {"replicas"}
    assert "storage_size" not in req.spec.model_fields_set


def test_update_spec_empty_sets_nothing() -> None:
    """An empty spec leaves every field unset, so the service sees no change asked."""
    req = UpdateInstanceRequest(spec={})

    assert req.spec.model_fields_set == set()
    assert req.spec.replicas is None
    assert req.spec.storage_size is None


def test_update_spec_rejects_out_of_range_replicas() -> None:
    """The same 1–5 replicas bound as on create is enforced on update."""
    with pytest.raises(ValidationError):
        UpdateInstanceRequest(spec={"replicas": 6})


# --- lazy cluster connection ---------------------------------------------------


def test_client_construction_does_not_load_cluster_config(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Building a client touches nothing; the first call connects once and is reused."""
    from app import k8s

    loads: list[int] = []
    custom_api = object()
    monkeypatch.setattr(k8s, "load_cluster_config", lambda: loads.append(1))
    monkeypatch.setattr(k8s.client, "CustomObjectsApi", lambda: custom_api)
    monkeypatch.setattr(k8s.client, "CoreV1Api", lambda: object())

    mariadb_client = k8s.MariaDBClient()
    assert loads == []

    assert mariadb_client._api is custom_api
    assert mariadb_client._api is custom_api
    assert loads == [1]


def test_failed_connection_is_not_cached(monkeypatch: pytest.MonkeyPatch) -> None:
    """If loading the configuration fails, the next call tries again."""
    from kubernetes.config.config_exception import ConfigException

    from app import k8s

    attempts: list[int] = []

    def flaky_loader() -> None:
        attempts.append(1)
        if len(attempts) == 1:
            raise ConfigException("not yet")

    monkeypatch.setattr(k8s, "load_cluster_config", flaky_loader)
    monkeypatch.setattr(k8s.client, "CustomObjectsApi", lambda: object())
    monkeypatch.setattr(k8s.client, "CoreV1Api", lambda: object())
    mariadb_client = k8s.MariaDBClient()

    with pytest.raises(ConfigException):
        mariadb_client._api
    assert mariadb_client._api is not None
    assert len(attempts) == 2


def test_real_loader_with_missing_kubeconfig_raises_config_exception(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With no in-cluster environment and a missing kubeconfig, loading fails cleanly.

    This pins down the exception type the 503 mapping relies on.
    """
    from kubernetes.config.config_exception import ConfigException

    from app import k8s
    from app.config import get_settings

    monkeypatch.delenv("KUBERNETES_SERVICE_HOST", raising=False)
    monkeypatch.setenv("MARIADB_API_KUBECONFIG", "/nonexistent/kubeconfig")
    get_settings.cache_clear()
    try:
        with pytest.raises(ConfigException):
            k8s.load_cluster_config()
    finally:
        get_settings.cache_clear()
