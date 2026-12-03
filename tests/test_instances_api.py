"""Route-level tests for the instance API.

These need no cluster: the Kubernetes client the routes depend on is replaced
with a mock via FastAPI's dependency override, so the full HTTP surface — the
happy paths, the auth gate, request validation, and the operator-error paths —
is exercised in continuous integration on every change.

The configured Bearer token comes from application settings, which are cached.
Each test sets ``MARIADB_API_TOKEN`` and clears that cache so the gate sees the
value the test intends.
"""

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from kubernetes.client.rest import ApiException

from app.config import get_settings
from app.main import app
from app.routes.instances import get_client

# Server exceptions are turned into responses (not re-raised) so the structured
# error handlers run, matching how a real deployment behaves.
client = TestClient(app, raise_server_exceptions=False)

CONFIGURED_TOKEN = "s3cret-token"
AUTH_HEADER = {"Authorization": f"Bearer {CONFIGURED_TOKEN}"}

# A ``MariaDB`` resource as the operator would return it right after create:
# a Ready condition that is not yet True, so the mapped status is Pending.
PENDING_CR = {
    "status": {"conditions": [{"type": "Ready", "status": "False", "reason": "Reconciling"}]}
}

# The same resource once the operator reports it is up and serving.
READY_CR = {"status": {"conditions": [{"type": "Ready", "status": "True"}]}}


class _FakeClient:
    """A stand-in for ``MariaDBClient`` recording calls and returning canned data.

    Tests configure the resource returned by create/get and optionally an
    exception to raise, then assert on the recorded call arguments. This keeps
    the route tests entirely cluster-free.
    """

    def __init__(
        self,
        *,
        created: dict | None = None,
        fetched: dict | None = None,
        listed: list[dict] | None = None,
        patched: dict | None = None,
    ) -> None:
        self._created = created if created is not None else PENDING_CR
        self._fetched = fetched if fetched is not None else PENDING_CR
        self._listed = listed if listed is not None else []
        self._patched = patched if patched is not None else PENDING_CR
        self.ensured_namespaces: list[str] = []
        self.create_calls: list[tuple[str, dict]] = []
        self.get_calls: list[tuple[str, str]] = []
        self.list_selectors: list[str] = []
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

    def list_mariadb(self, label_selector: str) -> list[dict]:
        self.list_selectors.append(label_selector)
        return self._listed

    def delete_mariadb(self, namespace: str, name: str) -> None:
        self.delete_calls.append((namespace, name))
        if self.delete_exception is not None:
            raise self.delete_exception

    def patch_mariadb(self, namespace: str, name: str, body: dict) -> dict:
        self.patch_calls.append((namespace, name, body))
        if self.patch_exception is not None:
            raise self.patch_exception
        return self._patched


@pytest.fixture
def configured_token(monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    """Configure a known Bearer token for the duration of one test.

    Sets the environment variable the settings read from, clears the cached
    settings so the value takes effect, and clears it again on teardown so it
    can't leak into the next test.
    """
    monkeypatch.setenv("MARIADB_API_TOKEN", CONFIGURED_TOKEN)
    get_settings.cache_clear()
    yield CONFIGURED_TOKEN
    get_settings.cache_clear()


@pytest.fixture
def fake_client() -> Iterator[_FakeClient]:
    """Override the route's Kubernetes client dependency with a fake.

    Yields the fake so a test can pre-load its canned resources / exception and
    assert on the calls it recorded. The override is removed on teardown so it
    can't affect other tests sharing the module-level client.
    """
    fake = _FakeClient()
    app.dependency_overrides[get_client] = lambda: fake
    yield fake
    app.dependency_overrides.pop(get_client, None)


# --- POST /instances ---------------------------------------------------------


def test_create_returns_201_with_instance_body(
    configured_token: str, fake_client: _FakeClient
) -> None:
    """A valid create returns 201 with the instance representation.

    Also asserts the service reached the client correctly: the namespace was
    ensured and the resource created in the derived tenant namespace with the
    requested name.
    """
    response = client.post(
        "/instances",
        headers=AUTH_HEADER,
        json={"name": "db1", "tenant_id": "acme", "spec": {"storage_size": "5Gi", "replicas": 2}},
    )

    assert response.status_code == 201
    body = response.json()
    assert body == {
        "id": "acme/db1",
        "tenant_id": "acme",
        "name": "db1",
        "namespace": "tenant-acme",
        "status": "Pending",
    }
    assert fake_client.ensured_namespaces == ["tenant-acme"]
    ((namespace, sent_body),) = fake_client.create_calls
    assert namespace == "tenant-acme"
    assert sent_body["metadata"]["name"] == "db1"
    assert sent_body["spec"]["replicas"] == 2
    assert sent_body["spec"]["storage"]["size"] == "5Gi"


def test_create_without_token_is_rejected_with_structured_401() -> None:
    """A create with no token is rejected with the structured 401 body.

    The rejection must carry ``WWW-Authenticate: Bearer`` (part of the 401 HTTP
    contract) and must never touch the client — this route now carries the
    auth-gate coverage that a temporary probe route used to.
    """
    response = client.post(
        "/instances",
        json={"name": "db1", "tenant_id": "acme"},
    )

    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"] == "Bearer"
    assert set(response.json()) == {"code", "message"}
    assert response.json()["code"] == "unauthorized"


def test_create_with_invalid_body_is_422_and_never_calls_client(
    configured_token: str, fake_client: _FakeClient
) -> None:
    """A body failing validation yields a structured 422 without a client call.

    ``replicas`` below the minimum is rejected by request validation before the
    handler runs, so the client is never touched.
    """
    response = client.post(
        "/instances",
        headers=AUTH_HEADER,
        json={"name": "db1", "tenant_id": "acme", "spec": {"replicas": 0}},
    )

    assert response.status_code == 422
    assert set(response.json()) == {"code", "message"}
    assert response.json()["code"] == "validation_error"
    assert fake_client.create_calls == []


def test_create_missing_name_is_422(configured_token: str, fake_client: _FakeClient) -> None:
    """Omitting the required ``name`` field yields a structured 422."""
    response = client.post(
        "/instances",
        headers=AUTH_HEADER,
        json={"tenant_id": "acme"},
    )

    assert response.status_code == 422
    assert response.json()["code"] == "validation_error"
    assert fake_client.create_calls == []


def test_create_invalid_name_is_422_and_never_calls_client(
    configured_token: str, fake_client: _FakeClient
) -> None:
    """A name that isn't a valid Kubernetes resource name yields a clean 422.

    Uppercase and other characters that can't form a DNS-1123 label are rejected
    locally, before any cluster call, rather than being left for the API server.
    """
    response = client.post(
        "/instances",
        headers=AUTH_HEADER,
        json={"name": "Bad_Name", "tenant_id": "acme"},
    )

    assert response.status_code == 422
    assert set(response.json()) == {"code", "message"}
    assert fake_client.create_calls == []


def _existing_cr(name: str = "db1", *, storage_size: str = "1Gi") -> dict:
    """The resource the cluster holds after an earlier create of ``name`` for ``acme``.

    Mirrors what create sends (labels, replicas, storage size) plus a field the
    operator fills in itself, so the retry path has to ignore extra fields.
    """
    return {
        "metadata": {
            "name": name,
            "namespace": "tenant-acme",
            "labels": {
                "app.kubernetes.io/managed-by": "maestro",
                "maestro/tenant": "acme",
            },
        },
        "spec": {
            "rootEmptyPassword": True,
            "replicas": 1,
            "storage": {"size": storage_size, "storageClassName": "standard"},
        },
        "status": {"conditions": [{"type": "Ready", "status": "True"}]},
    }


def test_create_retry_of_identical_request_returns_200_with_instance(
    configured_token: str, fake_client: _FakeClient
) -> None:
    """Retrying a create whose instance already exists as requested is a 200, not a 409."""
    fake_client.create_exception = ApiException(status=409, reason="AlreadyExists")
    fake_client._fetched = _existing_cr()

    response = client.post(
        "/instances",
        headers=AUTH_HEADER,
        json={"name": "db1", "tenant_id": "acme"},
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["id"] == "acme/db1"
    assert body["status"] == "Ready"
    assert fake_client.get_calls == [("tenant-acme", "db1")]


def test_create_with_different_config_on_taken_name_is_structured_409(
    configured_token: str, fake_client: _FakeClient
) -> None:
    """A taken name holding a different instance is a structured 409 naming the field.

    No raw Kubernetes detail is leaked; the message tells the caller which part
    of their request clashes with the existing instance.
    """
    fake_client.create_exception = ApiException(status=409, reason="AlreadyExists")
    fake_client._fetched = _existing_cr(storage_size="5Gi")

    response = client.post(
        "/instances",
        headers=AUTH_HEADER,
        json={"name": "db1", "tenant_id": "acme"},
    )

    assert response.status_code == 409
    payload = response.json()
    assert set(payload) == {"code", "message"}
    assert payload["code"] == "conflict"
    assert "storage size" in payload["message"]


def test_create_retry_without_token_is_401_and_touches_nothing(
    configured_token: str, fake_client: _FakeClient
) -> None:
    """The retry path is still behind the auth gate."""
    fake_client.create_exception = ApiException(status=409, reason="AlreadyExists")
    fake_client._fetched = _existing_cr()

    response = client.post("/instances", json={"name": "db1", "tenant_id": "acme"})

    assert response.status_code == 401
    assert fake_client.create_calls == []
    assert fake_client.get_calls == []


def test_openapi_documents_both_create_success_statuses() -> None:
    """The published contract shows 201 (created) and 200 (identical retry)."""
    responses = client.get("/openapi.json").json()["paths"]["/instances"]["post"]["responses"]

    assert {"200", "201"} <= set(responses)


# --- GET /instances/{tenant_id}/{name} ---------------------------------------


def test_get_returns_200_with_mapped_status(
    configured_token: str, fake_client: _FakeClient
) -> None:
    """A get returns 200 with the status mapped from the live resource."""
    response = client.get("/instances/acme/db1", headers=AUTH_HEADER)

    assert response.status_code == 200
    assert response.json() == {
        "id": "acme/db1",
        "tenant_id": "acme",
        "name": "db1",
        "namespace": "tenant-acme",
        "status": "Pending",
    }
    assert fake_client.get_calls == [("tenant-acme", "db1")]


def test_get_ready_instance_reports_ready(configured_token: str) -> None:
    """A resource the operator reports as Ready=True maps to a Ready status."""
    fake = _FakeClient(fetched=READY_CR)
    app.dependency_overrides[get_client] = lambda: fake
    try:
        response = client.get("/instances/acme/db1", headers=AUTH_HEADER)
    finally:
        app.dependency_overrides.pop(get_client, None)

    assert response.status_code == 200
    assert response.json()["status"] == "Ready"


def test_get_missing_instance_surfaces_structured_404(
    configured_token: str, fake_client: _FakeClient
) -> None:
    """A not-found instance surfaces as a structured 404 via the error contract."""
    fake_client.get_exception = ApiException(status=404, reason="NotFound")

    response = client.get("/instances/acme/missing", headers=AUTH_HEADER)

    assert response.status_code == 404
    assert set(response.json()) == {"code", "message"}
    assert response.json()["code"] == "not_found"


def test_get_without_token_is_rejected_with_structured_401() -> None:
    """A get with no token is rejected with the structured 401 body + header."""
    response = client.get("/instances/acme/db1")

    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"] == "Bearer"
    assert response.json()["code"] == "unauthorized"


# --- GET /instances ----------------------------------------------------------

# The label keys the list endpoint selects on, matching what create stamps.
_MANAGED_BY = "app.kubernetes.io/managed-by=maestro"
_TENANT_LABEL = "maestro/tenant"


def _listed_cr(tenant: str, name: str, cr: dict) -> dict:
    """Build a CR as the list call returns it: labels + metadata + status.

    A listed resource carries the sanitized tenant label, its name, and its
    namespace on ``metadata`` — the list endpoint derives each instance's
    identity from these rather than from any caller input.
    """
    return {
        "metadata": {
            "name": name,
            "namespace": f"tenant-{tenant}",
            "labels": {"app.kubernetes.io/managed-by": "maestro", _TENANT_LABEL: tenant},
        },
        **cr,
    }


def _override_client(fake: _FakeClient) -> None:
    """Point the route's client dependency at ``fake`` for one test."""
    app.dependency_overrides[get_client] = lambda: fake


def test_list_unfiltered_returns_200_with_mapped_instances(configured_token: str) -> None:
    """An unfiltered list returns 200 with every managed instance mapped.

    The selector must constrain to managed-by only (no tenant clause), and each
    returned resource maps to the envelope's per-instance shape.
    """
    fake = _FakeClient(
        listed=[
            _listed_cr("acme", "db1", PENDING_CR),
            _listed_cr("beta", "db2", READY_CR),
        ]
    )
    _override_client(fake)
    try:
        response = client.get("/instances", headers=AUTH_HEADER)
    finally:
        app.dependency_overrides.pop(get_client, None)

    assert response.status_code == 200
    assert response.json() == {
        "instances": [
            {
                "id": "acme/db1",
                "tenant_id": "acme",
                "name": "db1",
                "namespace": "tenant-acme",
                "status": "Pending",
            },
            {
                "id": "beta/db2",
                "tenant_id": "beta",
                "name": "db2",
                "namespace": "tenant-beta",
                "status": "Ready",
            },
        ]
    }
    assert fake.list_selectors == [_MANAGED_BY]


def test_list_filtered_by_tenant_appends_sanitized_label(configured_token: str) -> None:
    """``?tenant_id=acme`` narrows the result and the selector carries the label."""
    fake = _FakeClient(listed=[_listed_cr("acme", "db1", PENDING_CR)])
    _override_client(fake)
    try:
        response = client.get("/instances", params={"tenant_id": "acme"}, headers=AUTH_HEADER)
    finally:
        app.dependency_overrides.pop(get_client, None)

    assert response.status_code == 200
    assert [i["id"] for i in response.json()["instances"]] == ["acme/db1"]
    assert fake.list_selectors == [f"{_MANAGED_BY},{_TENANT_LABEL}=acme"]


def test_list_empty_result_returns_200_with_empty_envelope(configured_token: str) -> None:
    """A tenant with no matches returns 200 and an empty instances list, not 404."""
    fake = _FakeClient(listed=[])
    _override_client(fake)
    try:
        response = client.get("/instances", params={"tenant_id": "never-used"}, headers=AUTH_HEADER)
    finally:
        app.dependency_overrides.pop(get_client, None)

    assert response.status_code == 200
    assert response.json() == {"instances": []}


def test_list_unsanitizable_tenant_filter_is_structured_422(configured_token: str) -> None:
    """A ``tenant_id`` that sanitizes to nothing yields a structured 422.

    Underscores are rewritten to hyphens and then trimmed from the ends, so a
    value made only of underscores sanitizes to the empty string — it can't form
    a valid label. The list must reject it the same way create/get reject a bad
    tenant id — before ever calling the cluster.
    """
    fake = _FakeClient()
    _override_client(fake)
    try:
        response = client.get("/instances", params={"tenant_id": "___"}, headers=AUTH_HEADER)
    finally:
        app.dependency_overrides.pop(get_client, None)

    assert response.status_code == 422
    assert set(response.json()) == {"code", "message"}
    assert fake.list_selectors == []


def test_list_without_token_is_rejected_with_structured_401() -> None:
    """A list with no token is rejected with the structured 401 body + header.

    The client is never touched: the gate rejects the request before the handler
    runs, so no cluster read happens for an unauthenticated caller.
    """
    fake = _FakeClient()
    _override_client(fake)
    try:
        response = client.get("/instances")
    finally:
        app.dependency_overrides.pop(get_client, None)

    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"] == "Bearer"
    assert response.json()["code"] == "unauthorized"
    assert fake.list_selectors == []


# --- DELETE /instances/{tenant_id}/{name} ------------------------------------


def test_delete_returns_204_with_empty_body(
    configured_token: str, fake_client: _FakeClient
) -> None:
    """A successful delete returns 204 with no body and calls the client.

    The delete goes to the derived tenant namespace with the requested name, and
    a 204 No Content response carries no body since the resource is gone.
    """
    response = client.delete("/instances/acme/db1", headers=AUTH_HEADER)

    assert response.status_code == 204
    assert response.content == b""
    assert fake_client.delete_calls == [("tenant-acme", "db1")]


def test_delete_missing_instance_surfaces_structured_404(
    configured_token: str, fake_client: _FakeClient
) -> None:
    """A not-found instance surfaces as a structured 404 via the error contract."""
    fake_client.delete_exception = ApiException(status=404, reason="NotFound")

    response = client.delete("/instances/acme/missing", headers=AUTH_HEADER)

    assert response.status_code == 404
    assert set(response.json()) == {"code", "message"}
    assert response.json()["code"] == "not_found"


def test_delete_unsanitizable_tenant_is_422_and_never_calls_client(
    configured_token: str, fake_client: _FakeClient
) -> None:
    """A ``tenant_id`` that sanitizes to nothing yields a structured 422.

    A value made only of underscores sanitizes to the empty string and can't form
    a valid namespace, so it is rejected before any cluster call — matching how
    the create/get/list paths reject a bad tenant id.
    """
    response = client.delete("/instances/___/db1", headers=AUTH_HEADER)

    assert response.status_code == 422
    assert set(response.json()) == {"code", "message"}
    assert fake_client.delete_calls == []


def test_delete_without_token_is_rejected_with_structured_401(fake_client: _FakeClient) -> None:
    """A delete with no token is rejected with the structured 401 body + header.

    The client is never touched: the gate rejects the request before the handler
    runs, so no cluster call happens for an unauthenticated caller.
    """
    response = client.delete("/instances/acme/db1")

    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"] == "Bearer"
    assert response.json()["code"] == "unauthorized"
    assert fake_client.delete_calls == []


# --- PATCH /instances/{tenant_id}/{name} -------------------------------------


def test_update_returns_200_with_updated_instance(
    configured_token: str, fake_client: _FakeClient
) -> None:
    """A valid replicas patch returns 200 and sends the minimal merge-patch body.

    The recorded patch call must go to the derived tenant namespace with the
    requested name, carrying only the field the caller set — ``{"spec":
    {"replicas": N}}`` — and the response maps the status from the patched
    resource.
    """
    response = client.patch(
        "/instances/acme/db1",
        headers=AUTH_HEADER,
        json={"spec": {"replicas": 3}},
    )

    assert response.status_code == 200
    assert response.json() == {
        "id": "acme/db1",
        "tenant_id": "acme",
        "name": "db1",
        "namespace": "tenant-acme",
        "status": "Pending",
    }
    assert fake_client.patch_calls == [("tenant-acme", "db1", {"spec": {"replicas": 3}})]


def test_update_missing_instance_surfaces_structured_404(
    configured_token: str, fake_client: _FakeClient
) -> None:
    """A patch against a non-existent instance surfaces as a structured 404."""
    fake_client.patch_exception = ApiException(status=404, reason="NotFound")

    response = client.patch(
        "/instances/acme/missing",
        headers=AUTH_HEADER,
        json={"spec": {"replicas": 2}},
    )

    assert response.status_code == 404
    assert set(response.json()) == {"code", "message"}
    assert response.json()["code"] == "not_found"


def test_update_storage_only_is_422_and_never_calls_client(
    configured_token: str, fake_client: _FakeClient
) -> None:
    """A body that sets only ``storage_size`` is rejected 422 before any patch.

    Storage resize is not supported, so a request that asks for nothing else is a
    no-op we refuse — caught before the cluster is touched.
    """
    response = client.patch(
        "/instances/acme/db1",
        headers=AUTH_HEADER,
        json={"spec": {"storage_size": "2Gi"}},
    )

    assert response.status_code == 422
    assert set(response.json()) == {"code", "message"}
    assert fake_client.patch_calls == []


def test_update_empty_spec_is_422_and_never_calls_client(
    configured_token: str, fake_client: _FakeClient
) -> None:
    """An empty spec asks for no supported change, so it is rejected 422 without a call."""
    response = client.patch(
        "/instances/acme/db1",
        headers=AUTH_HEADER,
        json={"spec": {}},
    )

    assert response.status_code == 422
    assert set(response.json()) == {"code", "message"}
    assert fake_client.patch_calls == []


def test_update_without_token_is_rejected_with_structured_401(fake_client: _FakeClient) -> None:
    """A patch with no token is rejected with the structured 401 body + header.

    The client is never touched: the gate rejects the request before the handler
    runs, so no cluster call happens for an unauthenticated caller.
    """
    response = client.patch("/instances/acme/db1", json={"spec": {"replicas": 2}})

    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"] == "Bearer"
    assert response.json()["code"] == "unauthorized"
    assert fake_client.patch_calls == []
