# Update Instance Spec Implementation Plan

## Overview

Add `PATCH /instances/{tenant_id}/{name}` so an authenticated caller can change a running instance's spec, applied as a change to the underlying MariaDB Operator Custom Resource. This is slice **S-04** (roadmap), the final nice-to-have of the MariaDB Provisioning API, and it closes the last gap in the PRD's primary flow (`PUT/PATCH /instances/{id}` — update spec).

The slice is deliberately narrow: the only mutable field is `replicas` (1–5). A caller who tries to change `storage_size` is rejected with a structured 422, because resizing a running database's persistent volume is not safely reconcilable in the general case (it depends on the StorageClass supporting volume expansion, and shrinking is never allowed). Keeping the update surface to a single provably-safe field lets the nice-to-have ship without introducing a half-applied-state hazard.

## Current State Analysis

The instance API is a clean three-layer stack, and the three prior CRUD slices (create/list/delete) give an exact template to mirror:

- **Routes** — `app/routes/instances.py` holds four routes (POST, GET list, GET one, DELETE), all under `prefix="/instances"`, gated by a router-level `dependencies=[Depends(require_token)]`, sharing `responses=ERROR_RESPONSES`, and injecting the client via a `get_client()` dependency so tests can override it. Each route delegates to the service layer in one line.
- **Service** — `app/instances.py` owns all domain logic. It receives the client as a parameter, validates the tenant id and instance name *before* any cluster call (raising `HTTPException(422)`), and lets Kubernetes `ApiException`s propagate. `get_instance` (`app/instances.py:223`) and `_to_response` (`:296`) are the closest existing shapes to what an update needs.
- **K8s client** — `app/k8s.py` wraps `CustomObjectsApi`. It exposes `create_mariadb`, `list_mariadb`, `get_mariadb`, `delete_mariadb` — **but no patch/replace/update primitive exists** (methods stop at `delete_mariadb`, `app/k8s.py:146`). This mirrors the list-instances slice, which had to add `list_mariadb` as its first phase.
- **Schemas** — `app/schemas.py` has `InstanceSpec` (`storage_size: str`, `replicas: int` with `ge=1, le=5`), `CreateInstanceRequest`, and `InstanceResponse` (`id`, `tenant_id`, `name`, `namespace`, `status` — it does **not** echo the spec). There is no update-request model.
- **Errors** — `app/errors.py` central handlers already map 404 (missing instance), 409, 422, validation, and operator rejection from a propagating `ApiException`. **No changes to `app/errors.py` are needed** — the update path gets 404/operator-rejection handling for free as long as it lets `ApiException` propagate and only raises `HTTPException(422)` for tenant/name/spec validation.
- **Tests** — three layers: `tests/test_instances.py` (cluster-free unit, uses a `_FakeClient` recorder), `tests/test_instances_api.py` (cluster-free route, `TestClient` + `dependency_overrides[get_client]`), `tests/test_instances_live.py` (single live round-trip, module-level skip via `operator_available()` when no cluster). No custom pytest markers.

## Desired End State

An authenticated caller can `PATCH /instances/{tenant_id}/{name}` with a body carrying a partial spec `{"spec": {"replicas": 3}}`, and:

- The API applies a JSON merge-patch to the MariaDB CR (only the provided field changes), returns 200 with the existing `InstanceResponse` shape (status read live from the patched CR), and the operator reconciles to the new replica count.
- A body that includes `storage_size`, or that carries no updatable field at all, is rejected with a structured 422 *before* any cluster call.
- A PATCH against a non-existent instance surfaces as a structured 404.
- A PATCH without a valid token is rejected 401, touching no cluster operation.

**Verify** via: cluster-free unit + route tests (`uv run pytest`), and a live round-trip (`uv run pytest tests/test_instances_live.py` against a running `make cluster-up` cluster) that patches replicas on a provisioned instance and observes the change reconcile.

### Key Discoveries:

- No update primitive exists on `MariaDBClient` — `app/k8s.py:146` is the last method (`delete_mariadb`). A new `patch_mariadb` is the net-new building block, paralleling how list-instances added `list_mariadb` (`app/k8s.py:113`).
- The Kubernetes Python client's `patch_namespaced_custom_object` treats a plain `dict` body as a JSON merge-patch (`application/merge-patch+json`), which merges `spec.replicas` into the existing CR without needing a prior GET or a `resourceVersion` — confirmed against the current client docs.
- `get_instance` (`app/instances.py:223`) and `_to_response` (`:296`) are the exact patterns to reuse: derive namespace → single cluster call → map CR to `InstanceResponse`.
- `README.md:15-22` already reserves a row for the update endpoint (`PATCH` / `PUT` | `/instances/{id}` | Update an instance's spec), and the route-module docstring (`app/routes/instances.py:1-18`) says "Four endpoints" — both need updating to reflect the fifth route.
- Validation-before-cluster is a locked-in convention: `namespace_for_tenant` (`:74`) and `validate_instance_name` (`:107`) both raise `HTTPException(422)` before touching the client.

## What We're NOT Doing

- **Not** allowing `storage_size` updates (rejected 422) — PVC resize/shrink is not safely reconcilable in the general case; documented as an explicit MVP limit.
- **Not** adding a `PUT` (full-replace) verb — PATCH partial-update matches the declarative operator model; a second verb doubles the surface for a nice-to-have.
- **Not** adding `spec` to `InstanceResponse` — the shared response contract stays unchanged across all five routes; caller sees the applied value via a follow-up GET.
- **Not** doing optimistic concurrency (`resourceVersion` / 409-on-stale) — merge-patch of a single field from the single trusted caller does not need it.
- **Not** changing `app/errors.py` — existing central handlers already cover every error the update path produces.
- **Not** touching auth — the router-level `require_token` gate already covers the new route.

## Implementation Approach

Follow the list-instances 3-phase template exactly (it, too, added a client primitive first), one independently-testable commit per phase using the repo's `feat(update-instance-spec): … (pN)` cadence:

1. **Phase 1** — add the `patch_mariadb` client primitive and the `UpdateInstanceRequest` schema, with the cluster-free unit tests that pin their contracts.
2. **Phase 2** — add the `update_instance` service function (validation, empty/storage-only rejection, minimal patch body, live-status response), with cluster-free unit tests.
3. **Phase 3** — wire the `PATCH` route, add mocked route tests for every contract path, extend the live round-trip to patch replicas, and update the README + route docstring.

## Critical Implementation Details

**Merge-patch content type.** `patch_namespaced_custom_object` sends a `dict` body as `application/merge-patch+json` by default in the current client, which is what merges a single `spec` field into an existing CR without a prior read. This is the one operator-integration assumption in the slice; it is proven end-to-end only in Phase 3's live round-trip. If the operator rejects the merge-patch content type (surfacing as a 415/422 `ApiException`), the fallback is to pass an explicit content type — resolve at that point, not preemptively.

## Phase 1: Client patch primitive & update-request schema

### Overview

Add the two net-new building blocks that carry no domain logic: a `patch_mariadb` method on `MariaDBClient`, and an `UpdateInstanceRequest` Pydantic model. Both are exercised by cluster-free unit tests before any service or route wiring depends on them.

### Changes Required:

#### 1. K8s client patch primitive

**File**: `app/k8s.py`

**Intent**: Add a `patch_mariadb` method so the rest of the app can apply a partial change to an existing MariaDB CR, mirroring the existing single-purpose primitives. Like its siblings, it lets `ApiException` propagate unchanged (a missing instance becomes a downstream 404).

**Contract**: `def patch_mariadb(self, namespace: str, name: str, body: dict) -> dict` — calls `self._api.patch_namespaced_custom_object(group=GROUP, version=VERSION, namespace=namespace, plural=PLURAL, name=name, body=body, _request_timeout=self._request_timeout)` and returns the patched resource dict. Placed after `delete_mariadb` (`app/k8s.py:146`), following the exact keyword-argument style of `get_mariadb`/`create_mariadb`.

#### 2. Update-request schema

**File**: `app/schemas.py`

**Intent**: Add a request model for the PATCH body that carries a partial spec — the caller supplies only the fields they want changed, and identity (`tenant_id`, `name`) stays in the URL path, not the body. The model must let the service distinguish "field omitted" from "field set", so a partial patch touches only what was sent.

**Contract**: A new `UpdateInstanceSpec` (optional fields: `replicas: int | None` with the same `ge=1, le=5` bound; `storage_size: str | None`) plus `UpdateInstanceRequest` wrapping `spec: UpdateInstanceSpec`. `storage_size` is accepted by the schema (so the caller gets a clear service-layer 422 rather than a silent drop) but rejected in Phase 2. The service reads set-vs-unset via Pydantic's `model_fields_set` / `exclude_unset`. Docstrings must explain, for a newcomer, why the update spec has optional fields where the create spec has defaults.

### Success Criteria:

#### Automated Verification:

- Cluster-free unit tests pass: `uv run pytest tests/test_instances.py`
- Full suite passes: `uv run pytest`
- Lint passes: `uv run ruff check .`
- Format check passes: `uv run ruff format --check`

#### Manual Verification:

- `patch_mariadb` reads clearly as a sibling of the other `MariaDBClient` primitives (same argument style, same "let `ApiException` propagate" comment intent).
- `UpdateInstanceRequest`/`UpdateInstanceSpec` render correctly in `/docs` (fields shown as optional).

**Implementation Note**: After completing this phase and all automated verification passes, pause for manual confirmation before proceeding to Phase 2.

---

## Phase 2: Service-layer `update_instance`

### Overview

Add the domain function that validates the request, enforces the replicas-only policy, builds the minimal merge-patch body, applies it, and returns the live-status response — mirroring `get_instance`/`delete_instance`.

### Changes Required:

#### 1. `update_instance` service function

**File**: `app/instances.py`

**Intent**: Add `update_instance` that (a) derives the namespace and validates the instance name using the existing helpers (rejecting an unsanitizable tenant / invalid name with 422 before any cluster call); (b) rejects a request with no updatable field — an empty spec, or one that sets only `storage_size` — with a clear structured 422, so a no-op or unsupported patch never reaches the operator; (c) builds a minimal patch body containing only the set, allowed fields; (d) applies it via `client.patch_mariadb` and returns `_to_response(...)` with status read live from the patched CR.

**Contract**: `def update_instance(client: object, tenant_id: str, name: str, req: UpdateInstanceRequest) -> InstanceResponse`. Rejection rule: if the effective set of allowed, provided fields is empty (either nothing set, or only `storage_size` set), raise `HTTPException(422, ...)` with a message naming that `replicas` is the only updatable field. Patch body shape: `{"spec": {"replicas": <value>}}` (only keys the caller actually set). Reuses `namespace_for_tenant` (`app/instances.py:74`), `validate_instance_name` (`:107`), and `_to_response` (`:296`). A docstring must explain, in plain language, why storage changes are refused (PVC resize is not safely reconcilable) and that the client's not-found error becomes a structured 404.

### Success Criteria:

#### Automated Verification:

- Cluster-free unit tests pass, including new `update_instance` cases: `uv run pytest tests/test_instances.py`
- Full suite passes: `uv run pytest`
- Lint passes: `uv run ruff check .`
- Format check passes: `uv run ruff format --check`

#### Manual Verification:

- The rejection message for a storage-only / empty patch is clear and does not leak internal detail.
- The function reads as a sibling of `get_instance`/`delete_instance` (same validation-before-cluster ordering, same client-as-parameter style).

**Implementation Note**: After completing this phase and all automated verification passes, pause for manual confirmation before proceeding to Phase 3.

---

## Phase 3: PATCH route, live round-trip & docs

### Overview

Expose the service function over HTTP, cover every contract path with cluster-free route tests, prove it end-to-end against a real cluster, and update the caller-facing docs.

### Changes Required:

#### 1. PATCH route

**File**: `app/routes/instances.py`

**Intent**: Add the `PATCH /instances/{tenant_id}/{name}` handler, delegating in one line to `update_instance`, returning the updated instance. It inherits the router-level auth gate and shared error responses, so it needs no per-route auth or error wiring.

**Contract**: `@router.patch("/{tenant_id}/{name}")`, signature `def update(tenant_id: str, name: str, request: UpdateInstanceRequest, client: MariaDBClient = Depends(get_client)) -> InstanceResponse`, default 200 status, body `return update_instance(client, tenant_id, name, request)`. Update the module docstring (`app/routes/instances.py:1-18`) from "Four endpoints" to five, adding a line describing the update route.

#### 2. Cluster-free route tests

**File**: `tests/test_instances_api.py`

**Intent**: Add a `# --- PATCH /instances/{tenant_id}/{name} ---` section mirroring the DELETE section's structure, extending the module's `_FakeClient` with a `patch_mariadb` recorder that returns a configurable CR and can raise a configurable `ApiException`.

**Contract**: Tests covering — (a) 200 with the updated `InstanceResponse` and the recorded patch call carrying `{"spec": {"replicas": N}}`; (b) missing instance → mock raises `ApiException(status=404)` → `code == "not_found"`; (c) storage-only body → 422, client never called; (d) empty spec body → 422, client never called; (e) no token → 401 with `WWW-Authenticate: Bearer`, client untouched. Test naming `test_update_<behavior>`, using the existing `dependency_overrides[get_client]` idiom.

#### 3. Service-layer unit tests

**File**: `tests/test_instances.py`

**Intent**: Add a `# --- update_instance ---` section extending `_FakeClient` with a `patch_mariadb` recorder, asserting the pure logic without a cluster.

**Contract**: Tests covering — patch body contains only the set allowed field; storage-only and empty-spec requests raise `HTTPException(422)` and never call the client; unsanitizable tenant rejected 422 before any cluster call; returned `InstanceResponse` reflects the patched CR's status.

#### 4. Live round-trip

**File**: `tests/test_instances_live.py`

**Intent**: Extend the existing end-to-end test so that, after the instance reaches Ready, it PATCHes replicas through the API and observes the change take effect, proving the merge-patch content-type assumption against the real operator. Keep the existing orphan-safety `finally` cleanup.

**Contract**: Within the live flow, `client.patch(f"/instances/{_TENANT_ID}/{_INSTANCE_NAME}", json={"spec": {"replicas": 2}}, headers=_AUTH_HEADER)` → assert 200, then a bounded poll (reusing `_READY_TIMEOUT_SECONDS` / `_POLL_INTERVAL_SECONDS`) confirming the operator reconciles the new replica count. Guarded by the module-level `operator_available()` skip, so it auto-skips in CI.

#### 5. README endpoint row

**File**: `README.md`

**Intent**: Update the endpoints table (`README.md:15-22`) so the update row reflects the shipped `PATCH` route (path `/instances/{tenant_id}/{name}`, replicas-only), and drop any `_(planned)_`/nice-to-have qualifier now that it exists.

**Contract**: The table row and any surrounding "Design guarantees" note read as implemented, matching the actual `/{tenant_id}/{name}` path shape (not the `/{id}` shorthand).

### Success Criteria:

#### Automated Verification:

- Cluster-free route tests pass: `uv run pytest tests/test_instances_api.py`
- Cluster-free unit tests pass: `uv run pytest tests/test_instances.py`
- Full suite passes (live test skips without a cluster): `uv run pytest`
- Lint passes: `uv run ruff check .`
- Format check passes: `uv run ruff format --check`

#### Manual Verification:

- Live round-trip passes against a real cluster: `make cluster-up` then `uv run pytest tests/test_instances_live.py` — PATCH returns 200 and the operator reconciles the new replica count.
- `/docs` shows the fifth PATCH route with the `UpdateInstanceRequest` body.
- README endpoints table and route-module docstring both reflect five endpoints, path shape correct.

**Implementation Note**: After completing this phase and all automated verification passes, pause for manual confirmation that the live round-trip succeeded.

---

## Testing Strategy

### Unit Tests:

- `update_instance` builds a patch body with only the set, allowed fields.
- Storage-only and empty-spec requests raise `HTTPException(422)` and never call the client.
- Unsanitizable tenant / invalid name rejected 422 before any cluster call.
- Returned `InstanceResponse` reflects the patched CR's live status.

### Integration Tests:

- PATCH route: 200 (with recorded patch call), 404 (missing), 422 (storage-only), 422 (empty spec), 401 (no token) — all cluster-free via mocked client.

### Manual Testing Steps:

1. `make cluster-up`, provision an instance, wait for Ready.
2. `PATCH /instances/{tenant_id}/{name}` with `{"spec": {"replicas": 2}}` → 200; confirm `kubectl get mariadb -A` shows the reconciled replica count.
3. PATCH with `{"spec": {"storage_size": "2Gi"}}` → structured 422, instance unchanged.
4. PATCH a non-existent instance → structured 404.
5. PATCH without a token → 401.

## Performance Considerations

None specific. A merge-patch is a single API-server call with the same per-call timeout (`_request_timeout`) as the other primitives; no extra GET is issued.

## Migration Notes

None — no persisted data, no schema migrations. Kubernetes Custom Resources are the source of truth; the change is additive (a new route + primitive + schema).

## References

- Roadmap slice S-04: `context/foundation/roadmap.md:144-155`
- PRD FR-006 (update spec, nice-to-have): `context/foundation/prd.md:85`
- Closest prior template (added a client primitive first): `context/archive/2026-07-08-list-instances/plan.md`
- Delete slice (phase cadence + test layering): `context/archive/2026-07-08-delete-instance/plan.md`
- Service patterns to mirror: `app/instances.py:223` (`get_instance`), `app/instances.py:296` (`_to_response`)
- Client primitives to mirror: `app/k8s.py:135` (`get_mariadb`), `app/k8s.py:146` (`delete_mariadb`)

## Progress

> Convention: `- [ ]` pending, `- [x]` done. Append ` — <commit sha>` when a step lands. Do not rename step titles. See `references/progress-format.md`.

### Phase 1: Client patch primitive & update-request schema

#### Automated

- [x] 1.1 Cluster-free unit tests pass: `uv run pytest tests/test_instances.py` — 4ded0a5
- [x] 1.2 Full suite passes: `uv run pytest` — 4ded0a5
- [x] 1.3 Lint passes: `uv run ruff check .` — 4ded0a5
- [x] 1.4 Format check passes: `uv run ruff format --check` — 4ded0a5

#### Manual

- [x] 1.5 `patch_mariadb` reads as a sibling of the other `MariaDBClient` primitives — 4ded0a5
- [x] 1.6 `UpdateInstanceRequest`/`UpdateInstanceSpec` render correctly in `/docs` (fields optional) — 4ded0a5

### Phase 2: Service-layer `update_instance`

#### Automated

- [x] 2.1 Cluster-free unit tests pass, including new `update_instance` cases: `uv run pytest tests/test_instances.py` — fcd8187
- [x] 2.2 Full suite passes: `uv run pytest` — fcd8187
- [x] 2.3 Lint passes: `uv run ruff check .` — fcd8187
- [x] 2.4 Format check passes: `uv run ruff format --check` — fcd8187

#### Manual

- [x] 2.5 Rejection message for storage-only / empty patch is clear and leaks no internal detail — fcd8187
- [x] 2.6 Function reads as a sibling of `get_instance`/`delete_instance` — fcd8187

### Phase 3: PATCH route, live round-trip & docs

#### Automated

- [x] 3.1 Cluster-free route tests pass: `uv run pytest tests/test_instances_api.py` — a357ee1
- [x] 3.2 Cluster-free unit tests pass: `uv run pytest tests/test_instances.py` — a357ee1
- [x] 3.3 Full suite passes (live test skips without a cluster): `uv run pytest` — a357ee1
- [x] 3.4 Lint passes: `uv run ruff check .` — a357ee1
- [x] 3.5 Format check passes: `uv run ruff format --check` — a357ee1

#### Manual

- [x] 3.6 Live round-trip passes against a real cluster: `make cluster-up` then `uv run pytest tests/test_instances_live.py` — a357ee1
- [x] 3.7 `/docs` shows the fifth PATCH route with the `UpdateInstanceRequest` body — a357ee1
- [x] 3.8 README endpoints table and route-module docstring both reflect five endpoints, path shape correct — a357ee1
