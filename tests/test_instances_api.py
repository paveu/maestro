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

    def __init__(self, *, created: dict | None = None, fetched: dict | None = None) -> None:
        self._created = created if created is not None else PENDING_CR
        self._fetched = fetched if fetched is not None else PENDING_CR
        self.ensured_namespaces: list[str] = []
        self.create_calls: list[tuple[str, dict]] = []
        self.get_calls: list[tuple[str, str]] = []
        self.create_exception: Exception | None = None
        self.get_exception: Exception | None = None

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


def test_create_duplicate_name_surfaces_structured_409(
    configured_token: str, fake_client: _FakeClient
) -> None:
    """A duplicate-name conflict from the operator becomes a structured 409.

    The mock client raises the 409 ``ApiException`` the operator would raise when
    the resource name is already taken; the error contract surfaces it as a
    structured 409 — this route now carries the operator-error-mapping coverage
    that a temporary probe route used to.
    """
    fake_client.create_exception = ApiException(status=409, reason="AlreadyExists")

    response = client.post(
        "/instances",
        headers=AUTH_HEADER,
        json={"name": "db1", "tenant_id": "acme"},
    )

    assert response.status_code == 409
    assert set(response.json()) == {"code", "message"}
    assert response.json()["code"] == "conflict"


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
