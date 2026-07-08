"""Application configuration.

Centralizes config reading so downstream slices don't re-invent it. Fields are
env-overridable with the ``MARIADB_API_`` prefix (e.g. ``MARIADB_API_NAMESPACE``).
"""

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime configuration for the MariaDB provisioning API."""

    model_config = SettingsConfigDict(env_prefix="MARIADB_API_")

    # Fixed target namespace for F-01's round-trip. S-01 replaces this with
    # per-tenant namespace logic (FR-008).
    namespace: str = "mariadb-scaffold"

    # Optional kubeconfig overrides for local development. When unset, the
    # Kubernetes client falls back to its own defaults (~/.kube/config).
    kubeconfig: str | None = None
    kube_context: str | None = None

    # Placeholder reserved for F-02 (static-bearer-auth). Unused in F-01 — no
    # route is gated here.
    token: str | None = None


@lru_cache
def get_settings() -> Settings:
    """Return a cached ``Settings`` instance."""
    return Settings()
