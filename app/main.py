"""FastAPI application entrypoint.

Run with ``uv run uvicorn app.main:app --reload``.
"""

from fastapi import Depends, FastAPI
from kubernetes.client.rest import ApiException

from app.auth import require_token
from app.errors import ErrorResponse, register_exception_handlers
from app.k8s import cluster_reachable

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

# The error handlers reshape every failure into ``ErrorResponse``, but FastAPI
# only advertises a model in the OpenAPI schema when a route references it.
# Attaching this to a route's ``responses`` documents that its error responses
# use the shared contract and makes the ``ErrorResponse`` shape show up in
# ``/docs``. The status code here is only a representative example for the
# schema — the actual status is chosen at runtime by the handlers.
_ERROR_RESPONSES: dict[int | str, dict[str, object]] = {
    "default": {"model": ErrorResponse, "description": "Structured error response."}
}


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
@app.get(
    "/auth-check",
    dependencies=[Depends(require_token)],
    responses=_ERROR_RESPONSES,
)
def auth_check() -> dict[str, bool]:
    """Return 200 when the caller presented a valid Bearer token.

    Reaching this handler at all means the token gate accepted the request, so
    the body is trivial.
    """
    return {"authenticated": True}


# Temporary route: it exists only to prove the Kubernetes-error mapping works
# end-to-end before the real instance routes are built. Those future routes will
# call the Kubernetes API and naturally surface these errors; this probe raises
# a synthetic one on demand so the mapping can be exercised through a real HTTP
# request. It will be removed once the real routes exist.
#
# The ``status`` query parameter picks which upstream status to simulate, so a
# test can drive both a passed-through status (e.g. 404) and one that collapses
# to 502 (e.g. 500). The route always raises — it never returns a normal body.
@app.get("/error-check", responses=_ERROR_RESPONSES)
def error_check(status: int = 500) -> None:
    """Raise a synthetic Kubernetes API error with the requested status.

    This mimics the Kubernetes client raising ``ApiException`` with an upstream
    status, letting the error handler reshape it into the structured body. The
    ``reason`` and ``body`` here stand in for the internal detail a real error
    would carry — the handler must not leak them to the caller. A real error's
    ``.body`` is the raw JSON the Kubernetes API server returned, which is set
    on the exception object after it is constructed rather than via the
    constructor, so we set it the same way here.
    """
    error = ApiException(
        status=status,
        reason="Synthetic operator error for the error-mapping probe.",
    )
    error.body = '{"kind":"Status","message":"raw Kubernetes API server detail"}'
    raise error
