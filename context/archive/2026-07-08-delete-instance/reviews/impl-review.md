<!-- IMPL-REVIEW-REPORT -->
# Implementation Review: Delete Instance (`DELETE /instances/{tenant_id}/{name}`)

- **Plan**: context/changes/delete-instance/plan.md
- **Scope**: All 3 phases (full plan)
- **Date**: 2026-07-08
- **Verdict**: APPROVED
- **Findings**: 0 critical, 0 warnings, 0 observations

## Verdicts

| Dimension | Verdict |
|-----------|---------|
| Plan Adherence | PASS |
| Scope Discipline | PASS |
| Safety & Quality | PASS |
| Architecture | PASS |
| Pattern Consistency | PASS |
| Success Criteria | PASS |

## Summary

Full-plan review across all three phases (commits 187ce99, 0712eb2, c834a9d). The
implementation is a faithful, clean mirror of the existing GET path.

- **Plan Adherence** — Every planned change verified MATCH:
  - `delete_instance` (`app/instances.py:236-247`): exact signature, namespace derived before
    the cluster call (422 fires first), `client.delete_mariadb(namespace, name)`, no not-found
    handling, newcomer-friendly docstring with no planning identifiers.
  - DELETE route (`app/routes/instances.py:101-115`): `@router.delete` with
    `status_code=HTTP_204_NO_CONTENT`, thin delegation, `delete_instance` imported alongside
    siblings, module docstring updated.
  - Unit + route tests: `_FakeClient` extended symmetrically (`delete_calls`,
    `delete_exception`); all four route contract paths covered (204, 404 not_found, 422, 401
    with `WWW-Authenticate: Bearer` and client never touched).
  - Live test (`tests/test_instances_live.py`): DELETE via `TestClient` asserting 204, bounded
    GET poll until 404, `finally` `_delete_ignoring_missing` safety net retained, docstrings
    updated (old "no delete route yet" wording removed).

- **Scope Discipline** — No scope creep. Changed files (5) exactly match the plan's file list;
  no unplanned files, no extra endpoints. All "What We're NOT Doing" boundaries respected (no
  namespace teardown, no soft-delete, no explicit PVC/secret cleanup, no bulk delete, no new
  client primitive).

- **Safety & Quality** — Delete is correctly scoped by exact `(namespace, name)`; no wildcard,
  no cross-tenant reach. `ApiException` is not swallowed — a failed delete surfaces (404 →
  not_found, else 502) and is never masked as success. Request timeout applied. Both live-test
  poll loops are deadline-bounded.

- **Architecture / Pattern Consistency** — New code mirrors `get_instance`/`read` in
  signature, namespace-derivation order, docstring voice, decorator/DI/return-annotation style,
  and test structure.

- **Success Criteria** — Automated verification re-run at review time:
  - `uv run pytest` → **71 passed** (live module skips cleanly, no cluster).
  - `uv run ruff check` → All checks passed.
  - `uv run ruff format --check` → 18 files already formatted.
  - Manual criteria (OpenAPI 204/error shape, live-cluster round-trip, `kubectl` reclamation)
    are marked complete in the plan Progress section against commit c834a9d.

## Findings

None. All dimensions PASS; no CRITICAL, WARNING, or OBSERVATION findings survived review.
