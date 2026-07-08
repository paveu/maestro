"""Tests for the static Bearer token gate.

These run everywhere — they need no cluster — so they always execute in
continuous integration. They exercise every branch of the gate through a real
protected route (``GET /instances/{tenant_id}/{name}``), plus confirm the
liveness probe stays open.

The gate rejects before any handler runs, so the rejection tests never reach the
Kubernetes client. The one accepting test overrides the client dependency with a
fake so it can reach the handler without a cluster.

The configured token comes from application settings, which are cached. Each
test sets the ``MARIADB_API_TOKEN`` environment variable and clears that cache
so the gate sees the value the test intends.
"""

import asyncio
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import app
from app.routes.instances import get_client

client = TestClient(app)

CONFIGURED_TOKEN = "s3cret-token"

# A real protected route to drive the gate through. Any request that clears the
# gate reads this instance; the path values are arbitrary — the gate runs before
# the handler, so rejection tests never depend on the instance existing.
PROTECTED_PATH = "/instances/acme/db1"

# What a cleared-gate read returns from the (faked) client: a resource with no
# status yet, which the service maps to a valid response body.
_FETCHED_CR: dict = {}


class _FakeClient:
    """Minimal stand-in for ``MariaDBClient`` for the one accepting test."""

    def get_mariadb(self, namespace: str, name: str) -> dict:
        return _FETCHED_CR


@pytest.fixture
def configured_token(monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    """Configure a known Bearer token for the duration of one test.

    Sets the environment variable the settings read from, then clears the
    settings cache so the new value takes effect. The cache is cleared again on
    teardown so a stale value can't leak into the next test.
    """
    monkeypatch.setenv("MARIADB_API_TOKEN", CONFIGURED_TOKEN)
    get_settings.cache_clear()
    yield CONFIGURED_TOKEN
    get_settings.cache_clear()


@pytest.fixture
def unconfigured_token(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Ensure no Bearer token is configured for the duration of one test."""
    monkeypatch.delenv("MARIADB_API_TOKEN", raising=False)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_missing_authorization_header_is_rejected(configured_token: str) -> None:
    """A request with no ``Authorization`` header is rejected with 401."""
    response = client.get(PROTECTED_PATH)

    assert response.status_code == 401


def test_malformed_authorization_header_is_rejected(configured_token: str) -> None:
    """A header that is not ``Bearer <token>`` is rejected with 401.

    Covers both a non-Bearer scheme and a Bearer scheme with an empty token.
    """
    non_bearer = client.get(
        PROTECTED_PATH,
        headers={"Authorization": f"Basic {configured_token}"},
    )
    empty_token = client.get(
        PROTECTED_PATH,
        headers={"Authorization": "Bearer "},
    )

    assert non_bearer.status_code == 401
    assert empty_token.status_code == 401


def test_wrong_token_is_rejected(configured_token: str) -> None:
    """A well-formed Bearer header carrying the wrong token is rejected."""
    response = client.get(
        PROTECTED_PATH,
        headers={"Authorization": "Bearer not-the-right-token"},
    )

    assert response.status_code == 401


def test_correct_token_is_accepted(configured_token: str) -> None:
    """The configured token reaches the handler and gets a 200 body.

    The Kubernetes client is faked so the handler can complete without a cluster;
    the point of this test is that the gate lets the request through, not what
    the instance looks like.
    """
    app.dependency_overrides[get_client] = lambda: _FakeClient()
    try:
        response = client.get(
            PROTECTED_PATH,
            headers={"Authorization": f"Bearer {configured_token}"},
        )
    finally:
        app.dependency_overrides.pop(get_client, None)

    assert response.status_code == 200
    assert response.json()["id"] == "acme/db1"


def test_healthz_is_open_without_a_token(configured_token: str) -> None:
    """The liveness probe stays reachable with no token, even when one is set."""
    response = client.get("/healthz")

    assert response.status_code == 200


def test_unconfigured_token_fails_closed(unconfigured_token: None) -> None:
    """With no token configured, a protected route rejects every request.

    A valid-looking Bearer header must still be rejected, because the gate fails
    closed rather than leaving the route open when misconfigured.
    """
    response = client.get(
        PROTECTED_PATH,
        headers={"Authorization": "Bearer anything"},
    )

    assert response.status_code == 401


def test_non_ascii_token_is_rejected_cleanly(configured_token: str) -> None:
    """A token with non-ASCII bytes is rejected with 401, not a 500 crash.

    HTTP headers are decoded as latin-1, so a client can put non-ASCII
    characters in the Authorization header. The token comparison must handle
    those without raising, returning a clean 401 like any other wrong token.

    ``TestClient`` refuses to send non-ASCII header values (it enforces ASCII on
    the client side), so this drives the app directly through its ASGI interface
    with the raw header bytes a real server would deliver.
    """
    messages: list[dict] = []

    async def receive() -> dict:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: dict) -> None:
        messages.append(message)

    scope = {
        "type": "http",
        "method": "GET",
        "path": PROTECTED_PATH,
        "query_string": b"",
        # 0xe9 is "é" in latin-1 — a valid header byte that is not ASCII.
        "headers": [(b"authorization", b"Bearer caf\xe9")],
        "server": ("testserver", 80),
        "scheme": "http",
        "client": ("testclient", 12345),
    }

    asyncio.run(app(scope, receive, send))

    start = next(m for m in messages if m["type"] == "http.response.start")
    assert start["status"] == 401
