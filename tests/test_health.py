"""Tests for the ``/healthz`` liveness endpoint.

These run everywhere — they need no cluster — so the suite always has a
non-skipped test, including in continuous integration.
"""

from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def test_healthz_returns_ok() -> None:
    """The liveness endpoint returns 200 with the expected payload shape.

    It always reports ``status: ok`` (the process is alive) and includes a
    boolean ``cluster_reachable`` flag. We only assert the flag's type, not its
    value, because whether a cluster is reachable depends on the environment.
    """
    response = client.get("/healthz")

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "ok"
    assert isinstance(payload["cluster_reachable"], bool)
