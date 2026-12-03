"""Kubernetes client wrapper for the MariaDB Operator.

Everything that talks to the Kubernetes cluster goes through this module, so the
rest of the application never has to deal with raw Kubernetes client details.
It loads the client configuration and exposes small helpers for creating,
reading, and deleting the operator's ``MariaDB`` custom resources.
"""

from kubernetes import client, config
from kubernetes.client.rest import ApiException
from kubernetes.config.config_exception import ConfigException

from app.config import get_settings

# The MariaDB Operator registers its custom resource under this API group,
# version, and plural name. Together they tell the Kubernetes API server which
# resource kind we mean when we say "a MariaDB". They are fixed by the operator,
# so we hard-code them in one place instead of scattering the strings around.
GROUP = "k8s.mariadb.com"
VERSION = "v1alpha1"
PLURAL = "mariadbs"


def load_cluster_config() -> None:
    """Load the Kubernetes client configuration.

    First tries the "in-cluster" configuration, which works automatically when
    this application runs inside a Kubernetes pod. If that is not available (the
    normal case during local development), it falls back to a local kubeconfig
    file — either the path/context set in application settings, or the standard
    ``~/.kube/config`` when no override is given.
    """
    try:
        config.load_incluster_config()
    except ConfigException:
        settings = get_settings()
        config.load_kube_config(
            config_file=settings.kubeconfig,
            context=settings.kube_context,
        )


def cluster_reachable() -> bool:
    """Report whether the Kubernetes cluster is reachable right now.

    Loads the client configuration and makes one cheap API call (asking the API
    server for its version). Any failure at all — missing config, cluster down,
    network error — is treated as "not reachable" and returned as ``False``
    rather than raised. This lets the liveness endpoint report connectivity
    without ever crashing when the cluster happens to be unavailable.
    """
    try:
        load_cluster_config()
        client.VersionApi().get_code()
        return True
    except Exception:
        return False


class MariaDBClient:
    """Thin wrapper over the Kubernetes API for ``MariaDB`` custom resources.

    Provides just the primitives the rest of the app needs — create, read, and
    delete a single ``MariaDB`` resource — with the operator's group/version/
    plural encapsulated here. Errors from the Kubernetes client (``ApiException``)
    are intentionally left to propagate unchanged; translating them into the
    application's error format is handled elsewhere.
    """

    def __init__(self) -> None:
        # Building the client does no I/O and cannot fail: the cluster
        # configuration is only loaded the first time a method actually needs
        # the cluster. This matters because the web framework builds the client
        # before it reports problems with the request itself, so an invalid
        # request is answered as invalid even when no cluster is configured.
        self._custom_objects: client.CustomObjectsApi | None = None
        self._core: client.CoreV1Api | None = None
        # Upper bound (seconds) on each call to the API server, so a hung server
        # can't block a request thread forever.
        self._request_timeout = get_settings().kube_request_timeout_seconds

    def _connect(self) -> None:
        """Load the cluster configuration and create the API handles, once.

        The handles must be created *after* the configuration is loaded, because
        each one captures the configuration that is current when it is built. If
        loading fails, a ``ConfigException`` propagates and nothing is cached, so
        the next call tries again.
        """
        if self._custom_objects is not None:
            return
        load_cluster_config()
        # Handle for core Kubernetes objects: used here to create the per-tenant
        # namespace before a ``MariaDB`` resource is placed inside it.
        self._core = client.CoreV1Api()
        # Handle for the operator's custom resources (the ``MariaDB`` kind).
        self._custom_objects = client.CustomObjectsApi()

    @property
    def _api(self) -> client.CustomObjectsApi:
        """The custom-resources API handle, connecting on first use."""
        self._connect()
        return self._custom_objects

    @property
    def _core_api(self) -> client.CoreV1Api:
        """The core-objects API handle, connecting on first use."""
        self._connect()
        return self._core

    def ensure_namespace(self, name: str) -> None:
        """Make sure a namespace exists, creating it if it does not.

        Each tenant's instances live in their own namespace. Before creating a
        ``MariaDB`` resource we call this to guarantee the target namespace is
        present. It is safe to call repeatedly: if the namespace already exists
        the Kubernetes API answers with a 409 Conflict, which we treat as
        success (the namespace we wanted is there). Every other error — a
        permission problem, the cluster being unreachable — is left to propagate
        so the application's error handling can turn it into a proper response.
        """
        body = client.V1Namespace(metadata=client.V1ObjectMeta(name=name))
        try:
            self._core_api.create_namespace(body=body, _request_timeout=self._request_timeout)
        except ApiException as exc:
            # A 409 means the namespace is already there, which is exactly the
            # state we want — so swallow only that. Anything else is a real
            # failure and must not be hidden.
            if exc.status != 409:
                raise

    def create_mariadb(self, namespace: str, body: dict) -> dict:
        """Create a ``MariaDB`` resource from ``body`` in the given namespace."""
        return self._api.create_namespaced_custom_object(
            group=GROUP,
            version=VERSION,
            namespace=namespace,
            plural=PLURAL,
            body=body,
            _request_timeout=self._request_timeout,
        )

    def list_mariadb(self, label_selector: str) -> list[dict]:
        """List ``MariaDB`` resources across all namespaces, filtered by labels.

        ``label_selector`` is a Kubernetes label selector string (for example
        ``"app.kubernetes.io/managed-by=maestro"``). Only resources whose labels
        match are returned, so the API server does the filtering for us rather
        than us pulling everything and filtering in Python.

        Returns the list of matching resources (each a plain dict). When the API
        server reports no matches it still returns a well-formed response with an
        empty ``items`` list, so we default to ``[]`` if that key is somehow
        absent.
        """
        response = self._api.list_cluster_custom_object(
            group=GROUP,
            version=VERSION,
            plural=PLURAL,
            label_selector=label_selector,
            _request_timeout=self._request_timeout,
        )
        return response.get("items", [])

    def get_mariadb(self, namespace: str, name: str) -> dict:
        """Fetch the current state of a named ``MariaDB`` resource."""
        return self._api.get_namespaced_custom_object(
            group=GROUP,
            version=VERSION,
            namespace=namespace,
            plural=PLURAL,
            name=name,
            _request_timeout=self._request_timeout,
        )

    def delete_mariadb(self, namespace: str, name: str) -> None:
        """Delete a named ``MariaDB`` resource."""
        self._api.delete_namespaced_custom_object(
            group=GROUP,
            version=VERSION,
            namespace=namespace,
            plural=PLURAL,
            name=name,
            _request_timeout=self._request_timeout,
        )

    def patch_mariadb(self, namespace: str, name: str, body: dict) -> dict:
        """Apply a partial change to an existing ``MariaDB`` resource.

        ``body`` is a partial resource dict carrying only the fields to change
        (for example ``{"spec": {"replicas": 3}}``). The Kubernetes client sends a
        plain dict as a JSON merge-patch, so only the keys present in ``body`` are
        merged into the existing resource — every other field is left untouched,
        and no prior read of the resource is needed.

        Like the other primitives here, an ``ApiException`` is left to propagate:
        patching a name that does not exist surfaces as a 404 from the API server,
        which the application's error handling turns into a proper response.
        Returns the patched resource dict as the API server reports it back.
        """
        return self._api.patch_namespaced_custom_object(
            group=GROUP,
            version=VERSION,
            namespace=namespace,
            plural=PLURAL,
            name=name,
            body=body,
            _request_timeout=self._request_timeout,
        )
