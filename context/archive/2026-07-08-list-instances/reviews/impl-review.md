<!-- IMPL-REVIEW-REPORT -->
# Implementation Review: List Instances (`GET /instances`)

- **Plan**: context/changes/list-instances/plan.md
- **Scope**: Phases 1–3 of 3 (full plan)
- **Date**: 2026-07-08
- **Verdict**: NEEDS ATTENTION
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

### F1 — `tenant_id` filter accepts selector metacharacters (validation gap)

- **Severity**: ⚠️ WARNING
- **Impact**: 🔎 MEDIUM — real tradeoff; pause to reason through it
- **Dimension**: Safety & Quality
- **Location**: app/instances.py:94-104 (`tenant_label_value`), interpolated at app/instances.py:252-257
- **Detail**: `tenant_label_value` sanitizes only partially (lowercase, `[\s_]+`→`-`, trim edge hyphens, empty/length check) but — unlike `namespace_for_tenant` (lines 88-90) — never applies the `_DNS_1123_LABEL` character-set regex. Metacharacters such as `,` and `=` survive and are interpolated raw into the k8s label selector. Confirmed firsthand: `tenant_label_value('a,b')` → `'a,b'`, `tenant_label_value('a=b')` → `'a=b'`. In the create/get paths this gap is masked because they call `namespace_for_tenant` first (which enforces the regex). `list_instances` calls `tenant_label_value` directly, so the list endpoint is the only path that accepts a character-set-invalid tenant id and pushes it into a selector. `GET /instances?tenant_id=a,b` yields selector `...maestro/tenant=a,b`, which the API server / client parser rejects — surfacing as a 400/502/500 rather than the clean 422 the other endpoints give. Note: both `tenant_label_value` and `_sanitize_tenant` docstrings claim disallowed characters are rejected, so the code contradicts its own documented contract. Bounded impact: NOT a privilege-escalation vector — label selectors are AND-combined, so `managed-by=maestro` can't be escaped and there is no per-tenant authz to bypass. Concrete harm is robustness/correctness and inconsistent 422 behavior across the three endpoints.
- **Fix**: Apply the same `_DNS_1123_LABEL` validation in `tenant_label_value` that `namespace_for_tenant` uses (reject with `_reject_tenant` when the sanitized value fails the regex), so all three endpoints reject an invalid `tenant_id` identically with a 422 before any selector is built. Add a test case with selector metacharacters (e.g. `a,b`) to `test_list_instances_rejects_unsanitizable_tenant_filter`, which today only covers the sanitizes-to-empty case (`___`).
  - Strength: Closes the gap at the shared sanitizer so create/get/list agree on "valid tenant id"; matches the existing `namespace_for_tenant` pattern in the same file; makes the code honor its own docstring.
  - Tradeoff: `tenant_label_value` and `namespace_for_tenant` now duplicate the regex check — minor; could factor into a shared helper if desired.
  - Confidence: HIGH — validation gap reproduced directly; the fix pattern already exists three lines away.
  - Blind spot: None significant; the create/get paths already validate via `namespace_for_tenant`, so no behavior change there.
- **Decision**: FIXED — added `_DNS_1123_LABEL` check to `tenant_label_value`; parametrized the rejection test with `a,b`/`a=b`. Verified: metacharacters raise 422, valid tenants unaffected, ruff clean, 65 tests pass.

### F2 — Unbounded cluster-wide list, no pagination

- **Severity**: 🔵 OBSERVATION
- **Impact**: 🏃 LOW — quick decision; fix is obvious and narrowly scoped
- **Dimension**: Safety & Quality
- **Location**: app/k8s.py:113-133, app/instances.py:236-260
- **Detail**: `list_mariadb` calls `list_cluster_custom_object` and returns all items in one response with no `limit`/`continue`; `list_instances` maps and sorts the whole set in memory. The plan explicitly defers pagination ("What We're NOT Doing") and `InstanceListResponse` is an envelope designed to add a cursor later without breaking the contract. Recorded only as a conscious deferral — at large instance counts this becomes an unbounded read.
- **Fix**: None now — matches plan's stated non-goals. Revisit when instance counts grow.
- **Decision**: SKIPPED — accepted as documented non-goal.

### F3 — Unfiltered list enables bulk cross-tenant enumeration

- **Severity**: 🔵 OBSERVATION
- **Impact**: 🏃 LOW — quick decision; fix is obvious and narrowly scoped
- **Dimension**: Safety & Quality
- **Location**: app/routes/instances.py:66-82
- **Detail**: `GET /instances` with no `tenant_id` returns every maestro-managed instance across all tenant namespaces. Behind the same `require_token` gate as its siblings, so the auth boundary is correct and consistent. With the single shared static token, any authenticated caller can enumerate all tenants in one call — a broader disclosure surface than `GET /{tenant_id}/{name}`. This is the intentional single-token / no-per-tenant-authz MVP model ("What We're NOT Doing": no per-token tenant enforcement, cross-tenant visibility intentional), so it is a design property, not a regression. Recorded as the point where that model's blast radius grows.
- **Fix**: None now — matches plan's stated non-goals. Note for when per-tenant authz is introduced.
- **Decision**: SKIPPED — accepted as intentional MVP design.
