"""Live-cluster end-to-end test: the proof the whole API drives a real operator.

This test exercises the full user-facing loop against a *real* local cluster
with the MariaDB Operator installed — but through the HTTP API, not the raw
Kubernetes client. It sends ``POST /instances`` to provision an instance, polls
``GET /instances/{tenant_id}/{name}`` until the operator reports it ``Ready``,
sends ``PATCH /instances/{tenant_id}/{name}`` to change its replica count and
polls the live resource until the new count lands, then sends
``DELETE /instances/{tenant_id}/{name}`` and polls the same GET until it returns
404 — proving the operator actually reclaimed the resource rather than leaving it
orphaned behind a stuck finalizer.

This is the one place the condition-to-status mapping is checked against what the
real operator actually emits: the cluster-free tests assert the mapping against
hand-written fixtures, but only here do we prove those fixtures match reality.

When no cluster with the operator is reachable (for example, in continuous
integration, where there is no cluster), the whole module skips rather than
fails, via the ``pytestmark`` guard below. Once a cluster *and* operator are
present, a failure to reach ``Ready`` is a real failure — the guard only skips
the "can't run at all" case, never a broken seam.
"""

import time
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from kubernetes.client.rest import ApiException

from app.config import get_settings
from app.instances import namespace_for_tenant
from app.k8s import MariaDBClient
from app.main import app
from tests.conftest import operator_available

# Skip the entire module unless we can actually exercise the seam: a reachable
# cluster with the operator's custom resource installed. This keeps the suite
# green where there is no cluster, without ever masking a genuine failure.
pytestmark = pytest.mark.skipif(
    not operator_available(),
    reason="no reachable cluster with MariaDB Operator; skipping live round-trip",
)

# Identity of the throwaway instance this test creates and deletes. The tenant id
# derives the namespace (``tenant-roundtrip``); the name is the instance within
# it.
_TENANT_ID = "roundtrip"
_INSTANCE_NAME = "roundtrip-live"

# The replica count the PATCH step sends. A plain standalone MariaDB (what the
# create path builds — no replication or galera configured) can only ever run a
# single replica: the operator's admission webhook rejects any higher value with
# "Multiple replicas can only be specified when 'spec.replication' or
# 'spec.galera' are configured". So the live test patches to the one value the
# operator accepts. That is enough to prove the end-to-end PATCH path — routing,
# body parsing, the service layer, and above all that a plain-dict body is
# accepted as a JSON merge-patch and merged into the existing resource — which is
# the one operator-integration assumption the cluster-free tests cannot check.
_PATCHED_REPLICAS = 1

# The Bearer token this test configures and presents. The value is arbitrary —
# the test both sets it (below) and sends it, so the auth gate accepts it.
_TOKEN = "live-roundtrip-token"
_AUTH_HEADER = {"Authorization": f"Bearer {_TOKEN}"}

# Reaching Ready means the operator pulls the MariaDB image and starts a
# StatefulSet, which is slow on a cold cluster. Poll generously (minutes) so a
# working seam is not mistaken for a broken one by an impatient timeout.
_READY_TIMEOUT_SECONDS = 300
_POLL_INTERVAL_SECONDS = 5


@pytest.fixture
def configured_token(monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    """Configure a known Bearer token for the duration of one test.

    Sets the environment variable the settings read from, clears the cached
    settings so the value takes effect, and clears it again on teardown so it
    can't leak into the next test.
    """
    monkeypatch.setenv("MARIADB_API_TOKEN", _TOKEN)
    get_settings.cache_clear()
    yield _TOKEN
    get_settings.cache_clear()


def test_provision_and_observe_ready_through_the_api(configured_token: str) -> None:
    """Create an instance via the API, poll it to Ready, then delete it via the API.

    Drives the real user loop: ``POST /instances`` provisions the instance, then
    repeated ``GET /instances/{tenant}/{name}`` reads its status live from the
    cluster until it reports ``Ready``. The status must pass through a non-Ready
    state first — the operator cannot truthfully report Ready before the database
    Pods are actually up, so seeing Ready immediately would mean a false Ready.

    Once Ready, ``DELETE /instances/{tenant}/{name}`` removes the instance and the
    test polls GET until it returns 404, proving the operator genuinely reclaimed
    the resource rather than leaving it orphaned behind a stuck finalizer.

    A ``finally`` block still runs a low-level cleanup as a safety net, so the
    underlying resource is deleted even if the poll times out or an assertion fails
    before the API delete runs — mirroring the product's promise never to leave
    orphaned instances behind. The tenant namespace itself is left in place — the
    API does not tear tenant namespaces down.
    """
    client = TestClient(app)
    namespace = namespace_for_tenant(_TENANT_ID)

    # A previous run that was killed hard (for example, the machine rebooted
    # mid-test) can leave this instance behind, which would make the create below
    # fail with a 409 Conflict. Delete any leftover first; a 404 just means there
    # was nothing to clean up. We use the low-level client directly here (rather
    # than the DELETE route) so this pre-test scrub does not depend on the very
    # endpoint the test is about to exercise.
    k8s = MariaDBClient()
    _delete_ignoring_missing(k8s, namespace, _INSTANCE_NAME)

    try:
        create_response = client.post(
            "/instances",
            headers=_AUTH_HEADER,
            json={"name": _INSTANCE_NAME, "tenant_id": _TENANT_ID},
        )
        assert create_response.status_code == 201, create_response.text

        body = create_response.json()
        assert body["id"] == f"{_TENANT_ID}/{_INSTANCE_NAME}"
        assert body["namespace"] == namespace

        # The resource must genuinely exist in the derived tenant namespace, not
        # just be echoed back in the response. Reading it back through the client
        # confirms the API actually created it where it claimed to.
        k8s.get_mariadb(namespace, _INSTANCE_NAME)

        # The instance must also show up in a tenant-filtered list against the
        # real operator — proving the list endpoint's label selector matches the
        # label create stamped. Done here, while the instance still exists and
        # before the finally-block cleanup deletes it.
        list_response = client.get(
            "/instances",
            params={"tenant_id": _TENANT_ID},
            headers=_AUTH_HEADER,
        )
        assert list_response.status_code == 200, list_response.text
        listed_ids = [instance["id"] for instance in list_response.json()["instances"]]
        assert f"{_TENANT_ID}/{_INSTANCE_NAME}" in listed_ids

        # Poll the status until Ready, remembering whether we ever saw a non-Ready
        # state. A cold cluster starts non-Ready and flips to Ready only once the
        # operator's Ready condition is genuinely True.
        saw_non_ready = False
        ready = False
        deadline = time.monotonic() + _READY_TIMEOUT_SECONDS
        while time.monotonic() < deadline:
            status = _get_status(client)
            if status == "Ready":
                ready = True
                break
            saw_non_ready = True
            time.sleep(_POLL_INTERVAL_SECONDS)

        assert ready, (
            f"instance '{_INSTANCE_NAME}' did not reach Ready within {_READY_TIMEOUT_SECONDS}s"
        )
        assert saw_non_ready, (
            "instance reported Ready on the very first read — a real reconciliation "
            "must pass through a non-Ready state first, so this looks like a false Ready"
        )

        # Update the instance's replica count through the API — the PATCH endpoint
        # under test — and expect 200. This is the one place the merge-patch
        # content-type assumption is proven against the real operator: sending a
        # partial spec as a plain dict must be accepted as a JSON merge-patch and
        # merged into the existing resource. We patch to the single-replica value
        # the operator accepts (see ``_PATCHED_REPLICAS``); the goal here is to
        # prove the PATCH plumbing end-to-end, not to scale a standalone instance
        # the operator would refuse to scale.
        patch_response = client.patch(
            f"/instances/{_TENANT_ID}/{_INSTANCE_NAME}",
            headers=_AUTH_HEADER,
            json={"spec": {"replicas": _PATCHED_REPLICAS}},
        )
        assert patch_response.status_code == 200, patch_response.text

        # The patched resource read straight from the cluster must carry the
        # value we sent on its live spec (not just echoed back in the response
        # body). Because a standalone instance already runs one replica, this
        # value matches the default — so the check confirms the plain-dict body
        # was accepted as a merge-patch and landed on the live custom resource,
        # rather than proving the replica count changed (it cannot, here).
        patched_cr = k8s.get_mariadb(namespace, _INSTANCE_NAME)
        assert (patched_cr.get("spec") or {}).get("replicas") == _PATCHED_REPLICAS, (
            f"patched instance '{_INSTANCE_NAME}' does not carry the sent replica "
            f"count ({_PATCHED_REPLICAS}) on its live spec"
        )

        # Delete the instance through the API — the endpoint under test — and
        # expect 204 No Content, meaning the operator accepted the delete.
        delete_response = client.delete(
            f"/instances/{_TENANT_ID}/{_INSTANCE_NAME}",
            headers=_AUTH_HEADER,
        )
        assert delete_response.status_code == 204, delete_response.text

        # Accepting the delete is not the same as completing it: the operator runs
        # finalizers and Kubernetes garbage-collects the dependents asynchronously.
        # Poll GET until it 404s to prove the resource was genuinely reclaimed and
        # not left orphaned behind a stuck finalizer.
        reclaimed = False
        deadline = time.monotonic() + _READY_TIMEOUT_SECONDS
        while time.monotonic() < deadline:
            get_response = client.get(
                f"/instances/{_TENANT_ID}/{_INSTANCE_NAME}",
                headers=_AUTH_HEADER,
            )
            if get_response.status_code == 404:
                reclaimed = True
                break
            time.sleep(_POLL_INTERVAL_SECONDS)

        assert reclaimed, (
            f"instance '{_INSTANCE_NAME}' was not reclaimed (GET still not 404) "
            f"within {_READY_TIMEOUT_SECONDS}s of the API delete — the CR may be "
            "orphaned behind a stuck finalizer"
        )
    finally:
        # Always attempt cleanup so no instance is orphaned, even if the poll timed
        # out or an assertion failed above.
        _delete_ignoring_missing(k8s, namespace, _INSTANCE_NAME)


def _get_status(client: TestClient) -> str:
    """Read the instance's current status through the API, asserting a 200."""
    response = client.get(
        f"/instances/{_TENANT_ID}/{_INSTANCE_NAME}",
        headers=_AUTH_HEADER,
    )
    assert response.status_code == 200, response.text
    return response.json()["status"]


# A separate instance for the retry test, so it never collides with the
# round-trip test above and does not need to wait for Ready.
_RETRY_INSTANCE_NAME = "retry-live"


def test_repeated_create_is_safe_against_a_real_operator(configured_token: str) -> None:
    """Repeat a create against the real operator: 201, then 200, then 409 on a clash.

    Proves on a live cluster what the cluster-free tests can only assume: the
    resource the operator stores keeps the fields we compare (tenant label,
    replicas, storage size) exactly as sent, so an identical retry is recognised
    as the same instance and answered with 200, and exactly one resource exists
    afterwards. A request for a different storage size under the same name is
    refused with a structured 409. (A different replica count is not used for the
    clash: the operator's admission webhook rejects more than one replica on a
    standalone instance before the name check is reached.)
    """
    client = TestClient(app)
    namespace = namespace_for_tenant(_TENANT_ID)
    k8s = MariaDBClient()
    _delete_ignoring_missing(k8s, namespace, _RETRY_INSTANCE_NAME)
    # A leftover from an earlier run may still be finishing its deletion; while it
    # exists the first create would be answered as "being deleted", not 201.
    _wait_until_gone(k8s, namespace, _RETRY_INSTANCE_NAME)
    request = {"name": _RETRY_INSTANCE_NAME, "tenant_id": _TENANT_ID}

    try:
        first = client.post("/instances", headers=_AUTH_HEADER, json=request)
        assert first.status_code == 201, first.text

        retry = client.post("/instances", headers=_AUTH_HEADER, json=request)
        assert retry.status_code == 200, retry.text
        assert retry.json()["id"] == first.json()["id"]

        clash = client.post(
            "/instances",
            headers=_AUTH_HEADER,
            json={**request, "spec": {"storage_size": "2Gi"}},
        )
        assert clash.status_code == 409, clash.text
        assert clash.json()["code"] == "conflict"

        # Exactly one resource with this name exists in the tenant namespace.
        listed = client.get("/instances", headers=_AUTH_HEADER, params={"tenant_id": _TENANT_ID})
        names = [item["name"] for item in listed.json()["instances"]]
        assert names.count(_RETRY_INSTANCE_NAME) == 1
    finally:
        _delete_ignoring_missing(k8s, namespace, _RETRY_INSTANCE_NAME)


def _delete_ignoring_missing(k8s: MariaDBClient, namespace: str, name: str) -> None:
    """Delete a MariaDB resource, treating "already gone" (404) as success."""
    try:
        k8s.delete_mariadb(namespace, name)
    except ApiException as exc:
        if exc.status != 404:
            raise


def _wait_until_gone(k8s: MariaDBClient, namespace: str, name: str) -> None:
    """Poll until a MariaDB resource no longer exists, failing after the Ready timeout."""
    deadline = time.monotonic() + _READY_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        try:
            k8s.get_mariadb(namespace, name)
        except ApiException as exc:
            if exc.status == 404:
                return
            raise
        time.sleep(_POLL_INTERVAL_SECONDS)
    pytest.fail(f"{namespace}/{name} was still present after {_READY_TIMEOUT_SECONDS}s")
