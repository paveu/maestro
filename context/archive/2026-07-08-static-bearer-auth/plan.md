# Static Bearer Auth Implementation Plan

## Overview

Turn the existing, unused `token` configuration field into a real authentication gate. This slice adds a reusable FastAPI dependency that verifies a static Bearer token on the `Authorization` header of every route it protects. Requests with a missing, malformed, or wrong token are rejected with `401 Unauthorized` and never reach any cluster operation. When no token is configured, the gate fails closed (rejects everything). The dependency appears in the OpenAPI docs as a Bearer security scheme, and a temporary protected probe route proves it works end-to-end before the real instance routes exist. The `/healthz` liveness probe stays open.

## Current State Analysis

The application is a scaffolded FastAPI app that boots and does a verified round-trip against the MariaDB Operator. Relevant to this slice:

- **Config seam already exists but is inert.** `app/config.py:27` declares `token: str | None = None` (env var `MARIADB_API_TOKEN`) with the comment "Placeholder for a static Bearer token. Not yet used to gate any route." This slice activates it.
- **Only one route exists.** `app/main.py:17` defines `GET /healthz`, an unauthenticated liveness probe. No instance routes exist yet — they arrive in a later slice. So this slice must build the dependency *and* prove gating without real routes to attach to.
- **The final error contract is owned by a parallel, not-yet-built slice.** The structured-error-contract foundation (built in parallel with this one) will own the canonical JSON error shape and register global exception handlers. Per the decision below, the `401` here uses FastAPI's default `{"detail": "..."}` body — when the error-contract slice lands, its handlers reshape all `401`s globally with no rework needed here.
- **Testing convention is two-tiered.** `tests/test_health.py` uses `TestClient` for cluster-free tests that always run (including in CI); `tests/conftest.py` provides an `operator_available()` helper that lets live-cluster tests skip when no cluster is present. Auth tests are entirely cluster-free and belong in the always-run tier.

## Desired End State

A caller presenting a valid static Bearer token can reach a protected route (`200`); a caller with a missing, malformed, or wrong token is rejected (`401`) and no protected handler body runs. When `MARIADB_API_TOKEN` is unset, every protected route rejects with `401` (fail closed). `/healthz` remains reachable without a token. The `/docs` page shows an "Authorize" button for a Bearer scheme, and protected routes are marked as secured. The auth dependency is a single importable callable that the future instance routes attach with one line.

**How to verify:** `uv run pytest` passes with new auth tests green (cluster-free); `uv run ruff check .` clean; manually, `/docs` shows the Authorize button and a `curl` without a token against the probe route returns `401` while a `curl` with the configured token returns `200`.

### Key Discoveries:

- **FastAPI 0.139.0 already returns `401` (not `403`) on missing Bearer credentials.** `uv.lock` pins `fastapi 0.139.0`; as of FastAPI 0.122.0 the security classes return `401` with a `WWW-Authenticate: Bearer` header when credentials are missing (they historically returned `403`). So `HTTPBearer(auto_error=True)` gives the FR-001-required `401` out of the box — **no 403→401 override is needed.** This is the single most important discovery: it removes the one piece of custom wiring this slice looked like it would need.
- The config field to activate is `app/config.py:27` (`token: str | None`), read via the cached `get_settings()` accessor at `app/config.py:31`.
- Existing test style to mirror: `tests/test_health.py` (module-level `TestClient(app)`, cluster-free) and `tests/conftest.py` (env/skip helpers).
- Lesson to honor: no planning identifiers (F-02, FR-001, etc.) in code comments or docstrings — describe behavior directly, write for a newcomer.

## What We're NOT Doing

- **No token rotation, scopes, expiry, or multiple tokens.** A single static token, matching the PRD's conscious MVP shortcut.
- **No mTLS or per-token tenant binding.** Tenant identity is not derived from the token in the MVP.
- **No canonical structured error body here.** The `401` uses FastAPI's default `{"detail": ...}`; the parallel error-contract slice owns the final shape.
- **No instance routes.** Those are a later slice. This slice only adds a throwaway probe route to prove gating.
- **No gating of `/healthz`.** The liveness probe stays open by design.
- **No startup crash on unconfigured token.** Fail-closed at request time was chosen over fail-fast at boot, to avoid breaking the existing cluster-free `TestClient` tests.

## Implementation Approach

Add a small `app/auth.py` module exposing an `HTTPBearer`-based dependency callable. The dependency:

1. Declares an `HTTPBearer` security scheme instance (with a `scheme_name`/description so it renders nicely in OpenAPI). Because `auto_error=True` is the default and FastAPI ≥0.122 returns `401` on missing/malformed credentials, missing-token and non-Bearer-header cases are handled by the scheme itself.
2. Compares the presented token against the configured `settings.token` using a constant-time comparison. If the configured token is unset/empty, or the presented token doesn't match, it raises `HTTPException(status_code=401, ...)` with a `WWW-Authenticate: Bearer` header. This is where fail-closed and wrong-token rejection live.

Wire the dependency into `app/main.py` as a router-level or per-route dependency on protected routes, and add a temporary `GET /auth-check` probe route that depends on it and returns a trivial `200` body. Keep `/healthz` free of the dependency. Add cluster-free tests covering every branch.

## Critical Implementation Details

- **Do not add a 403→401 override.** It would be dead code on FastAPI 0.139.0 and could confuse a future reader. Rely on the framework default and only raise `401` yourself for the wrong-token / unconfigured-token cases.
- **Constant-time compare.** Use `secrets.compare_digest` for the token check so the comparison doesn't leak length/prefix timing information; treat an unset configured token as "no possible match" (fail closed) rather than comparing against `None`.
- **Probe route is temporary.** Clearly comment `GET /auth-check` as a temporary route that exists only to prove the gate and will be removed once real instance routes attach the same dependency. The dependency itself is permanent; the probe is not.

## Phase 1: Static Bearer auth dependency + probe route + tests

### Overview

Build the reusable auth dependency, wire it into the app with a temporary protected probe route and OpenAPI security scheme, and cover every gate branch with cluster-free tests. Single phase — the pieces are tightly coupled and small.

### Changes Required:

#### 1. Auth dependency module

**File**: `app/auth.py` (new)

**Intent**: Provide one importable FastAPI dependency that verifies the static Bearer token and rejects invalid/missing/unconfigured tokens with `401`. This is the permanent artifact every future protected route reuses.

**Contract**: Exposes an `HTTPBearer` instance and a dependency callable, e.g. `require_token(credentials: HTTPAuthorizationCredentials = Depends(bearer_scheme)) -> None` (or returns the validated token string). Behavior:
- Missing or non-`Bearer` `Authorization` header → `401` (handled by `HTTPBearer(auto_error=True)` on FastAPI ≥0.122).
- Configured token unset/empty → always raise `HTTPException(401)` (fail closed).
- Presented token != configured token (constant-time via `secrets.compare_digest`) → raise `HTTPException(401)`.
- Match → return normally (allow the request).
- All `401`s carry a `WWW-Authenticate: Bearer` header. Reads the configured token via `get_settings()` from `app/config.py`, not the environment directly.

#### 2. Wire dependency + temporary probe route into the app

**File**: `app/main.py`

**Intent**: Prove the gate works end-to-end now by attaching the dependency to a temporary probe route, and expose the Bearer scheme in OpenAPI. Leave `/healthz` open.

**Contract**: Add `GET /auth-check` depending on the auth dependency, returning a trivial `200` JSON body (e.g. `{"authenticated": true}`). The route carries a comment marking it as temporary (removed when real instance routes land). `/healthz` is unchanged and unprotected. The `HTTPBearer` scheme surfaces in the generated OpenAPI so `/docs` shows an Authorize button.

#### 3. Auth tests

**File**: `tests/test_auth.py` (new)

**Intent**: Lock in every branch of the gate, including the fail-closed default, using cluster-free `TestClient` tests that always run in CI.

**Contract**: Mirror `tests/test_health.py` style. Cases:
- No `Authorization` header → `401`.
- Malformed header (not `Bearer <token>`, empty token) → `401`.
- Wrong token → `401`.
- Correct token (matching the configured value) → `200` on `/auth-check`.
- `/healthz` reachable without a token → `200`.
- Unconfigured token (`MARIADB_API_TOKEN` unset/empty) → protected route returns `401` (fail closed).

Configuring the token per-test requires setting `MARIADB_API_TOKEN` and clearing the `get_settings` LRU cache (or overriding the settings dependency) so each test sees the intended value; use `monkeypatch` for env manipulation.

### Success Criteria:

#### Automated Verification:

- Tests pass: `uv run pytest`
- Linting passes: `uv run ruff check .`
- The auth test file exercises all six cases (no header, malformed, wrong, correct, healthz-open, unconfigured-fail-closed) and they pass.

#### Manual Verification:

- `uv run uvicorn app.main:app --reload` then `/docs` shows an "Authorize" button and `GET /auth-check` marked as secured.
- `curl -s -o /dev/null -w "%{http_code}" localhost:8000/auth-check` returns `401`; the same with `-H "Authorization: Bearer <configured-token>"` returns `200`.
- `curl` against `/healthz` with no token returns `200`.

**Implementation Note**: After completing this phase and all automated verification passes, pause here for manual confirmation from the human that the manual testing was successful before considering the slice done. Phase blocks use plain bullets — the corresponding `- [ ]` checkboxes live in the `## Progress` section at the bottom.

---

## Testing Strategy

### Unit / integration tests (all cluster-free, via `TestClient`):

- Missing `Authorization` header → `401`.
- Malformed `Authorization` header (no `Bearer ` prefix, empty credential) → `401`.
- Wrong token value → `401`.
- Correct token → `200` on the protected probe route.
- `/healthz` reachable with no token → `200`.
- Unconfigured token fails closed → `401` on the protected route.

### Manual Testing Steps:

1. Start the app; open `/docs` and confirm the Authorize button and that `GET /auth-check` is marked secured.
2. `curl` `/auth-check` with no token → `401`; with the configured token → `200`.
3. `curl` `/healthz` with no token → `200`.

## Migration Notes

None. The `token` config field already exists; this slice only begins using it. No data or schema changes.

## References

- Roadmap slice: `context/foundation/roadmap.md` (F-02, static-bearer-auth)
- Config field activated: `app/config.py:27`
- Test style to mirror: `tests/test_health.py`, `tests/conftest.py`
- FastAPI security `401` default (≥0.122.0): confirmed against installed `fastapi 0.139.0`

## Progress

> Convention: `- [ ]` pending, `- [x]` done. Append ` — <commit sha>` when a step lands. Do not rename step titles. See `references/progress-format.md`.

### Phase 1: Static Bearer auth dependency + probe route + tests

#### Automated

- [x] 1.1 Tests pass: `uv run pytest` — e46da47
- [x] 1.2 Linting passes: `uv run ruff check .` — e46da47
- [x] 1.3 Auth test file exercises all six cases and they pass — e46da47

#### Manual

- [x] 1.4 `/docs` shows Authorize button and `GET /auth-check` marked secured — e46da47
- [x] 1.5 `curl` `/auth-check` returns 401 without token, 200 with configured token — e46da47
- [x] 1.6 `curl` `/healthz` returns 200 without a token — e46da47
