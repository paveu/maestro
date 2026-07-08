"""Static Bearer token authentication.

Provides a single reusable dependency, :func:`require_token`, that protected
routes attach to gate access behind a static Bearer token. The token is read
from application configuration (the ``MARIADB_API_TOKEN`` environment variable),
never from the environment directly, so there is one source of truth.

The gate is deliberately "fail closed": if no token is configured, every
protected route rejects. This avoids the trap where a misconfigured deployment
silently leaves routes open.
"""

import secrets

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.config import get_settings

# The security scheme. ``auto_error=True`` (the default) means FastAPI itself
# rejects a request whose ``Authorization`` header is missing or is not a
# ``Bearer <token>`` header, returning 401 with a ``WWW-Authenticate: Bearer``
# header. Declaring the scheme here also makes it show up in the generated
# OpenAPI docs, so ``/docs`` renders an "Authorize" button.
bearer_scheme = HTTPBearer(
    scheme_name="StaticBearerToken",
    description="Static Bearer token supplied via the Authorization header.",
)


def require_token(
    credentials: HTTPAuthorizationCredentials = Depends(bearer_scheme),
) -> str:
    """Verify the presented Bearer token against the configured one.

    Attach this as a dependency to any route that should require a token. It
    returns the validated token string on success (routes are free to ignore
    the return value) and raises 401 otherwise.

    Rejection cases:
    - A missing or non-``Bearer`` ``Authorization`` header is rejected by the
      security scheme before this function runs.
    - No token configured (unset or empty) → reject, because the gate fails
      closed rather than leaving the route open.
    - The presented token does not match the configured one → reject.

    The token comparison uses a constant-time check so that an attacker cannot
    learn how much of a guessed token is correct by measuring response timing.
    """
    configured_token = get_settings().token

    # Fail closed: with no configured token there is nothing a caller could
    # present that should be accepted. Reject without even comparing, and skip
    # the constant-time compare (which cannot take a None argument).
    if not configured_token:
        raise _unauthorized("Authentication is not configured.")

    # Compare on UTF-8 bytes rather than strings. ``secrets.compare_digest``
    # refuses str arguments that contain non-ASCII characters (it raises
    # TypeError), and an HTTP header can carry such characters, so comparing
    # the raw strings would turn a bad token into a 500 instead of a clean 401.
    # Encoding both sides sidesteps that while keeping the comparison
    # constant-time.
    presented = credentials.credentials.encode("utf-8")
    expected = configured_token.encode("utf-8")
    if not secrets.compare_digest(presented, expected):
        raise _unauthorized("Invalid authentication token.")

    return credentials.credentials


def _unauthorized(detail: str) -> HTTPException:
    """Build a 401 error carrying the header that tells clients how to auth.

    The ``WWW-Authenticate: Bearer`` header is part of the HTTP contract for a
    401 response: it tells the client which authentication scheme to use.
    """
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers={"WWW-Authenticate": "Bearer"},
    )
