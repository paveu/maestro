# Static Bearer Auth — Plan Brief

> Full plan: `context/changes/static-bearer-auth/plan.md`

## What & Why

Turn the existing but inert `token` config field into a real authentication gate. A reusable FastAPI dependency verifies a static Bearer token on protected routes; requests with a missing, malformed, or wrong token are rejected with `401` and never reach a cluster operation. This is the foundation that gates every future instance route — the product invariant "auth on every route, nothing touched in the cluster without a valid token."

## Starting Point

The app boots and does a verified MariaDB Operator round-trip, but has only an open `GET /healthz` route and no auth. `app/config.py:27` already declares an unused `token: str | None` field (env `MARIADB_API_TOKEN`) explicitly waiting to gate routes. No instance routes exist yet — they arrive in a later slice.

## Desired End State

A valid static token reaches a protected route (`200`); missing/malformed/wrong tokens are rejected (`401`) before any handler runs; an unset token fails closed (rejects all). `/healthz` stays open. `/docs` shows an Authorize button for the Bearer scheme. The auth dependency is a single importable callable future routes attach with one line.

## Key Decisions Made

| Decision                        | Choice                                  | Why (1 sentence)                                                                              | Source |
| ------------------------------- | --------------------------------------- | --------------------------------------------------------------------------------------------- | ------ |
| 401 error body                  | FastAPI default `{"detail": ...}`       | Avoids coupling to the parallel error-contract slice, which will reshape all 401s globally.   | Plan   |
| Unconfigured token behavior     | Fail closed (reject all)                | A misconfigured deploy denies access rather than silently allowing it.                        | Plan   |
| Proving the gate now            | Temporary `GET /auth-check` probe route | Proves the dependency end-to-end before instance routes exist; the probe is removed later.    | Plan   |
| OpenAPI integration             | `HTTPBearer` security scheme            | Self-documenting Authorize button for the service-to-service caller.                          | Plan   |
| Test depth                      | Core branches + unconfigured-fail-closed | Covers every gate branch and locks the riskiest security default as a regression guard.       | Plan   |
| 403→401 override                | Not needed                              | FastAPI 0.139.0 (≥0.122) already returns `401` on missing Bearer credentials — no custom code. | Plan   |

## Scope

**In scope:** an `HTTPBearer`-based auth dependency (`app/auth.py`); constant-time token compare; fail-closed on unset token; a temporary protected probe route; OpenAPI security scheme; cluster-free auth tests; `/healthz` stays open.

**Out of scope:** token rotation/scopes/expiry, mTLS, per-token tenant binding, the canonical structured error body (parallel slice), instance routes, gating `/healthz`, startup crash on unconfigured token.

## Architecture / Approach

New `app/auth.py` exposes an `HTTPBearer` scheme + a `require_token` dependency. `HTTPBearer(auto_error=True)` handles missing/malformed headers (→ `401` on FastAPI ≥0.122); the dependency adds the wrong-token and fail-closed checks via `secrets.compare_digest` against `get_settings().token`. `app/main.py` attaches it to a temporary `GET /auth-check` route and leaves `/healthz` open. Tests mirror `tests/test_health.py` (module-level `TestClient`, cluster-free).

## Phases at a Glance

| Phase                                              | What it delivers                                                        | Key risk                                                              |
| -------------------------------------------------- | ----------------------------------------------------------------------- | -------------------------------------------------------------------- |
| 1. Auth dependency + probe route + tests           | Reusable gate, wired probe route, OpenAPI scheme, full branch coverage  | Per-test token config needs `get_settings` cache clearing/monkeypatch |

**Prerequisites:** F-01 scaffold (done) — app skeleton, `config.py` token field, test harness all present.
**Estimated effort:** ~1 short session, single phase.

## Open Risks & Assumptions

- Assumes FastAPI stays ≥0.122 so the `401` default holds; if pinned lower, a 403→401 override would be needed (verified: 0.139.0 installed).
- The temporary `/auth-check` probe must be removed when real instance routes attach the same dependency — a tracked cleanup, not permanent surface.
- Per-test settings caching (`get_settings` LRU) must be cleared or dependency-overridden or tests will see stale token values.

## Success Criteria (Summary)

- A request without a valid token cannot reach a protected route — it gets `401` and no handler runs.
- An unset token rejects everything (fail closed); `/healthz` stays reachable without a token.
- `/docs` shows the Authorize button; all six auth test cases pass in CI without a cluster.
