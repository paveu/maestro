# Structured Error Contract Implementation Plan

## Overview

Give the API a single structured error response shape and the exception handlers that map every failure onto it, so a caller always sees the same `{code, message}` JSON body and never sees raw Kubernetes internals. This slice defines one Pydantic error model and registers four global exception handlers on the FastAPI app: for request-validation failures (422), for `HTTPException` (the existing auth 401 plus any future 404/409, with response headers like `WWW-Authenticate` preserved), for the Kubernetes client's `ApiException` (caller-meaningful statuses passed through, everything else collapsed to 502, the raw error body never leaked), and a catch-all for unexpected exceptions (500, internals logged server-side but never in the body). A temporary throwaway probe route exercises the operator-error mapping end-to-end before the real instance routes exist. All tests are cluster-free and run in CI.

## Current State Analysis

The application is a scaffolded FastAPI app with a working auth gate and a Kubernetes client wrapper, but no error contract yet. Relevant to this slice:

- **The operator client deliberately lets raw errors propagate.** `app/k8s.py:59-67` documents that `MariaDBClient` leaves `ApiException` to propagate unchanged because "translating them into the application's error format is handled elsewhere." *This slice is that "elsewhere."* Today an unhandled `ApiException` would surface as FastAPI's default 500 with whatever the client put in it — a leak.
- **Auth already raises `HTTPException(401)` with a default body.** `app/auth.py:72-82` builds `HTTPException(status_code=401, detail=..., headers={"WWW-Authenticate": "Bearer"})`. FastAPI's default handler renders this as `{"detail": "..."}`. The F-02 plan explicitly deferred the canonical error body to this slice, so auth is meant to stay untouched and have its body reshaped globally — but the reshaping **must preserve the `WWW-Authenticate` header**, which is part of the 401 HTTP contract.
- **No instance routes exist yet.** The only routes are `GET /healthz` (open) and `GET /auth-check` (gated probe, `app/main.py:35`). Operator errors have no natural trigger yet, so — exactly as F-02 did for auth — this slice adds a temporary probe route to prove the `ApiException` mapping end-to-end.
- **Testing convention is two-tiered and these tests are cluster-free.** `tests/test_health.py` / `tests/test_auth.py` use a module-level `TestClient(app)` and always run in CI; `tests/conftest.py` gates live-cluster tests. Every test in this slice is cluster-free (a synthetic `ApiException` needs no cluster) and belongs in the always-run tier.
- **`ApiException` shape (verified against installed client).** `kubernetes.client.rest.ApiException` carries `.status` (int), `.reason` (str), `.body` (raw JSON string from the API server), and `.headers`. The `.body` is precisely what must never reach the caller.

## Desired End State

Every error response from the API — a missing/invalid token (401), a validation failure (422), an operator/API-server error surfaced through a route (mapped status), and an unexpected bug (500) — carries the same JSON body: `{"code": "<stable-string>", "message": "<human-readable>"}`. No response ever contains a raw Kubernetes `ApiException.body`, pydantic internals, or a Python stack trace. The 401 still carries its `WWW-Authenticate: Bearer` header. The error model appears in the generated OpenAPI schema. A temporary `/error-check` probe demonstrates operator-error mapping and is clearly marked for removal when the instance routes land.

**How to verify:** `uv run pytest` passes with new error-contract tests green (all cluster-free); `uv run ruff check .` clean; manually, `curl` against `/auth-check` with no token returns a `{"code": ..., "message": ...}` body (not `{"detail": ...}`) with a `WWW-Authenticate: Bearer` header, and `curl` against the probe returns the mapped status with a structured body and no Kubernetes internals.

### Key Discoveries:

- `app/k8s.py:59-67` is the explicit hand-off point: the client wrapper leaves `ApiException` to propagate on purpose so this slice can map it.
- `app/auth.py:72-82` raises `HTTPException(401)` with a `WWW-Authenticate: Bearer` header — the global `HTTPException` handler must copy that header through onto the reshaped response, or the 401 loses part of its contract.
- FastAPI overrides: register handlers with `app.add_exception_handler(...)` (or `@app.exception_handler(...)`). Overriding `fastapi.exceptions.RequestValidationError` replaces the default 422; overriding `starlette.exceptions.HTTPException` (FastAPI re-exports `fastapi.HTTPException`) catches both app-raised and framework-internal HTTP errors. Confirm the exact class to register against so framework-internal 401s (missing/malformed header, raised inside `HTTPBearer`) are also reshaped.
- `ApiException.status` can be `None` (constructed without an HTTP response); the mapping must treat a missing/non-int status as "unknown" → 502.
- Test style to mirror: `tests/test_auth.py` (module-level `TestClient(app)`, cluster-free, per-branch cases).
- Lesson to honor: no planning identifiers (F-03, FR-007, etc.) in code comments or docstrings — describe behavior directly, write for a newcomer.

## What We're NOT Doing

- **No `details` / per-field error list.** The contract is `{code, message}` only; sanitized field-level validation detail is deferred (it would reintroduce a `details` field we chose to omit).
- **No request-id / correlation-id field.** Not part of the MVP error shape.
- **No changes to `app/auth.py`.** Auth keeps raising `HTTPException(401)`; only the global handler reshapes its body. Re-touching the done, reviewed auth slice is out of scope.
- **No changes to `MariaDBClient` behavior.** The client still lets `ApiException` propagate; mapping stays at the app boundary, not in the client.
- **No real instance routes.** Those are S-01. This slice adds only a throwaway probe to exercise operator-error mapping.
- **No per-exception logging framework / structured logging setup.** The catch-all logs the real exception server-side with the standard library logger; a full observability layer is out of scope (PRD Non-Goals).
- **No leaking of upstream statuses beyond a safe allowlist.** Arbitrary/unknown/5xx operator statuses collapse to 502 rather than being passed through.

## Implementation Approach

Add a small `app/errors.py` module that owns the entire contract:

1. **One Pydantic model** — `ErrorResponse` with `code: str` and `message: str` — so the shape is declared once and shows up in OpenAPI. A tiny helper builds a `JSONResponse` from a status, code, and message (and optional headers to carry through).
2. **Four exception handlers**, each producing that model's body:
   - `RequestValidationError` → 422, `code="validation_error"`, a stable generic message (no pydantic internals echoed).
   - `HTTPException` → the exception's own `status_code`, a `code` derived from the status (e.g. a small status→code map with a sensible default), the exception's `detail` as the message, and **any headers on the exception copied through** (preserves `WWW-Authenticate: Bearer`).
   - `ApiException` → a status-mapping function: pass through a small allowlist of caller-meaningful statuses (404, 409, 422, 400), collapse everything else — including `None`, 5xx, and unknown — to 502; `code` derived from the resulting status; a generic message; **never** the raw `.body`.
   - `Exception` (catch-all) → 500, `code="internal_error"`, a fixed generic message; log the real exception server-side.
3. **Register the handlers** in `app/main.py` via `add_exception_handler`, and add a temporary `GET /error-check` probe that raises a synthetic `ApiException` (and/or accepts a query param to pick which error type to raise) so the mapping is provably exercised through a real request. Mark it clearly as temporary, to be removed when instance routes land.
4. **Cluster-free tests** in `tests/test_errors.py` covering every handler branch plus the reshaped auth 401 with its header preserved.

## Critical Implementation Details

- **Preserve response headers when reshaping `HTTPException`.** The auth 401 carries `WWW-Authenticate: Bearer`; the global handler must copy `exc.headers` onto the `JSONResponse` or the 401 silently loses part of its HTTP contract. This is the single easiest thing to miss in this slice.
- **Register against the class FastAPI actually raises for HTTP errors.** FastAPI's `HTTPException` subclasses Starlette's; framework-internal 401s (missing/malformed Bearer header, raised inside the security scheme) must also be reshaped. Verify by testing that a no-token request to `/auth-check` returns the `{code, message}` body, not the default `{"detail": ...}`.
- **`ApiException.status` may be `None` or non-int.** Guard the status-mapping function so a missing/unparseable status maps to 502, not a crash.
- **The catch-all must be registered for bare `Exception`** and must never place the exception text in the response body — log it, return a fixed generic message. In tests, assert the body contains no substring of the raised exception's message.

## Phase 1: Structured error contract + handlers + probe + tests

### Overview

Build the error model and the four exception handlers in a new `app/errors.py`, register them on the app, add a temporary probe route that triggers operator-error mapping, and cover every branch with cluster-free tests. Single phase — the model, handlers, probe, and tests are small and tightly coupled (mirrors the F-02 slice's single-phase shape).

### Changes Required:

#### 1. Error contract module

**File**: `app/errors.py` (new)

**Intent**: Own the single structured error shape and the four handlers that map validation, HTTP, operator, and unexpected errors onto it. This is the permanent artifact every future route's error path plugs into.

**Contract**: Exposes:
- `ErrorResponse` — a Pydantic model with `code: str` and `message: str` (shows up in OpenAPI).
- A small helper that builds a `fastapi.responses.JSONResponse` from `(status_code, code, message, headers=None)` using the model.
- A status→code derivation (a small map with a default) shared by the handlers.
- An `ApiException` status-mapping function: allowlist `{400, 404, 409, 422}` passed through, all else (incl. `None`, 5xx, unknown) → `502`. Never reads/forwards `ApiException.body`.
- Four handler callables — for `RequestValidationError`, `fastapi.HTTPException` (registered so it also catches framework-internal HTTP errors), `kubernetes.client.rest.ApiException`, and bare `Exception`. The `HTTPException` handler copies `exc.headers` through. The `Exception` handler logs the real exception via the standard `logging` module and returns a fixed generic 500 body.
- A registration function (e.g. `register_exception_handlers(app)`) that wires all four via `add_exception_handler`, called from `app/main.py`.

#### 2. Register handlers + temporary operator-error probe

**File**: `app/main.py`

**Intent**: Activate the contract app-wide and prove the operator-error mapping end-to-end now, before real instance routes exist.

**Contract**: Call `register_exception_handlers(app)` after the app is constructed. Add a temporary `GET /error-check` route that raises a synthetic `kubernetes.client.rest.ApiException` (e.g. accepting a `status` query param so a test can pick 404/409/500 and assert the mapping) so the `ApiException` handler is exercised through a real request. The route carries a comment marking it temporary — removed when the real instance routes land and naturally trigger operator errors. `/healthz` and `/auth-check` behavior is otherwise unchanged (but `/auth-check`'s 401 body is now reshaped by the global handler).

#### 3. Error contract tests

**File**: `tests/test_errors.py` (new)

**Intent**: Lock in every handler branch and the "never leak" invariant, using cluster-free `TestClient` tests that always run in CI.

**Contract**: Mirror `tests/test_auth.py` style (module-level `TestClient(app)`). Cases:
- Auth 401 (no token / wrong token) now returns `{"code": ..., "message": ...}` — not `{"detail": ...}` — **and** still carries the `WWW-Authenticate: Bearer` header.
- Validation error (drive a route/param that fails validation) → 422 with `code == "validation_error"` and a generic message (assert no pydantic internal fields leak).
- Operator error via the probe: a passthrough status (e.g. 404, 409) → same status with structured body; an unknown/5xx status (e.g. 500) → 502; in all operator cases assert the raw `ApiException.body` string does **not** appear anywhere in the response.
- Catch-all: a route/handler that raises an unexpected exception → 500 with `code == "internal_error"` and a fixed generic message; assert the raised exception's text is absent from the body. (Set the `TestClient` to not re-raise server exceptions so the handler is exercised.)
- Every error body validates against the `ErrorResponse` shape (has exactly `code` and `message`).

### Success Criteria:

#### Automated Verification:

- Tests pass: `uv run pytest`
- Linting passes: `uv run ruff check .`
- The error test file exercises all handler branches (validation 422, auth 401 with preserved header, operator passthrough status, operator→502 collapse, catch-all 500) and they pass.
- No response body in any test contains a raw `ApiException.body` string or a raised exception's message text.

#### Manual Verification:

- `uv run uvicorn app.main:app --reload`, then `/docs` shows the `ErrorResponse` schema in the OpenAPI components.
- `curl -i localhost:8000/auth-check` (no token) returns a `{"code": ..., "message": ...}` body and a `WWW-Authenticate: Bearer` header.
- `curl -i "localhost:8000/error-check?status=404"` returns 404 with a structured body and no Kubernetes internals; `?status=500` returns 502.

**Implementation Note**: After completing this phase and all automated verification passes, pause here for manual confirmation from the human that the manual testing was successful before considering the slice done. Phase blocks use plain bullets — the corresponding `- [ ]` checkboxes live in the `## Progress` section at the bottom.

---

## Testing Strategy

### Unit / integration tests (all cluster-free, via `TestClient`):

- Auth 401 body reshaped to `{code, message}` with `WWW-Authenticate: Bearer` preserved.
- Validation error → 422, `code == "validation_error"`, generic message, no pydantic internals.
- Operator error (synthetic `ApiException`): allowlisted status (404/409) passed through; unknown/5xx (e.g. 500) collapsed to 502; raw `.body` never present in the response.
- Unexpected exception → 500, `code == "internal_error"`, fixed generic message, exception text absent from body.
- Every error body has exactly `code` and `message`.

### Manual Testing Steps:

1. Start the app; open `/docs` and confirm the `ErrorResponse` schema is present.
2. `curl -i` `/auth-check` with no token → structured body + `WWW-Authenticate: Bearer`.
3. `curl -i` the probe with `?status=404` → 404 structured; `?status=500` → 502; confirm no Kubernetes internals in either.

## Migration Notes

None. No data or schema changes. The auth 401 body shape changes from `{"detail": ...}` to `{"code": ..., "message": ...}`; the only consumer today is the test suite (updated in this slice) and there is no external client depending on the old shape.

## References

- Roadmap slice: `context/foundation/roadmap.md` (F-03, structured-error-contract)
- Hand-off point mapped here: `app/k8s.py:59-67` (client leaves `ApiException` to propagate)
- Header to preserve: `app/auth.py:72-82` (`WWW-Authenticate: Bearer`)
- Test style to mirror: `tests/test_auth.py`, `tests/test_health.py`
- Prior slice pattern (temporary probe route): `context/archive/2026-07-08-static-bearer-auth/plan.md`

## Progress

> Convention: `- [ ]` pending, `- [x]` done. Append ` — <commit sha>` when a step lands. Do not rename step titles. See `references/progress-format.md`.

### Phase 1: Structured error contract + handlers + probe + tests

#### Automated

- [x] 1.1 Tests pass: `uv run pytest` — dc48453
- [x] 1.2 Linting passes: `uv run ruff check .` — dc48453
- [x] 1.3 Error test file exercises all handler branches (validation 422, auth 401 with preserved header, operator passthrough, operator→502, catch-all 500) and they pass — dc48453
- [x] 1.4 No response body contains a raw `ApiException.body` string or a raised exception's message text — dc48453

#### Manual

- [x] 1.5 `/docs` shows the `ErrorResponse` schema in the OpenAPI components — dc48453
- [x] 1.6 `curl -i` `/auth-check` (no token) returns `{code, message}` body with `WWW-Authenticate: Bearer` header — dc48453
- [x] 1.7 `curl -i` probe with `?status=404` returns 404 structured (no K8s internals); `?status=500` returns 502 — dc48453
