"""Tests for the structured error contract.

These run everywhere — they need no cluster — so they always execute in
continuous integration. A synthetic Kubernetes error is raised through the
temporary ``/error-check`` probe, so no real API server is involved.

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

from app.config import get_settings
from app.errors import (
    ErrorResponse,
    map_operator_status,
    register_exception_handlers,
)
from app.main import app

# Re-raising server exceptions would let an unhandled error escape into the test
# instead of being turned into a response, which is exactly the path the
# catch-all handler exists to cover. Turning that off makes the client behave
# like a real deployment, where the handler runs and returns a 500 body.
client = TestClient(app, raise_server_exceptions=False)

CONFIGURED_TOKEN = "s3cret-token"

# A fragment of the raw error detail the probe route attaches to its synthetic
# Kubernetes error's ``.body`` — the kind of internal detail a real API-server
# error carries. It must never appear in any caller-facing response.
OPERATOR_BODY_MARKER = "raw Kubernetes API server detail"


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
    response = client.get("/auth-check")

    assert response.status_code == 401
    payload = response.json()
    _assert_is_error_body(payload)
    assert payload["code"] == "unauthorized"
    assert response.headers["WWW-Authenticate"] == "Bearer"


def test_validation_error_is_reshaped_without_leaking_internals() -> None:
    """A bad query parameter yields a generic 422, not pydantic internals.

    The probe's ``status`` parameter is typed as an integer; sending a
    non-integer drives a request-validation failure. The response must be the
    structured body with a generic message — none of pydantic's per-field
    detail (which mentions the field name and the raw input) may appear.
    """
    response = client.get("/error-check", params={"status": "not-an-int"})

    assert response.status_code == 422
    payload = response.json()
    _assert_is_error_body(payload)
    assert payload["code"] == "validation_error"
    # pydantic's default detail names the offending field and echoes the input;
    # neither should be present in our generic message.
    assert "status" not in payload["message"]
    assert "not-an-int" not in payload["message"]


@pytest.mark.parametrize("status", [404, 409])
def test_operator_passthrough_status_is_preserved(status: int) -> None:
    """Caller-meaningful upstream statuses are surfaced unchanged.

    A 404 or 409 from the Kubernetes API server tells the caller "not found" or
    "conflict" — safe to pass through — while the raw upstream detail is kept
    out of the body.
    """
    response = client.get("/error-check", params={"status": status})

    assert response.status_code == status
    payload = response.json()
    _assert_is_error_body(payload)
    # Neither the synthetic error's reason text nor its raw ``.body`` (the kind
    # of detail a real API-server error carries) may leak into any part of the
    # caller's response.
    assert "Synthetic operator error" not in payload["message"]
    assert OPERATOR_BODY_MARKER not in response.text


@pytest.mark.parametrize("status", [500, 503, 418])
def test_operator_unsafe_status_collapses_to_502(status: int) -> None:
    """Upstream 5xx / unrecognized statuses collapse to 502.

    We must not surface an upstream server error (or an unknown status) as-is;
    it becomes a 502 ("an upstream service we depend on failed") with the
    structured body.
    """
    response = client.get("/error-check", params={"status": status})

    assert response.status_code == 502
    payload = response.json()
    _assert_is_error_body(payload)
    assert payload["code"] == "upstream_error"
    assert "Synthetic operator error" not in payload["message"]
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
