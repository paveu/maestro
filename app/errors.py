"""The single structured error contract for the API.

Every failure the API can produce — a rejected request (bad or missing auth), a
request whose body/parameters fail validation, an error coming back from the
Kubernetes API server, or an unexpected bug — is turned into one consistent JSON
shape: ``{"code": "<stable-string>", "message": "<human-readable>"}``. Callers
can branch on the stable ``code``; the ``message`` is for humans reading logs or
error output.

Two invariants matter most:

- **Nothing internal ever leaks to the caller.** A raw error body from the
  Kubernetes API server, pydantic's internal validation details, and Python
  stack traces are all kept out of the response body. They are logged
  server-side where useful, never returned.
- **The shape is declared once.** :class:`ErrorResponse` is the only definition
  of the body, so it also shows up in the generated OpenAPI schema.

A missing or broken cluster configuration is reported as ``503 cluster_unavailable``:
the API itself is fine, but the cluster it depends on cannot be reached.

The five handlers here are wired onto the app by :func:`register_exception_handlers`.
"""

import logging

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from kubernetes.client.rest import ApiException
from kubernetes.config.config_exception import ConfigException
from pydantic import BaseModel
from starlette.exceptions import HTTPException

logger = logging.getLogger(__name__)


class ErrorResponse(BaseModel):
    """The one and only error body the API returns.

    ``code`` is a short, stable string a calling service can branch on (it does
    not change when we reword the message). ``message`` is a human-readable
    explanation intended for a person, not for machine parsing.
    """

    code: str
    message: str


# Maps an HTTP status code to the stable ``code`` string we return for it. This
# keeps the ``code`` values consistent no matter which handler produced the
# response (an auth 401 and a framework-internal 401 both yield "unauthorized").
# Any status not listed falls back to ``_DEFAULT_CODE`` below.
_STATUS_TO_CODE: dict[int, str] = {
    400: "bad_request",
    401: "unauthorized",
    403: "forbidden",
    404: "not_found",
    409: "conflict",
    422: "validation_error",
    500: "internal_error",
    502: "upstream_error",
    503: "cluster_unavailable",
}

# Used when a status has no entry in the map above, so we always return *some*
# stable code rather than leaking a bare number or an empty string.
_DEFAULT_CODE = "error"

# Statuses coming back from the Kubernetes API server that are meaningful to our
# caller and safe to surface as-is: the caller learns "not found" vs "conflict"
# vs "bad request" without ever seeing the raw Kubernetes error detail. Every
# other status the API server might return — including 5xx, None, or anything
# unrecognized — is deliberately collapsed to 502 (see ``map_operator_status``).
_OPERATOR_PASSTHROUGH_STATUSES: frozenset[int] = frozenset({400, 404, 409, 422})

# The status we return when an operator error is not one of the safe
# passthrough statuses. 502 ("Bad Gateway") says "an upstream service we depend
# on failed" without pinning blame on the caller.
_OPERATOR_FALLBACK_STATUS = 502


def code_for_status(status_code: int) -> str:
    """Return the stable ``code`` string for an HTTP status code."""
    return _STATUS_TO_CODE.get(status_code, _DEFAULT_CODE)


def error_response(
    status_code: int,
    code: str,
    message: str,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    """Build a JSON response carrying the structured error body.

    The body is produced from :class:`ErrorResponse` so the shape can never
    drift from what OpenAPI advertises. ``headers`` lets a caller carry response
    headers through — for example the ``WWW-Authenticate`` header that must
    accompany a 401.
    """
    return JSONResponse(
        status_code=status_code,
        content=ErrorResponse(code=code, message=message).model_dump(),
        headers=headers,
    )


def map_operator_status(status_code: object) -> int:
    """Map a Kubernetes API-server error status onto a status we return.

    A small allowlist of caller-meaningful statuses (bad request, not found,
    conflict, unprocessable) is passed through unchanged. Everything else — a
    5xx from the API server, a status we don't recognize, or a missing/non-integer
    status (the Kubernetes client leaves it ``None`` when an exception is built
    without an HTTP response) — collapses to 502. This guards against both
    leaking upstream server-error detail and crashing on a missing status.
    """
    if isinstance(status_code, int) and status_code in _OPERATOR_PASSTHROUGH_STATUSES:
        return status_code
    return _OPERATOR_FALLBACK_STATUS


async def handle_validation_error(request: object, exc: RequestValidationError) -> JSONResponse:
    """Turn a request-validation failure into the structured 422 body.

    FastAPI's default handler echoes pydantic's per-field internals; we return a
    single generic message instead so none of those internals reach the caller.
    """
    return error_response(
        status_code=422,
        code=code_for_status(422),
        message="The request failed validation.",
    )


async def handle_http_exception(request: object, exc: HTTPException) -> JSONResponse:
    """Reshape any ``HTTPException`` into the structured error body.

    This catches both the exceptions our own code raises (such as the auth 401)
    and the ones the framework raises internally — a 401 for a missing or
    malformed ``Authorization`` header (raised inside the security scheme before
    our code runs), a 404 for an unknown path, or a 405 for a wrong method
    (raised by the router). The exception's own status code is kept, its
    ``detail`` becomes the message, and — importantly — any headers on the
    exception are copied through. The auth 401 carries ``WWW-Authenticate:
    Bearer``, which is part of the 401 HTTP contract and would silently be lost
    otherwise.
    """
    return error_response(
        status_code=exc.status_code,
        code=code_for_status(exc.status_code),
        message=str(exc.detail),
        headers=exc.headers,
    )


async def handle_operator_error(request: object, exc: ApiException) -> JSONResponse:
    """Reshape an error from the Kubernetes API server into the error body.

    The upstream status is mapped through :func:`map_operator_status` (safe
    statuses pass through, everything else becomes 502). The raw error body the
    API server sent (``exc.body``) is never read or forwarded — that is exactly
    the internal detail this contract exists to keep out of caller-facing
    responses.
    """
    status_code = map_operator_status(exc.status)
    return error_response(
        status_code=status_code,
        code=code_for_status(status_code),
        message="The upstream Kubernetes API returned an error.",
    )


async def handle_cluster_config_error(request: object, exc: ConfigException) -> JSONResponse:
    """Report a missing or broken cluster configuration as an unavailable dependency.

    This happens when the service has no way to reach a Kubernetes cluster: it is
    not running inside one and no usable kubeconfig file is available. That is
    not a bug in the request or in our code, so it is a 503 ("service
    unavailable") rather than a 500. The loader's own message can contain file
    paths and cluster details, so it is only logged, never returned.
    """
    logger.error("Kubernetes cluster configuration could not be loaded: %s", exc)
    return error_response(
        status_code=503,
        code=code_for_status(503),
        message="The Kubernetes cluster is not configured or not reachable.",
    )


async def handle_unexpected_error(request: object, exc: Exception) -> JSONResponse:
    """Catch anything not handled above and return a generic 500.

    An unforeseen bug must never leak its exception text or stack trace to the
    caller. We log the real exception server-side (with its traceback) so it can
    be diagnosed, then return a fixed generic message. This is the last line of
    defense for the "never leak internals" invariant.
    """
    logger.exception("Unhandled exception while serving a request")
    return error_response(
        status_code=500,
        code=code_for_status(500),
        message="An unexpected internal error occurred.",
    )


# The error handlers reshape every failure into ``ErrorResponse``, but FastAPI
# only advertises a model in the OpenAPI schema when a route references it.
# Attaching this to a route's ``responses`` documents that the route's error
# responses use the shared contract and makes the ``ErrorResponse`` shape show up
# in ``/docs``. The status code here is only a representative example for the
# schema — the actual status is chosen at runtime by the handlers.
ERROR_RESPONSES: dict[int | str, dict[str, object]] = {
    "default": {"model": ErrorResponse, "description": "Structured error response."}
}


def register_exception_handlers(app: FastAPI) -> None:
    """Wire all five error handlers onto the FastAPI app.

    The HTTP-error handler is registered against Starlette's ``HTTPException``,
    the base class the router itself raises for unknown paths (404) and wrong
    methods (405). Because FastAPI's own ``HTTPException`` subclasses it, the
    same registration also reshapes the errors our code and the security scheme
    raise — so every HTTP error, framework-internal or app-raised, comes back in
    the structured shape. The bare ``Exception`` registration is the catch-all
    that guarantees every remaining unhandled error still returns that shape.
    """
    app.add_exception_handler(RequestValidationError, handle_validation_error)
    app.add_exception_handler(HTTPException, handle_http_exception)
    app.add_exception_handler(ApiException, handle_operator_error)
    app.add_exception_handler(ConfigException, handle_cluster_config_error)
    app.add_exception_handler(Exception, handle_unexpected_error)
