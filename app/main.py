"""FastAPI application entrypoint.

Run with ``uv run uvicorn app.main:app --reload``.
"""

from fastapi import FastAPI

from app.errors import register_exception_handlers
from app.k8s import cluster_reachable
from app.routes.instances import router as instances_router

app = FastAPI(
    title="MariaDB Provisioning API",
    description="Provisions MariaDB instances in Kubernetes via the MariaDB Operator.",
    version="0.1.0",
)

# Wire the structured error contract onto the app: from here on, every failure
# — validation, auth/HTTP errors, Kubernetes API-server errors, and unexpected
# bugs — is returned as one consistent ``{"code", "message"}`` JSON body instead
# of framework defaults or leaked internals.
register_exception_handlers(app)

# Mount the instance provisioning/observation routes (POST /instances,
# GET /instances/{tenant_id}/{name}). These carry the Bearer token gate and the
# structured error responses; see ``app.routes.instances``.
app.include_router(instances_router)


@app.get("/healthz")
def healthz() -> dict[str, object]:
    """Liveness probe.

    Reports that the app process is up. It also probes whether the Kubernetes
    cluster is currently reachable and includes that as a separate field. This
    endpoint always returns 200 to signal the process is alive — a cluster that
    is down is reported via ``cluster_reachable: false``, not by failing here.
    """
    return {"status": "ok", "cluster_reachable": cluster_reachable()}
