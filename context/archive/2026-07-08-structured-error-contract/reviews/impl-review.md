<!-- IMPL-REVIEW-REPORT -->
# Implementation Review: Structured Error Contract

- **Plan**: context/changes/structured-error-contract/plan.md
- **Scope**: Phase 1 of 1
- **Date**: 2026-07-08
- **Verdict**: NEEDS ATTENTION (both findings resolved during triage — see Decisions)
- **Findings**: 0 critical, 1 warning, 1 observation — all fixed

## Verdicts

| Dimension | Verdict |
|-----------|---------|
| Plan Adherence | WARNING |
| Scope Discipline | PASS |
| Safety & Quality | PASS |
| Architecture | PASS |
| Pattern Consistency | PASS |
| Success Criteria | PASS |

## Findings

### F1 — Framework 404/405 not reshaped; docstring overstates coverage

- **Severity**: ⚠️ WARNING
- **Impact**: 🏃 LOW — quick decision; fix is obvious and narrowly scoped
- **Dimension**: Plan Adherence
- **Location**: app/errors.py:191 (registration), app/errors.py:185-186 & 3-8 (docstrings)
- **Detail**: The handler is registered against `fastapi.HTTPException`. Starlette's router raises the BASE `starlette.exceptions.HTTPException` for routing errors (unknown path → 404, wrong method → 405). Handler lookup walks the raised exception's MRO, and the base class's MRO does not include the `fastapi.HTTPException` subclass — so those fall through to FastAPI's default handler. Verified empirically: `404 unknown route → {"detail": "Not Found"}`, `405 → {"detail": "Method Not Allowed"}`, `401 auth → {"code": "unauthorized", ...}` (reshaped). The 401 is reshaped only because `HTTPBearer` raises `fastapi.HTTPException`, not because subclass registration catches Starlette-raised errors. The plan's explicit requirement (catch framework-internal auth 401) IS met, but `register_exception_handlers`'s docstring claims "framework-internal HTTP errors are reshaped too" and the module docstring says "Every failure ... is turned into one consistent JSON shape" — both overstate actual coverage. No information leak (default detail strings are generic); this is a shape/consistency + docstring-accuracy gap.
- **Fix A ⭐ Recommended**: Register against `starlette.exceptions.HTTPException`.
  - Strength: `fastapi.HTTPException` subclasses it, so this still catches the 401 (headers preserved) AND the router's 404/405 — delivering the "one consistent shape" invariant the module docstring already promises, and making the docstring true.
  - Tradeoff: 404/405 bodies change shape too; harmless (generic strings), arguably the intended contract.
  - Confidence: HIGH — class hierarchy and behavior verified empirically.
  - Blind spot: None significant; existing tests still pass under the change.
- **Fix B**: Keep scope as-is; correct the two docstrings to match reality.
  - Strength: Minimal; honors the literal plan (enumerated only 401/422/operator/500, not 404/405).
  - Tradeoff: API still returns two different error shapes; a bad path yields `{"detail": ...}`.
  - Confidence: HIGH — pure doc edit.
  - Blind spot: Future routes' 404/405s remain off-contract.
- **Decision**: FIXED via Fix A — registered against `starlette.exceptions.HTTPException`; 404/405 now reshaped, 401 + `WWW-Authenticate` preserved; both docstrings corrected. Verified empirically + 18 tests pass.

### F2 — Operator tests never exercise a populated `ApiException.body`

- **Severity**: 🔎 OBSERVATION
- **Impact**: 🏃 LOW — quick decision; fix is obvious and narrowly scoped
- **Dimension**: Success Criteria
- **Location**: app/main.py:85-88 (probe), tests/test_errors.py:118,135
- **Detail**: The plan's test intent says "in all operator cases the raw ApiException.body string does NOT appear." The probe sets `reason` but never sets `body`, and the operator tests assert only that the `reason` text is absent. The handler is correct (never references `exc.body`), so behavior is sound — but the tests don't literally assert on a non-empty `body`. Minor coverage nuance, no code defect.
- **Fix**: Set a recognizable `body="..."` on the probe's `ApiException` and add an assertion that it's absent from the response — closes the gap to the plan's wording.
- **Decision**: FIXED — probe now sets `error.body` to a recognizable raw-detail marker (`.body` is settable only post-construction, not via kwarg); both operator tests assert `OPERATOR_BODY_MARKER not in response.text`. 18 tests pass.
