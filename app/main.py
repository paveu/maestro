"""FastAPI application entrypoint.

Run with ``uv run uvicorn app.main:app --reload``.
"""

from fastapi import FastAPI

app = FastAPI(
    title="MariaDB Provisioning API",
    description="Provisions MariaDB instances in Kubernetes via the MariaDB Operator.",
    version="0.1.0",
)


@app.get("/healthz")
def healthz() -> dict[str, str]:
    """Liveness probe.

    Reports that the app process is up. The payload will later carry a
    cluster-reachability indicator derived from the Kubernetes client wrapper.
    """
    return {"status": "ok"}
