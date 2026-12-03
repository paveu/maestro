<!-- PLAN-REVIEW-REPORT -->
# Plan Review: Retry-safe Instance Create

- **Plan**: context/changes/idempotent-create/plan.md
- **Mode**: Deep
- **Date**: 2026-12-03
- **Verdict**: REVISE -> SOUND after fixes
- **Findings**: 0 critical, 2 warnings, 2 observations (all fixed)

## Verdicts

| Dimension | Verdict |
|-----------|---------|
| End-State Alignment | PASS |
| Lean Execution | WARNING |
| Architectural Fitness | PASS |
| Blind Spots | WARNING |
| Plan Completeness | WARNING |

## Grounding
6/6 paths ok, 5/5 symbols ok, brief<->plan ok, Progress<->Phase ok; only non-test caller of create_instance is app/routes/instances.py:79.

## Findings

### F1 - Comparing fields the operator may rewrite

- **Severity**: WARNING
- **Impact**: MEDIUM - real tradeoff; pause to reason through it
- **Dimension**: Blind Spots / Lean Execution
- **Location**: Phase 1, matches_request
- **Detail**: Comparing rootEmptyPassword and storage size read back from the live CR risks false 409s if the operator's defaulting rewrites them; rootEmptyPassword is a constant on the API side and carries no signal. Not verifiable without a cluster.
- **Fix**: Drop rootEmptyPassword from the comparison; live test gates storage size; log differing field names on mismatch.
- **Decision**: FIXED

### F2 - Retry and mismatch paths are silent

- **Severity**: WARNING
- **Impact**: LOW - quick decision; fix is obvious and narrowly scoped
- **Dimension**: Blind Spots
- **Location**: Phase 1, create outcome
- **Detail**: No log line when a retry returns an existing instance or a conflict is refused.
- **Fix**: Info logs on both paths, with differing fields on mismatch.
- **Decision**: FIXED

### F3 - The fake client already supports reads

- **Severity**: OBSERVATION
- **Impact**: LOW - quick decision; fix is obvious and narrowly scoped
- **Dimension**: Plan Completeness
- **Location**: Phase 1, unit tests
- **Detail**: Plan said to extend the fake; it already supports a configured get result or exception (tests/test_instances.py:74-78).
- **Fix**: Reworded to "configure the existing fake".
- **Decision**: FIXED

### F4 - Phase 2 manual gate needs a cluster this machine lacks

- **Severity**: OBSERVATION
- **Impact**: LOW - quick decision; fix is obvious and narrowly scoped
- **Dimension**: Blind Spots
- **Location**: Phase 2, manual verification
- **Detail**: kind, kubectl and helm are not installed here.
- **Fix**: Added a Prerequisites section; live rows stay pending without a cluster.
- **Decision**: FIXED
