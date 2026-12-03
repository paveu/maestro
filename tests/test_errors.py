"""Tests for the structured error contract.

These run everywhere — they need no cluster — so they always execute in
continuous integration. The Kubernetes client the instance routes depend on is
replaced with a mock that raises the ``ApiException`` a real operator would, so
the operator-error mapping is exercised through a real HTTP request without an
API server.

Together they lock in two things for every failure the API can produce:

- the body is always the same ``{"code", "message"}`` shape, and
- nothing internal (a raw Kubernetes error body, pydantic's field-level
  validation detail, or an unexpected exception's own text) ever leaks into
  that body.
"""

from collections.abc import Iterator

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from kubernetes.client.rest import ApiException

from app.config import get_settings
from app.errors import (
    ErrorResponse,
    map_operator_status,
    register_exception_handlers,
)
from app.main import app
from app.routes.instances import get_client

# Re-raising server exceptions would let an unhandled error escape into the test
# instead of being turned into a response, which is exactly the path the
# catch-all handler exists to cover. Turning that off makes the client behave
# like a real deployment, where the handler runs and returns a 500 body.
client = TestClient(app, raise_server_exceptions=False)

CONFIGURED_TOKEN = "s3cret-token"
AUTH_HEADER = {"Authorization": f"Bearer {CONFIGURED_TOKEN}"}

# A protected route to drive operator errors through. A get reads an instance
# live from the (faked) client, so a fake that raises on get lets us exercise
# the operator-error mapping end-to-end through a real request.
PROTECTED_PATH = "/instances/acme/db1"

# Fragments of the internal detail a real API-server error carries — the reason
# text and the raw ``.body``. Neither may ever appear in a caller-facing body.
OPERATOR_REASON_MARKER = "raw operator reason detail"
OPERATOR_BODY_MARKER = "raw Kubernetes API server detail"


class _RaisingClient:
    """A fake ``MariaDBClient`` whose get raises a synthetic operator error.

    The synthetic error carries a recognizable reason and ``.body`` — the kind
    of internal detail a real API-server error holds — so a test can prove none
    of it leaks into the structured response.
    """

    def __init__(self, status: int) -> None:
        self._status = status

    def get_mariadb(self, namespace: str, name: str) -> dict:
        error = ApiException(status=self._status, reason=OPERATOR_REASON_MARKER)
        error.body = f'{{"kind":"Status","message":"{OPERATOR_BODY_MARKER}"}}'
        raise error


@pytest.fixture
def configured_token(monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    """Configure a known Bearer token for the duration of one test.

    Mirrors the auth tests: set the environment variable the settings read from,
    clear the cached settings so the value takes effect, and clear it again on
    teardown so it can't leak into the next test.
    """
    monkeypatch.setenv("MARIADB_API_TOKEN", CONFIGURED_TOKEN)
    get_settings.cache_clear()
    yield CONFIGURED_TOKEN
    get_settings.cache_clear()


@pytest.fixture
def raising_client() -> Iterator[type]:
    """Provide a factory to override the route client with a raising fake.

    Yields a helper that installs a ``_RaisingClient`` for a chosen upstream
    status; the override is removed on teardown.
    """

    def install(status: int) -> None:
        app.dependency_overrides[get_client] = lambda: _RaisingClient(status)

    yield install
    app.dependency_overrides.pop(get_client, None)


def _assert_is_error_body(payload: object) -> None:
    """Assert a response body is exactly the structured error shape.

    It must have precisely the two fields ``code`` and ``message`` (no more), and
    must validate against the :class:`ErrorResponse` model that also drives the
    OpenAPI schema.
    """
    assert isinstance(payload, dict)
    assert set(payload) == {"code", "message"}
    # Round-trips through the model, proving the body matches the declared shape.
    ErrorResponse.model_validate(payload)


def test_auth_401_body_is_reshaped_with_header_preserved(
    configured_token: str,
) -> None:
    """A missing token yields the structured 401 body — and keeps its header.

    The body must be the ``{"code", "message"}`` shape rather than FastAPI's
    default ``{"detail": ...}``, and the response must still carry
    ``WWW-Authenticate: Bearer``, which is part of the 401 HTTP contract and is
    easy to lose when reshaping the body.
    """
    response = client.get(PROTECTED_PATH)

    assert response.status_code == 401
    payload = response.json()
    _assert_is_error_body(payload)
    assert payload["code"] == "unauthorized"
    assert response.headers["WWW-Authenticate"] == "Bearer"


def test_validation_error_is_reshaped_without_leaking_internals(
    configured_token: str,
) -> None:
    """A bad request body yields a generic 422, not pydantic internals.

    ``replicas`` below the allowed minimum drives a request-validation failure.
    The response must be the structured body with a generic message — none of
    pydantic's per-field detail (which names the field and echoes the input) may
    appear.
    """
    response = client.post(
        "/instances",
        headers=AUTH_HEADER,
        json={"name": "db1", "tenant_id": "acme", "spec": {"replicas": 0}},
    )

    assert response.status_code == 422
    payload = response.json()
    _assert_is_error_body(payload)
    assert payload["code"] == "validation_error"
    # pydantic's default detail names the offending field and echoes the input;
    # neither should be present in our generic message.
    assert "replicas" not in payload["message"]


@pytest.mark.parametrize("status", [404, 409])
def test_operator_passthrough_status_is_preserved(
    configured_token: str, raising_client, status: int
) -> None:
    """Caller-meaningful upstream statuses are surfaced unchanged.

    A 404 or 409 from the Kubernetes API server tells the caller "not found" or
    "conflict" — safe to pass through — while the raw upstream detail is kept
    out of the body.
    """
    raising_client(status)

    response = client.get(PROTECTED_PATH, headers=AUTH_HEADER)

    assert response.status_code == status
    payload = response.json()
    _assert_is_error_body(payload)
    # Neither the synthetic error's reason text nor its raw ``.body`` (the kind
    # of detail a real API-server error carries) may leak into any part of the
    # caller's response.
    assert OPERATOR_REASON_MARKER not in response.text
    assert OPERATOR_BODY_MARKER not in response.text


@pytest.mark.parametrize("status", [500, 503, 418])
def test_operator_unsafe_status_collapses_to_502(
    configured_token: str, raising_client, status: int
) -> None:
    """Upstream 5xx / unrecognized statuses collapse to 502.

    We must not surface an upstream server error (or an unknown status) as-is;
    it becomes a 502 ("an upstream service we depend on failed") with the
    structured body.
    """
    raising_client(status)

    response = client.get(PROTECTED_PATH, headers=AUTH_HEADER)

    assert response.status_code == 502
    payload = response.json()
    _assert_is_error_body(payload)
    assert payload["code"] == "upstream_error"
    assert OPERATOR_REASON_MARKER not in response.text
    assert OPERATOR_BODY_MARKER not in response.text


def test_catch_all_returns_generic_500_without_leaking_exception_text() -> None:
    """An unexpected exception yields a generic 500 with nothing leaked.

    A throwaway app with the handlers registered gets a route that raises a
    plain exception carrying a recognizable secret string. The response must be
    a structured 500 whose message does not contain that string — the real
    exception is logged server-side, never returned.
    """
    secret_marker = "super-secret-internal-detail-42"
    throwaway = FastAPI()
    register_exception_handlers(throwaway)

    @throwaway.get("/boom")
    def boom() -> None:
        raise RuntimeError(secret_marker)

    local_client = TestClient(throwaway, raise_server_exceptions=False)
    response = local_client.get("/boom")

    assert response.status_code == 500
    payload = response.json()
    _assert_is_error_body(payload)
    assert payload["code"] == "internal_error"
    assert secret_marker not in payload["message"]


def test_map_operator_status_handles_missing_and_odd_statuses() -> None:
    """The status mapping never crashes on a missing or non-integer status.

    The Kubernetes client leaves the status ``None`` when an exception is built
    without an HTTP response; any such missing/odd value must map to 502 rather
    than raise.
    """
    assert map_operator_status(None) == 502
    assert map_operator_status("weird") == 502
    assert map_operator_status(500) == 502
    assert map_operator_status(404) == 404


# --- cluster configuration missing --------------------------------------------


@pytest.fixture
def no_cluster_config(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Make loading the cluster configuration fail, with the real client in place.

    No ``get_client`` override is installed, so the routes build a real
    ``MariaDBClient``. Its configuration loader is replaced with one that raises
    ``ConfigException`` (what happens on a machine with no cluster), and counts
    its calls so a test can prove the cluster was never consulted.
    """
    from kubernetes.config.config_exception import ConfigException

    from app import k8s

    calls: list[int] = []

    def failing_loader() -> None:
        calls.append(1)
        raise ConfigException("kubeconfig at /secret/path/config is missing")

    monkeypatch.setattr(k8s, "load_cluster_config", failing_loader)
    app.dependency_overrides.pop(get_client, None)
    return calls


def test_invalid_body_is_422_even_without_cluster_config(
    configured_token: str, no_cluster_config: list[int]
) -> None:
    """Request validation wins over the cluster: a bad body is always a 422."""
    response = client.post(
        "/instances",
        headers=AUTH_HEADER,
        json={"name": "db1", "tenant_id": "acme", "spec": {"replicas": 0}},
    )

    assert response.status_code == 422
    assert response.json()["code"] == "validation_error"
    assert no_cluster_config == []


def test_valid_request_without_cluster_config_is_503_cluster_unavailable(
    configured_token: str, no_cluster_config: list[int]
) -> None:
    """A valid request with no usable cluster configuration is a structured 503.

    The loader's own message (which can contain file paths) must not leak.
    """
    response = client.get(PROTECTED_PATH, headers=AUTH_HEADER)

    assert response.status_code == 503
    payload = response.json()
    _assert_is_error_body(payload)
    assert payload["code"] == "cluster_unavailable"
    assert "/secret/path" not in response.text
    assert no_cluster_config == [1]


def test_missing_token_is_401_before_cluster_config_is_touched(
    configured_token: str, no_cluster_config: list[int]
) -> None:
    """Auth still answers first: no token is a 401 and the cluster is never consulted."""
    response = client.get(PROTECTED_PATH)

    assert response.status_code == 401
    assert no_cluster_config == []
