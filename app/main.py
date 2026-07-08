"""FastAPI application entrypoint.

Run with ``uv run uvicorn app.main:app --reload``.
"""

from fastapi import Depends, FastAPI

from app.auth import require_token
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


# Temporary route: it exists only to prove the Bearer token gate works
# end-to-end before the real instance routes are built. Those future routes
# will attach the same ``require_token`` dependency; this probe will be removed
# once they exist. The liveness probe above stays open on purpose — only routes
# that carry ``require_token`` are gated.
@app.get("/auth-check", dependencies=[Depends(require_token)])
def auth_check() -> dict[str, bool]:
    """Return 200 when the caller presented a valid Bearer token.

    Reaching this handler at all means the token gate accepted the request, so
    the body is trivial.
    """
    return {"authenticated": True}
