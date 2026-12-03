<!-- IMPL-REVIEW-REPORT -->
# Implementation Review: Static Bearer Auth Implementation Plan

- **Plan**: context/changes/static-bearer-auth/plan.md
- **Scope**: Phase 1 of 1
- **Date**: 2026-07-08
- **Verdict**: APPROVED
- **Findings**: 0 critical, 1 warning, 2 observations

## Verdicts

| Dimension | Verdict |
|-----------|---------|
| Plan Adherence | PASS |
| Scope Discipline | PASS |
| Safety & Quality | WARNING |
| Architecture | PASS |
| Pattern Consistency | PASS |
| Success Criteria | PASS |

## Findings

### F1 — Non-ASCII Bearer token crashes with 500 instead of 401

- **Severity**: ⚠️ WARNING
- **Impact**: 🏃 LOW — quick decision; fix is obvious and narrowly scoped
- **Dimension**: Safety & Quality
- **Location**: app/auth.py:58
- **Detail**: `secrets.compare_digest` raises `TypeError: comparing strings with non-ASCII characters is not supported` when either argument is a non-ASCII `str`. Uvicorn decodes HTTP headers as latin-1, so a client sending raw non-ASCII bytes in the `Authorization` header (e.g. `Bearer café`) reaches `compare_digest` as a non-ASCII str and triggers an unhandled `TypeError` → HTTP 500. Verified end-to-end by driving the ASGI app with raw header bytes `b'Bearer caf\xe9'` (the httpx `TestClient` masks this because it enforces ASCII client-side, so the existing tests don't catch it). The same applies if `MARIADB_API_TOKEN` is itself set to a non-ASCII value. Not an auth bypass — it still fails closed — but a 500 leaks less-graceful behavior than the intended clean 401.
- **Fix**: Compare on encoded bytes so non-ASCII input is handled cleanly: `secrets.compare_digest(credentials.credentials.encode("utf-8"), configured_token.encode("utf-8"))`. Add a regression test driving the ASGI app (or a raw-socket request) with a non-ASCII token asserting 401.
  - Strength: `compare_digest` on `bytes` accepts any byte values and stays constant-time; turns a 500 into the intended 401 with a one-line change.
  - Tradeoff: Minor — one call site; needs a non-standard test harness (raw ASGI/socket) since `TestClient` can't send the header.
  - Confidence: HIGH — TypeError and the 500 both reproduced directly.
  - Blind spot: None significant.
- **Decision**: FIXED — encoded both sides to UTF-8 bytes (app/auth.py); added test_non_ascii_token_is_rejected_cleanly driving raw ASGI.

### F2 — Stale config comment on the now-active token field

- **Severity**: ℹ️ OBSERVATION
- **Impact**: 🏃 LOW — quick decision; fix is obvious and narrowly scoped
- **Dimension**: Pattern Consistency
- **Location**: app/config.py:26
- **Detail**: The comment still reads `"Placeholder for a static Bearer token. Not yet used to gate any route."` This slice activated the field — `require_token` now gates `/auth-check` — so the comment is stale and misleading to a future reader. The plan explicitly framed config.py as "the config field being activated," so refreshing this comment was in scope.
- **Fix**: Update the comment to describe current behavior, e.g. "Static Bearer token used to gate protected routes; when unset the gate fails closed (rejects every request)."
- **Decision**: FIXED — comment updated in app/config.py to describe the active gate + fail-closed behavior.

### F3 — Generator fixtures annotated with value return types

- **Severity**: ℹ️ OBSERVATION
- **Impact**: 🏃 LOW — quick decision; fix is obvious and narrowly scoped
- **Dimension**: Pattern Consistency
- **Location**: tests/test_auth.py:25,39
- **Detail**: The `configured_token` and `unconfigured_token` fixtures `yield` (with teardown) but are annotated `-> str` / `-> None`; the accurate types are `Iterator[str]` / `Iterator[None]`. A strict type checker would flag the mismatch. `tests/test_health.py` has no fixtures, so there's no sibling convention being violated. Trivial — noted for completeness.
- **Fix**: Annotate the fixtures as `Iterator[str]` / `Iterator[None]` (import `from collections.abc import Iterator`).
- **Decision**: FIXED — fixtures annotated Iterator[str] / Iterator[None] with the collections.abc import.

## Success Criteria

- **1.1 `uv run pytest`** — PASS: 8 passed.
- **1.2 `uv run ruff check .`** — PASS: All checks passed.
- **1.3 Auth test file exercises all six cases** — PASS: no header, malformed (non-Bearer + empty), wrong, correct, healthz-open, unconfigured-fail-closed all present and asserting the intended status codes.
- **1.4–1.6 Manual** — PASS: verified via live server round-trip (401 no token, 200 correct token, 401 wrong token, 200 /healthz, `WWW-Authenticate: Bearer` present) and OpenAPI (`StaticBearerToken` scheme; `/auth-check` secured, `/healthz` open).
