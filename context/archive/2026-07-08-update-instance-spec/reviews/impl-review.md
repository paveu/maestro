<!-- IMPL-REVIEW-REPORT -->
# Implementation Review: Update Instance Spec

- **Plan**: context/changes/update-instance-spec/plan.md
- **Scope**: Phases 1–3 of 3 (full plan)
- **Date**: 2026-07-08
- **Verdict**: NEEDS ATTENTION
- **Findings**: 0 critical, 1 warning, 3 observations

## Verdicts

| Dimension | Verdict |
|-----------|---------|
| Plan Adherence | PASS |
| Scope Discipline | PASS |
| Safety & Quality | WARNING |
| Architecture | PASS |
| Pattern Consistency | WARNING |
| Success Criteria | PASS |

## Findings

### F1 — storage_size silently dropped when combined with replicas

- **Severity**: ⚠️ WARNING
- **Impact**: 🏃 LOW — quick decision; fix is obvious and narrowly scoped
- **Dimension**: Safety & Quality
- **Location**: app/instances.py:291
- **Detail**: The service filters `provided` down to updatable fields, then only raises 422 when the result is empty. A body like `{"spec": {"replicas": 3, "storage_size": "10Gi"}}` yields `changes == {"replicas": 3}` (non-empty), so no 422 is raised — `storage_size` is silently dropped and the request returns 200. This contradicts the explicit promise in the schema docstring (app/schemas.py:88-91: "a caller who sends it gets a clear, explicit rejection … rather than having the field silently ignored") and the `update_instance` docstring. A caller intending a disk resize gets neither the resize nor the rejection. The existing test only covers `storage_size` alone (`test_update_instance_rejects_storage_only_patch_before_cluster_call`), so the combined case is untested.
- **Fix**: Reject whenever a known-but-unsupported field (`storage_size`) is present regardless of other fields — detect `provided` keys that are in the schema but not in `_UPDATABLE_SPEC_FIELDS` and raise 422 before filtering. Add a unit test for the combined `{replicas, storage_size}` case.
- **Decision**: FIXED (app/instances.py:287-303 rejects any unsupported field before filtering; added test_update_instance_rejects_storage_with_replicas_before_cluster_call)

### F2 — Name validation diverges from get_instance/delete_instance siblings

- **Severity**: 🔵 OBSERVATION
- **Impact**: 🔎 MEDIUM — real tradeoff; pause to reason through it
- **Dimension**: Pattern Consistency
- **Location**: app/instances.py:285
- **Detail**: `update_instance` calls `validate_instance_name(name)`, but the sibling single-instance operations `get_instance` (line 234) and `delete_instance` (line 247) do not — they let the cluster 404 on a bad name. An identical invalid name (e.g. `Bad_Name`) therefore yields 422 on PATCH but 404 on GET/DELETE across the three `/{tenant_id}/{name}` endpoints. Validating early is arguably better, but the inconsistency is a real behavioral mismatch. The plan explicitly directed reusing `validate_instance_name`, so PATCH follows the plan — the divergence is between the plan's PATCH design and the pre-existing GET/DELETE behavior.
- **Fix**: Accept as-is (PATCH validation is the safer contract and matches the plan), or align all three endpoints for a uniform contract in a follow-up.
- **Decision**: SKIPPED (accepted as-is — PATCH validation matches the plan and is the safer contract)

### F3 — Live round-trip cannot prove the merge mutated anything

- **Severity**: 🔵 OBSERVATION
- **Impact**: 🏃 LOW — quick decision; fix is obvious and narrowly scoped
- **Dimension**: Success Criteria
- **Location**: tests/test_instances_live.py:60,189-193
- **Detail**: `_PATCHED_REPLICAS = 1` and the created instance already defaults to 1 replica, so the read-back assertion `patched_cr.spec.replicas == 1` passes whether or not the patch changed anything. What the test does legitimately prove is that a plain-dict body is accepted as a merge-patch (the `status_code == 200` assertion at line 184 would fail on a wrong content type). The code comment is candid about the operator's single-replica constraint for standalone instances, so this is a documentation-vs-assertion gap, not a correctness bug. The plan's "bounded poll confirms reconcile" wording was not implemented literally, but the substitution is justified given the value is unchanged.
- **Fix**: Soften the docstring claim to match what the assertion actually proves (merge-patch content type accepted), or note the single-replica constraint explicitly in the assertion.
- **Decision**: FIXED (tests/test_instances_live.py:186-191 comment now states the check confirms the merge-patch landed, not that the replica count changed)

### F4 — Live test uses single read instead of planned bounded poll

- **Severity**: 🔵 OBSERVATION
- **Impact**: 🏃 LOW — quick decision; fix is obvious and narrowly scoped
- **Dimension**: Plan Adherence
- **Location**: tests/test_instances_live.py:189-193
- **Detail**: The plan specified a "bounded poll (reusing `_READY_TIMEOUT_SECONDS` / `_POLL_INTERVAL_SECONDS`) confirming the operator reconciles the new replica count." The implementation instead does a single direct `get_mariadb` read asserting `spec.replicas == _PATCHED_REPLICAS`. This is a deliberate, justified deviation — patching to `replicas=1` (the only value the operator accepts for a standalone MariaDB) means a reconcile poll would observe no change, so verifying the merge-patch landed on the live spec is the meaningful check. Minor drift from the plan text, sound in substance.
- **Fix**: Accept as-is; the deviation is documented in the test and technically better than a meaningless poll.
- **Decision**: SKIPPED (accepted as-is — deviation is justified and documented in the test)
