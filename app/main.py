"""FastAPI application entrypoint.

Run with ``uv run uvicorn app.main:app --reload``.
"""

from fastapi import FastAPI

from app.k8s import cluster_reachable

app = FastAPI(
    title="MariaDB Provisioning API",
    description="Provisions MariaDB instances in Kubernetes via the MariaDB Operator.",
    version="0.1.0",
)


@app.get("/healthz")
def healthz() -> dict[str, object]:
    """Liveness probe.

    Reports that the app process is up. It also probes whether the Kubernetes
    cluster is currently reachable and includes that as a separate field. This
    endpoint always returns 200 to signal the process is alive — a cluster that
    is down is reported via ``cluster_reachable: false``, not by failing here.
    """
    return {"status": "ok", "cluster_reachable": cluster_reachable()}
