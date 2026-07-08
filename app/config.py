"""Application configuration.

Centralizes config reading so other parts of the app don't re-read the
environment themselves. Fields are env-overridable with the ``MARIADB_API_``
prefix (e.g. ``MARIADB_API_NAMESPACE``).
"""

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime configuration for the MariaDB provisioning API."""

    model_config = SettingsConfigDict(env_prefix="MARIADB_API_")

    # Fixed target namespace for the operator round-trip.
    namespace: str = "mariadb-scaffold"

    # Optional kubeconfig overrides for local development. When unset, the
    # Kubernetes client falls back to its own defaults (~/.kube/config).
    kubeconfig: str | None = None
    kube_context: str | None = None

    # Static Bearer token used to gate protected routes. When unset, the auth
    # gate fails closed and rejects every request to a protected route.
    token: str | None = None


@lru_cache
def get_settings() -> Settings:
    """Return a cached ``Settings`` instance."""
    return Settings()
