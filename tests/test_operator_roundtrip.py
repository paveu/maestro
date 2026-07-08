"""Live-cluster round-trip test: the proof that the app can drive the operator.

This test exercises the whole integration seam against a *real* local cluster
with the MariaDB Operator installed. It creates a ``MariaDB`` custom resource,
waits for the operator to reconcile it to ``Ready``, then deletes it — leaving
nothing behind.

When no such cluster is reachable (for example, in continuous integration), the
whole module skips rather than fails, via the ``pytestmark`` guard below. Once a
cluster *and* operator are present, though, a failure to reach ``Ready`` is a
real failure — the guard only skips the "can't run at all" case, never a broken
seam.
"""

import time

import pytest
from kubernetes.client.rest import ApiException

from app.config import get_settings
from app.k8s import MariaDBClient
from tests.conftest import operator_available

# Skip the entire module unless we can actually exercise the seam: a reachable
# cluster with the operator's custom resource installed. This keeps the suite
# green where there is no cluster, without ever masking a genuine failure.
pytestmark = pytest.mark.skipif(
    not operator_available(),
    reason="no reachable cluster with MariaDB Operator; skipping live round-trip",
)

# Name of the throwaway instance this test creates and deletes.
_INSTANCE_NAME = "roundtrip-scaffold"

# Reaching Ready means the operator pulls the MariaDB image and starts a
# StatefulSet, which is slow on a cold cluster. Poll generously (minutes) so a
# working seam is not mistaken for a broken one by an impatient timeout.
_READY_TIMEOUT_SECONDS = 300
_POLL_INTERVAL_SECONDS = 5


def _mariadb_body(name: str) -> dict:
    """Build a minimal ``MariaDB`` resource that genuinely reconciles.

    ``replicas: 1`` and a real ``storage.size`` make the operator bring up an
    actual StatefulSet, so reaching ``Ready`` proves something. ``rootEmptyPassword``
    keeps this dev instance credential-free — it is intended only for test and
    development environments, never production.
    """
    return {
        "apiVersion": "k8s.mariadb.com/v1alpha1",
        "kind": "MariaDB",
        "metadata": {"name": name},
        "spec": {
            "rootEmptyPassword": True,
            "replicas": 1,
            "storage": {"size": "1Gi"},
        },
    }


def _is_ready(resource: dict) -> bool:
    """Return whether the resource's status carries a true ``Ready`` condition.

    The operator reports reconciliation progress in ``status.conditions``: a
    list of entries each with a ``type`` and a ``status`` string. The instance
    is up once an entry of type ``Ready`` has status ``"True"``.
    """
    conditions = resource.get("status", {}).get("conditions", [])
    return any(c.get("type") == "Ready" and c.get("status") == "True" for c in conditions)


def test_mariadb_roundtrip() -> None:
    """Create a MariaDB CR, poll it to Ready, then delete it — no orphan left.

    Cleanup runs in a ``finally`` block so the resource is deleted even if the
    poll times out or an assertion fails, mirroring the product's promise never
    to leave orphaned instances behind.
    """
    settings = get_settings()
    namespace = settings.namespace
    k8s = MariaDBClient()

    # A previous run that was killed hard (for example, the machine rebooted
    # mid-test) can leave this instance behind. Delete any leftover first so the
    # create below does not fail with a 409 Conflict; a 404 just means there was
    # nothing to clean up.
    try:
        k8s.delete_mariadb(namespace, _INSTANCE_NAME)
    except ApiException as exc:
        if exc.status != 404:
            raise

    try:
        k8s.create_mariadb(namespace, _mariadb_body(_INSTANCE_NAME))

        deadline = time.monotonic() + _READY_TIMEOUT_SECONDS
        ready = False
        while time.monotonic() < deadline:
            resource = k8s.get_mariadb(namespace, _INSTANCE_NAME)
            if _is_ready(resource):
                ready = True
                break
            time.sleep(_POLL_INTERVAL_SECONDS)

        assert ready, (
            f"MariaDB '{_INSTANCE_NAME}' did not reach Ready within {_READY_TIMEOUT_SECONDS}s"
        )
    finally:
        # Always attempt cleanup. Ignore a "not found" error, which just means
        # the resource is already gone — nothing to orphan in that case.
        try:
            k8s.delete_mariadb(namespace, _INSTANCE_NAME)
        except ApiException as exc:
            if exc.status != 404:
                raise
