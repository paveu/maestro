# Delete Instance (`DELETE /instances/{tenant_id}/{name}`) Implementation Plan

## Overview

Add the instance-lifecycle delete endpoint: **`DELETE /instances/{tenant_id}/{name}`** (FR-005).
An authenticated caller deletes an instance; the API removes its `MariaDB` Custom Resource, and
the operator plus Kubernetes garbage collection reclaim the underlying cluster resources (pods,
PVCs, secrets). Success returns **204 No Content**. A missing instance surfaces as a structured
404 (mirroring GET), an unsanitizable `tenant_id` as a structured 422, and a request without a
valid token as a structured 401 — all via the shared error contract, with the cluster never
touched on the auth failure.

This slice completes the core lifecycle loop from the PRD Success Criteria ("create … observe it
reach Ready … and delete it — with the Kubernetes resources appearing and disappearing to
match"). The delete client primitive already exists and is exercised as test cleanup today; this
slice promotes it into a first-class, authorized API route.

## Current State Analysis

The instance API today exposes three routes on a single Bearer-gated router
(`app/routes/instances.py`): `POST /instances`, `GET /instances`, and
`GET /instances/{tenant_id}/{name}`. Almost everything a delete endpoint needs already exists:

- **The delete client primitive is already built.** `MariaDBClient.delete_mariadb(namespace, name)`
  (`app/k8s.py:146-155`) calls `delete_namespaced_custom_object` with the operator's
  group/version/plural and the shared request timeout. It is already used as cleanup in the live
  test (`tests/test_instances_live.py:165-171`, `_delete_ignoring_missing`).
- **Namespace derivation is reusable.** `namespace_for_tenant` (`app/instances.py:74-91`) turns a
  raw tenant id into the tenant namespace, raising a 422 (`_reject_tenant`) when it can't — the
  same rule create/get/list already enforce.
- **The auth gate and error contract are declared on the router**
  (`app/routes/instances.py:42-47`) and the app (`app/errors.py`), so a new route inherits both
  the Bearer gate and the structured `{"code","message"}` error mapping automatically — including
  operator `ApiException` → mapped status (404 passthrough, unrecognized → 502).

What is missing:

- **No service-layer delete function.** `app/instances.py` has `create_instance`,
  `get_instance`, and `list_instances`, but no `delete_instance` — the route layer needs one to
  stay as thin as the others (each route delegates a single call to the service layer).
- **No DELETE route.** The router mounts POST, two GETs, but no DELETE handler.

Key constraint: unlike GET, a successful DELETE has nothing meaningful to return — the resource is
gone — so the route returns 204 with no body rather than an `InstanceResponse`.

## Desired End State

An authenticated caller can `DELETE /instances/{tenant_id}/{name}` and receive **204 No Content**
when the instance existed and its `MariaDB` CR was accepted for deletion. Deleting a
non-existent instance returns a structured **404**; a `tenant_id` that cannot form a valid
namespace returns a structured **422**; a request with no valid token returns a structured
**401** carrying `WWW-Authenticate: Bearer`, and the Kubernetes client is never touched. The
tenant namespace is left in place. Against a real cluster, deleting through the API and then
polling GET confirms the CR is genuinely reclaimed (GET → 404), proving the operator accepted and
completed the delete rather than leaving an orphaned CR behind a stuck finalizer.

### Key Discoveries:

- Delete primitive already exists and is proven against a real operator:
  `app/k8s.py:146-155`, used at `tests/test_instances_live.py:165-171`.
- The GET route (`app/routes/instances.py:85-96`) and `get_instance`
  (`app/instances.py:223-233`) are the exact template for the delete route and service function —
  same `(tenant_id, name)` path params, same `namespace_for_tenant` derivation.
- Operator error mapping is automatic: a 404 `ApiException` becomes a structured 404 (see
  `_OPERATOR_PASSTHROUGH_STATUSES` at `app/errors.py:70` and the missing-get test at
  `tests/test_instances_api.py:274-284`), so surfacing "not found" needs no new code.
- 204 with FastAPI: declare `status_code=status.HTTP_204_NO_CONTENT` on the route and return
  `None`. The handler's return annotation is `None`.

## What We're NOT Doing

- **No namespace teardown.** When a tenant's last instance is deleted, its namespace is left in
  place (roadmap Open Question #5, Parked).
- **No soft-delete / confirmation / undo.** Hard delete only, per FR-005 and roadmap Open
  Question #4.
- **No explicit PVC/secret cleanup.** We rely on the operator's owner-references + Kubernetes GC
  to reclaim dependents (roadmap Open Question #4 MVP decision); we do not enumerate or delete
  them ourselves.
- **No bulk or tenant-wide delete.** Only a single instance identified by `(tenant_id, name)`.
- **No new client primitive or propagation-policy parameter.** `delete_mariadb` is used exactly as
  it stands today (default propagation).

## Implementation Approach

Follow the established slice cadence (mirroring the list-instances slice): a service-layer
function with cluster-free unit coverage, then the route with cluster-free route coverage, then
the live round-trip proof. Each phase is an independently testable commit. The route stays thin —
it derives nothing and maps nothing itself; it delegates to `delete_instance` and lets every error
flow to the shared contract, exactly as the GET route does.

## Phase 1: Service-layer `delete_instance` + cluster-free unit test

### Overview

Add `delete_instance(client, tenant_id, name)` to `app/instances.py`, mirroring `get_instance`.
It derives the namespace from the tenant id (raising 422 on an unsanitizable id, before any
cluster call) and calls `client.delete_mariadb(namespace, name)`. It returns `None` — there is no
resource to represent after deletion.

### Changes Required:

#### 1. Service function

**File**: `app/instances.py`

**Intent**: Provide the single delete operation the route delegates to, keeping namespace
derivation and the cluster call out of the HTTP layer and unit-testable without a cluster. Mirrors
`get_instance` in shape and docstring style.

**Contract**: `def delete_instance(client: object, tenant_id: str, name: str) -> None`. Derives
`namespace = namespace_for_tenant(tenant_id)` (this raises `HTTPException` 422 for an
unsanitizable id, before the cluster is touched), then calls `client.delete_mariadb(namespace,
name)`. A missing instance is not caught — the client's `ApiException` propagates to the error
contract to become a 404. No return value.

#### 2. Unit test

**File**: `tests/test_instances.py`

**Intent**: Prove `delete_instance` derives the right namespace and calls the client with the
right arguments, and that an unsanitizable tenant id is rejected with 422 before any cluster call
— matching the coverage `get_instance` and `list_instances` have.

**Contract**: Extend the module's `_FakeClient` (`tests/test_instances.py:29-59`) with a
`delete_mariadb(self, namespace, name)` that records `(namespace, name)` in a `delete_calls` list
and optionally raises a configured `delete_exception`. Add tests: (a) `delete_instance` records
the derived `("tenant-acme", "db1")` call and returns `None`; (b) an unsanitizable `tenant_id`
raises `HTTPException` with `status_code == 422` and records no delete call.

### Success Criteria:

#### Automated Verification:

- Unit tests pass: `uv run pytest tests/test_instances.py`
- Full suite passes: `uv run pytest`
- Linting passes: `uv run ruff check`
- Formatting is clean: `uv run ruff format --check`

#### Manual Verification:

- `delete_instance`'s docstring reads clearly for a newcomer (plain-language intent, no planning
  identifiers), consistent with the surrounding service functions.

**Implementation Note**: After completing this phase and all automated verification passes, pause
here for manual confirmation before proceeding to the next phase. Phase blocks use plain bullets —
the corresponding `- [ ]` checkboxes live in the `## Progress` section at the bottom of the plan.

---

## Phase 2: `DELETE` route + cluster-free route tests

### Overview

Add the `DELETE /instances/{tenant_id}/{name}` handler to the router in
`app/routes/instances.py`, returning 204 No Content on success. Add route tests covering the four
contract paths: 204 success, 404 missing, 422 unsanitizable tenant, 401 no-token.

### Changes Required:

#### 1. DELETE route handler

**File**: `app/routes/instances.py`

**Intent**: Expose delete over HTTP as a thin delegation to `delete_instance`, inheriting the
router's Bearer gate and error responses. Mirrors the `read` GET handler's path params and client
dependency.

**Contract**: `@router.delete("/{tenant_id}/{name}", status_code=status.HTTP_204_NO_CONTENT)` on a
handler `def delete(tenant_id: str, name: str, client: MariaDBClient = Depends(get_client)) ->
None` that calls `delete_instance(client, tenant_id, name)` and returns `None`. Import
`delete_instance` alongside the existing service-function imports at
`app/routes/instances.py:22`.

#### 2. Route tests

**File**: `tests/test_instances_api.py`

**Intent**: Exercise the full DELETE HTTP surface cluster-free, matching the coverage bar the GET
route set (`tests/test_instances_api.py:241-293`).

**Contract**: Extend the module's `_FakeClient` (`tests/test_instances_api.py:40-82`) with a
`delete_mariadb(self, namespace, name)` recording into a `delete_calls` list and honoring a
configurable `delete_exception`. Add a `DELETE /instances/{tenant_id}/{name}` test section with:
(a) success returns 204, empty body, and the client recorded the `("tenant-acme","db1")` delete;
(b) a 404 `ApiException` from the client surfaces as a structured 404 (`code == "not_found"`);
(c) an unsanitizable `tenant_id` (e.g. `___`) yields a structured 422 with no delete call;
(d) no token yields a structured 401 with `WWW-Authenticate: Bearer` and the client is never
touched.

### Success Criteria:

#### Automated Verification:

- Route tests pass: `uv run pytest tests/test_instances_api.py`
- Full suite passes: `uv run pytest`
- Linting passes: `uv run ruff check`
- Formatting is clean: `uv run ruff format --check`

#### Manual Verification:

- `DELETE /instances/{tenant_id}/{name}` appears in the OpenAPI docs (`/docs`) with the shared
  error response shape and a 204 success response.
- The module docstring at the top of `app/routes/instances.py` is updated to mention the new
  DELETE endpoint alongside the existing three.

**Implementation Note**: After completing this phase and all automated verification passes, pause
here for manual confirmation before proceeding to the next phase.

---

## Phase 3: Live round-trip proof — delete through the API, confirm reclamation

### Overview

Extend the live-cluster test (`tests/test_instances_live.py`) so the delete path is exercised
**through the API** (`DELETE /instances/{tenant_id}/{name}`) rather than only via the low-level
client cleanup, and assert the CR is genuinely reclaimed by polling GET until it 404s. This is the
one place the "no orphaned CR / no stuck finalizer" guarantee is proven against a real operator.

### Changes Required:

#### 1. Drive delete via the API and assert reclamation

**File**: `tests/test_instances_live.py`

**Intent**: Prove the real delete path end-to-end: after the instance reaches Ready, call the
DELETE endpoint through the `TestClient`, assert 204, then poll `GET /instances/{tenant}/{name}`
until it returns 404 — confirming the operator accepted the delete and the CR was reclaimed, not
left behind. Keep the existing `finally`-block low-level cleanup as a safety net so a mid-test
failure still leaves nothing orphaned.

**Contract**: In `test_provision_and_observe_ready_through_the_api`
(`tests/test_instances_live.py:73`), after the Ready assertions, add: a `client.delete(...)` call
to `/instances/{_TENANT_ID}/{_INSTANCE_NAME}` with the auth header asserting `status_code == 204`;
then a bounded poll of `GET /instances/{_TENANT_ID}/{_INSTANCE_NAME}` (reusing the existing
`_POLL_INTERVAL_SECONDS` cadence and a bounded deadline) asserting it eventually returns 404. The
`finally` block's `_delete_ignoring_missing` (`tests/test_instances_live.py:165-171`) stays as the
orphan-safety net. Update the module and function docstrings, which currently say "the API exposes
no delete route yet" (`tests/test_instances_live.py:93-94`), to reflect that delete now goes
through the API.

### Success Criteria:

#### Automated Verification:

- Full suite passes with no reachable cluster (live module skips cleanly):
  `uv run pytest` — `tests/test_instances_live.py` is skipped via the `operator_available()` guard.
- Linting passes: `uv run ruff check`
- Formatting is clean: `uv run ruff format --check`

#### Manual Verification:

- Against a local cluster with the MariaDB Operator installed, `uv run pytest
  tests/test_instances_live.py` passes: the instance reaches Ready, the API DELETE returns 204,
  and GET subsequently returns 404 within the poll window.
- After the test, `kubectl get mariadb -n tenant-roundtrip` shows the instance gone; the
  `tenant-roundtrip` namespace remains (teardown is out of scope).

**Implementation Note**: This phase's automated verification only proves the module skips cleanly
where there is no cluster (as in CI). The real proof is the manual run against a live cluster —
pause for that confirmation before considering the slice complete.

---

## Testing Strategy

### Unit Tests:

- `delete_instance` derives the correct namespace and calls `delete_mariadb(namespace, name)`.
- An unsanitizable `tenant_id` raises 422 before any cluster call (no delete recorded).

### Integration Tests (cluster-free, route level):

- 204 on successful delete with an empty body and the recorded client call.
- 404 when the operator reports the instance missing (structured error contract).
- 422 for an unsanitizable `tenant_id`, with the client never called.
- 401 for a missing token, with `WWW-Authenticate: Bearer` and the client never called.

### Manual Testing Steps (live cluster):

1. Run the live round-trip test against a local kind/k3d cluster with the MariaDB Operator
   installed: `uv run pytest tests/test_instances_live.py`.
2. Confirm the DELETE call returns 204 and GET subsequently 404s within the poll window.
3. `kubectl get mariadb,pvc,secret -n tenant-roundtrip` to confirm the instance and its
   dependents are reclaimed and no CR is orphaned; confirm the namespace itself remains.

## Performance Considerations

None beyond the existing per-call API-server timeout (`kube_request_timeout_seconds`, applied by
`delete_mariadb`). Delete is a single custom-object call; operator/K8s garbage collection of
dependents happens asynchronously after the CR delete is accepted and is not awaited by the
endpoint.

## Migration Notes

None — additive route and service function; no data or schema migration.

## References

- Roadmap slice S-03: `context/foundation/roadmap.md:131-142`
- PRD FR-005 + Open Question #4 (deletion safety): `context/foundation/prd.md:83-84`, `:127`
- Delete primitive: `app/k8s.py:146-155`
- Template (GET route + service): `app/routes/instances.py:85-96`, `app/instances.py:223-233`
- Prior slice for cadence/conventions: `context/archive/2026-07-08-list-instances/plan.md`

## Progress

> Convention: `- [ ]` pending, `- [x]` done. Append ` — <commit sha>` when a step lands. Do not rename step titles. See `references/progress-format.md`.

### Phase 1: Service-layer `delete_instance` + cluster-free unit test

#### Automated

- [x] 1.1 Unit tests pass: `uv run pytest tests/test_instances.py` — 187ce99
- [x] 1.2 Full suite passes: `uv run pytest` — 187ce99
- [x] 1.3 Linting passes: `uv run ruff check` — 187ce99
- [x] 1.4 Formatting is clean: `uv run ruff format --check` — 187ce99

#### Manual

- [x] 1.5 `delete_instance` docstring reads clearly for a newcomer, consistent with surrounding service functions — 187ce99

### Phase 2: `DELETE` route + cluster-free route tests

#### Automated

- [x] 2.1 Route tests pass: `uv run pytest tests/test_instances_api.py` — 0712eb2
- [x] 2.2 Full suite passes: `uv run pytest` — 0712eb2
- [x] 2.3 Linting passes: `uv run ruff check` — 0712eb2
- [x] 2.4 Formatting is clean: `uv run ruff format --check` — 0712eb2

#### Manual

- [x] 2.5 DELETE endpoint appears in `/docs` with the shared error shape and a 204 success response — 0712eb2
- [x] 2.6 Module docstring in `app/routes/instances.py` updated to mention the DELETE endpoint — 0712eb2

### Phase 3: Live round-trip proof — delete through the API, confirm reclamation

#### Automated

- [x] 3.1 Full suite passes with no cluster (live module skips cleanly): `uv run pytest` — c834a9d
- [x] 3.2 Linting passes: `uv run ruff check` — c834a9d
- [x] 3.3 Formatting is clean: `uv run ruff format --check` — c834a9d

#### Manual

- [x] 3.4 Against a live cluster, `uv run pytest tests/test_instances_live.py` passes: Ready → API DELETE 204 → GET 404 within the poll window — c834a9d
- [x] 3.5 `kubectl get mariadb -n tenant-roundtrip` shows the instance gone; the namespace remains — c834a9d
