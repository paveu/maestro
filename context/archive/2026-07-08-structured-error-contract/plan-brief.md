# Structured Error Contract — Plan Brief

> Full plan: `context/changes/structured-error-contract/plan.md`

## What & Why

Give the API one structured error response shape — `{code, message}` — and the exception handlers that map every failure onto it, so raw Kubernetes internals are never leaked to the caller. This is the audited-boundary value proposition made concrete: the platform never sees a raw operator/API-server error, only a clean, consistent contract (FR-007).

## Starting Point

The scaffolded app has a working auth gate (`app/auth.py` raises `HTTPException(401)`) and a Kubernetes client wrapper (`app/k8s.py`) that deliberately lets `ApiException` propagate "to be translated elsewhere" — this slice is that elsewhere. Today there is no error contract: an operator error would surface as FastAPI's default 500 with whatever the client leaked, and the auth 401 uses the default `{"detail": ...}` body.

## Desired End State

Every error — auth 401, validation 422, operator error, and unexpected bug — returns the same `{code, message}` JSON body. No response ever contains a raw `ApiException.body`, pydantic internals, or a stack trace. The 401 keeps its `WWW-Authenticate: Bearer` header, and the error model appears in the OpenAPI schema.

## Key Decisions Made

| Decision                        | Choice                                                    | Why (1 sentence)                                                            | Source |
| ------------------------------- | --------------------------------------------------------- | --------------------------------------------------------------------------- | ------ |
| Error body shape                | `{code, message}` only                                    | Minimal stable contract a service caller can branch on; no over-engineering. | Plan   |
| Operator error → HTTP status    | Pass through safe statuses (400/404/409/422), else 502    | Caller learns not-found vs conflict vs upstream-failure without seeing raw K8s detail. | Plan   |
| Existing `HTTPException` (401)  | Global handler reshapes the body, auth.py untouched       | Zero rework in the done auth slice; one shape across all paths, incl. framework-internal 401s. | Plan   |
| Validation errors               | Reshape to contract at 422, generic message               | Consistent shape, correct status, no pydantic internals leaked.             | Plan   |
| Unexpected exceptions           | Catch-all 500, internals logged not leaked                | Guarantees the "never leak" invariant even for unforeseen bugs.             | Plan   |
| Prove operator mapping          | Temporary `/error-check` probe route                      | Exercises `ApiException` mapping end-to-end before S-01 routes exist (same pattern F-02 used). | Plan   |

## Scope

**In scope:** `ErrorResponse` model; four exception handlers (validation, `HTTPException`, `ApiException`, catch-all); handler registration; temporary operator-error probe; cluster-free tests.

**Out of scope:** per-field `details`, request-id field, changes to `auth.py` or `MariaDBClient`, real instance routes, structured-logging/observability layer, passing through arbitrary upstream statuses.

## Architecture / Approach

A new `app/errors.py` owns the whole contract: one Pydantic `ErrorResponse` model, a small status→code map, an `ApiException` status-mapping function (safe-status allowlist else 502, never touching `.body`), and four handlers producing that model's body. A `register_exception_handlers(app)` call wires them in `app/main.py`; a temporary `/error-check` route raises a synthetic `ApiException` (status chosen by query param) so the mapping is provably exercised through a real request.

## Phases at a Glance

| Phase                                                  | What it delivers                                        | Key risk                                                                 |
| ------------------------------------------------------ | ------------------------------------------------------- | ------------------------------------------------------------------------ |
| 1. Error contract + handlers + probe + tests           | The model, four handlers, registration, probe, tests    | Losing the `WWW-Authenticate: Bearer` header when reshaping the 401; not catching framework-internal HTTP errors. |

**Prerequisites:** F-01 (app skeleton) and F-02 (auth) — both done and archived.
**Estimated effort:** ~1 session, single phase.

## Open Risks & Assumptions

- The global `HTTPException` handler must be registered against the class FastAPI actually raises so framework-internal 401s (missing/malformed Bearer header) are also reshaped — verified by a test on the no-token path.
- `ApiException.status` can be `None`/non-int; the mapping must default those to 502 rather than crash.
- The auth 401 body shape changes from `{"detail": ...}` to `{"code", "message"}`; the only current consumer is the test suite (updated here) — no external client depends on the old shape.

## Success Criteria (Summary)

- Every error response — 401, 422, operator error, 500 — carries the same `{code, message}` body.
- No response leaks a raw `ApiException.body`, pydantic internals, or a stack trace; the 401 keeps `WWW-Authenticate: Bearer`.
- `uv run pytest` and `uv run ruff check .` both green with the new cluster-free tests.
