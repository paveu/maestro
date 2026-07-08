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

# The MariaDB Operator's custom resource lives under this API group and version.
# We look these up on the cluster to confirm the operator is installed.
_GROUP = "k8s.mariadb.com"
_VERSION = "v1alpha1"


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
            group=_GROUP,
            version=_VERSION,
        )
        return any(r.name == "mariadbs" for r in resources.resources)
    except Exception:
        return False
