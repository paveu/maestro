"""Shared test fixtures and helpers.

The main helper here is ``operator_available``: it decides whether the live
round-trip test can run at all. That test needs two things to be true — a
Kubernetes cluster we can actually reach, and the MariaDB Operator's custom
resource definition installed on it. When either is missing (for example, in
continuous integration, where there is no cluster), the round-trip test skips
instead of failing, so the rest of the suite can still go green.
"""

from kubernetes import client, config
from kubernetes.config.config_exception import ConfigException

# Reuse the operator's API group, version, and resource name from the app's
# client wrapper, so the availability check here can never drift from what the
# app actually talks to (a single source of truth for these strings).
from app.k8s import GROUP, PLURAL, VERSION


def operator_available() -> bool:
    """Report whether a cluster with the MariaDB Operator is reachable.

    Returns ``True`` only when both are true: we can load Kubernetes client
    configuration and reach the API server, and the ``mariadbs`` custom resource
    (registered by the operator) exists on that cluster. Any failure — no
    kubeconfig, cluster down, operator not installed — returns ``False`` so the
    caller can skip the live test rather than fail it.

    This deliberately does not swallow the case of a *reachable* cluster whose
    operator is present: once both checks pass, a later failure to reconcile is
    a genuine problem the round-trip test should surface, not skip.
    """
    try:
        # Prefer in-cluster config (when tests run inside a pod), otherwise fall
        # back to the local kubeconfig, mirroring how the app loads config.
        try:
            config.load_incluster_config()
        except ConfigException:
            config.load_kube_config()

        # Listing the API group's resources both proves the cluster is reachable
        # and tells us whether the operator's "mariadbs" resource is registered.
        resources = client.CustomObjectsApi().get_api_resources(
            group=GROUP,
            version=VERSION,
        )
        return any(r.name == PLURAL for r in resources.resources)
    except Exception:
        return False
