<!-- IMPL-REVIEW-REPORT -->
# Implementation Review: Retry-safe Instance Create

- **Plan**: context/changes/idempotent-create/plan.md
- **Scope**: Phases 1-2 of 2 (full plan; cluster-dependent manual rows pending)
- **Date**: 2026-12-03
- **Verdict**: NEEDS ATTENTION -> APPROVED after triage (F1-F4 fixed, F5 follow-ups)
- **Findings**: 0 critical, 2 warnings, 3 observations

## Verdicts

| Dimension | Verdict |
|-----------|---------|
| Plan Adherence | PASS (7/7 MATCH) |
| Scope Discipline | PASS |
| Safety & Quality | WARNING |
| Architecture | PASS |
| Pattern Consistency | WARNING |
| Success Criteria | WARNING (lint PASS, 99 tests PASS, 1 pre-existing env failure, live rows pending: no cluster) |

## Findings

### F1 - Retry of an instance that is being deleted returns 200

- **Severity**: WARNING
- **Impact**: MEDIUM - real tradeoff; pause to reason through it
- **Dimension**: Safety & Quality
- **Location**: app/instances.py:302-328
- **Detail**: A resource with `metadata.deletionTimestamp` set (finalizers still running) still exists, so create returns 409, the read succeeds and the fields match. The retry is answered 200, possibly with status Ready, for an instance that is about to disappear: the caller is told "exactly one" while the real end state is none. Same root cause makes the new live test flaky: it deletes a leftover and immediately POSTs, which can return 200 instead of 201 while finalizers run.
- **Fix**: If the existing resource has a deletionTimestamp, raise a structured 409 "instance is being deleted; retry once it is gone"; unit test for it; in the live test, wait until the leftover is gone before the first POST.
  - Strength: Keeps the "exactly one intended instance" and "no false Ready" guarantees on the new path.
  - Tradeoff: Caller must retry later instead of getting an immediate answer.
  - Confidence: HIGH - Kubernetes keeps terminating objects visible and blocks same-name creates until they are gone.
  - Blind spot: Exact operator finalizer timing not observed on a live cluster.
- **Decision**: FIXED - 409 "being deleted" when deletionTimestamp is set (app/instances.py), unit test test_create_instance_existing_being_deleted_is_409_not_success, live test waits for leftovers to be gone.

### F2 - API tests set a private attribute of the fake

- **Severity**: WARNING
- **Impact**: LOW - quick decision; fix is obvious and narrowly scoped
- **Dimension**: Pattern Consistency
- **Location**: tests/test_instances_api.py:264, 288, 308
- **Detail**: New tests assign `fake_client._fetched`; elsewhere the fake is configured through public attributes (`create_exception`, `get_exception`).
- **Fix**: Make `fetched` a public attribute on the API fake and use it in the new tests.
- **Decision**: FIXED - public `fetched` attribute on the API test fake; no private attribute access left.

### F3 - Vanished-after-conflict path returns the generic upstream message

- **Severity**: OBSERVATION
- **Impact**: LOW - quick decision; fix is obvious and narrowly scoped
- **Dimension**: Safety & Quality
- **Location**: app/instances.py:304-306
- **Detail**: Re-raising the original ApiException yields 409 "The upstream Kubernetes API returned an error." For an identical retry that raced a delete, that is unhelpful. Not recreating is still the right call.
- **Fix**: Raise HTTPException(409) saying the instance was being removed and the request can be retried.
- **Decision**: FIXED - vanished-after-conflict now raises a structured 409 asking the caller to retry (create still never re-attempted); unit test updated.

### F4 - README names only replicas and storage size as clash fields

- **Severity**: OBSERVATION
- **Impact**: LOW - quick decision; fix is obvious and narrowly scoped
- **Dimension**: Plan Adherence
- **Location**: README.md (Retry-safe create bullet)
- **Detail**: The tenant and managed-by labels are compared too (a same-named MariaDB not created by this service is refused).
- **Fix**: Mention that a resource not created by this API under the same name is also a 409.
- **Decision**: FIXED - README Retry-safe create bullet mentions foreign same-named resources and the being-deleted 409.

### F5 - Follow-ups outside this change

- **Severity**: OBSERVATION
- **Impact**: LOW - quick decision; fix is obvious and narrowly scoped
- **Dimension**: Success Criteria
- **Location**: app/routes/instances.py (get_client dependency), app/errors.py:168
- **Detail**: (a) Pre-existing: without a kubeconfig, `get_client` fails before body validation, so an invalid body returns 500 instead of 422 (`test_validation_error_is_reshaped_without_leaking_internals` fails on this machine, also on the base commit). (b) Kubernetes client timeouts are not ApiException and surface as a generic 500 (frame finding).
- **Fix**: Open two follow-up changes; not in this scope.
- **Decision**: FOLLOW-UP - opened changes validate-before-cluster-client and map-kube-client-timeouts.
