<!-- IMPL-REVIEW-REPORT -->
# Implementation Review: Provision an Instance and Observe Live Ready

- **Plan**: context/changes/provision-and-observe-instance/plan.md
- **Scope**: Phases 1–3 of 3 (full plan)
- **Date**: 2026-07-08
- **Verdict**: NEEDS ATTENTION
- **Findings**: 0 critical, 3 warnings, 4 observations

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

### F1 — `status_from_cr` crashes (500) on an explicit null `status`

- **Severity**: ⚠️ WARNING
- **Impact**: 🏃 LOW — quick decision; fix is obvious and narrowly scoped
- **Dimension**: Safety & Quality
- **Location**: app/instances.py:150
- **Detail**: `conditions = cr.get("status", {}).get("conditions")` returns the `{}` default only when the `status` key is *absent*. If the operator returns `{"status": None}` (key present, value null — a shape Kubernetes does emit), this evaluates to `None.get("conditions")` → `AttributeError`, which the catch-all handler turns into a generic 502/500. The same fragility applies if `conditions` is a non-list or an individual entry is not a dict (`condition.get(...)` on a str raises). The docstring at instances.py:141 claims the mapping "robustly handle[s] malformed/absent status.conditions without throwing," and the plan calls this the NFR-critical guard — but the null case is untested (tests cover `{}` and `{"status": {}}` only). Note: the classification is safe — there is no path to a false `Ready` — the gap is a crash on malformed input, not a misclassification.
- **Fix**: Coerce defensively: `status = cr.get("status") or {}` then `conditions = status.get("conditions") or []`, and guard `isinstance(condition, dict)` inside the loop. Add a regression fixture for `{"status": None}`.
- **Decision**: FIXED — defensive coercion + isinstance guard added; regression test `test_status_from_cr_malformed_shapes_are_unknown` covers null status, non-list conditions, and non-dict entries.

### F2 — Instance `name` not validated as a Kubernetes object name (asymmetric with `tenant_id`)

- **Severity**: ⚠️ WARNING
- **Impact**: 🔎 MEDIUM — real tradeoff; pause to reason through it
- **Dimension**: Safety & Quality
- **Location**: app/schemas.py:64, app/instances.py:120
- **Detail**: `tenant_id` is carefully sanitized and validated against DNS-1123 (`namespace_for_tenant` / `tenant_label_value`, rejecting with a clean 422), but `name` carries only `min_length=1` and is placed directly into `metadata.name`. An odd name (uppercase, spaces, punctuation, over-length) reaches `create_namespaced_custom_object` unvalidated. There is no injection risk — the body is a dict the client JSON-encodes and the namespace is validated/passed separately, so the blast radius is one `metadata.name` field — but a bad name relies on the API server to reject it, surfacing as a less-clean 422/502 instead of a local 422 with a helpful message. It's an inconsistency with the deliberate care taken for `tenant_id`.
- **Fix**: Validate `name` against the DNS-1123 label pattern (reuse `_DNS_1123_LABEL` and the length cap) in the service layer, rejecting with the same 422 style as `namespace_for_tenant`, so both identity components are validated symmetrically.
- **Decision**: FIXED — added `validate_instance_name` (DNS-1123, 422) called in `create_instance`; route test `test_create_invalid_name_is_422_and_never_calls_client` added.

### F3 — No request timeout on Kubernetes API calls

- **Severity**: ⚠️ WARNING
- **Impact**: 🔎 MEDIUM — real tradeoff; pause to reason through it
- **Dimension**: Safety & Quality
- **Location**: app/k8s.py:89
- **Detail**: None of the `CoreV1Api` / `CustomObjectsApi` calls (`ensure_namespace`, `create_mariadb`, `get_mariadb`, `delete_mariadb`) pass `_request_timeout`. If the API server hangs, the call blocks indefinitely. The instance routes are sync `def`, so each request holds a threadpool worker; a hung API server can exhaust the pool and wedge the whole service. This is a boundary-reliability gap the plan's "reliability at external boundaries" spirit would want covered, though it wasn't called out explicitly.
- **Fix**: Pass a bounded `_request_timeout=(connect, read)` on the outbound k8s calls, or set it once via a shared client `Configuration`.
- **Decision**: FIXED — added `kube_request_timeout_seconds` setting (default 10s) and passed `_request_timeout` to all four k8s calls.

### F4 — Planning jargon ("slice") in shipped test comments

- **Severity**: 🔵 OBSERVATION
- **Impact**: 🏃 LOW — quick decision; fix is obvious and narrowly scoped
- **Dimension**: Pattern Consistency
- **Location**: tests/test_instances_live.py:85
- **Detail**: Violates an accepted lesson (`context/foundation/lessons.md`: "No planning/context references in code comments" + "Write comments for a newcomer"). Line 85 reads "namespace teardown is out of scope for this slice." and line 94 "this slice ships no delete route yet." "slice" is planning-decomposition jargon (mirrored in the `p1/p2/p3` commit tags); a developer new to the repo can't resolve what "this slice" means, and the planning context is gitignored. No hard planning IDs (S-xx/FR-xxx) leaked — this is the softer "jargon" half of the rule.
- **Fix**: Reword to plain language — e.g. "namespace teardown is out of scope for this change" and "this version ships no delete route yet."
- **Decision**: FIXED — reworded both comments to plain language (no 'slice' jargon).

### F5 — `_condition_signals_failure` matches "error"/"failed" as substrings

- **Severity**: 🔵 OBSERVATION
- **Impact**: 🏃 LOW — quick decision; fix is obvious and narrowly scoped
- **Dimension**: Safety & Quality
- **Location**: app/instances.py:174
- **Detail**: `text = f"{type} {reason}".lower(); return "failed" in text or "error" in text`. A benign condition whose type/reason merely *contains* those substrings (e.g. reason `"NoErrorsDetected"`, type `"ErrorLogRotated"`) would be misclassified as `Error`. Risk is low — this is the opposite of the dangerous direction (never a false `Ready`), and Phase 3 verified the mapping against the real operator — but the match is broader than necessary. The plan itself flagged Error-vs-Pending as "the one non-obvious bit."
- **Fix**: Match against a known set of operator failure reasons/types, or require the token as a whole word rather than any substring.
- **Decision**: SKIPPED — low risk (opposite of a false Ready) and verified against the real operator in Phase 3.

### F6 — `InstanceSpec.replicas` has no upper bound

- **Severity**: 🔵 OBSERVATION
- **Impact**: 🏃 LOW — quick decision; fix is obvious and narrowly scoped
- **Dimension**: Plan Adherence
- **Location**: app/schemas.py:51
- **Detail**: `replicas: int = Field(default=1, ge=1)` enforces only a lower bound; the plan said "reasonable validation bounds," implying an upper cap too. A caller could request an arbitrarily large replica count that the operator then attempts to schedule. Minor under-implementation, arguably within "reasonable."
- **Fix**: Add a sane upper bound (e.g. `le=5` or a documented cap) to `replicas`.
- **Decision**: FIXED — added `le=5` upper bound to `InstanceSpec.replicas`.

### F7 — New `MariaDBClient()` constructed per request

- **Severity**: 🔵 OBSERVATION
- **Impact**: 🏃 LOW — quick decision; fix is obvious and narrowly scoped
- **Dimension**: Architecture
- **Location**: app/routes/instances.py:25
- **Detail**: `get_client()` builds a fresh `MariaDBClient()` per request, which reloads cluster config and instantiates two API client objects each time. Functionally fine and it keeps a clean seam for `dependency_overrides` in tests, but it forgoes connection reuse. At MVP provisioning scale this is not latency-sensitive (consistent with the plan's Performance section).
- **Fix**: Optional — construct once at startup and inject, keeping the dependency seam for test overrides.
- **Decision**: SKIPPED — consistent with the plan's Performance note; not latency-sensitive at MVP scale, and the per-request construction preserves the test-override seam.
