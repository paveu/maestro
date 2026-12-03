# Provision an Instance and Observe Live Ready — Implementation Plan

## Overview

Build the first user-facing slice of the API: an authenticated caller `POST /instances` with a name, a minimal spec, and a `tenant_id`; the API ensures the tenant's Kubernetes namespace exists, creates a `MariaDB` Custom Resource in it (stamped with a tenant label), and returns the instance with an initial status. Subsequent `GET /instances/{tenant_id}/{name}` reads the CR **live** from the cluster and maps the operator's reconciliation conditions to a simple status — `Ready` only when the operator explicitly reports `Ready=True`, `Error`/`Pending`/`Unknown` otherwise — so the API never reports a false `Ready`.

This slice reuses the machinery the foundations already delivered: the `MariaDBClient` create/get primitives (`app/k8s.py`), the static Bearer gate (`app/auth.py`, `require_token`), and the structured error contract (`app/errors.py`, which already passes 404/409/422/400 through and collapses everything else to 502). It adds one new namespace-ensure primitive, the instance schemas, a condition→status mapping, namespace/label derivation, and two routes. The temporary `/auth-check` and `/error-check` probes are removed, since the real instance routes now exercise the auth gate and operator-error mapping end-to-end.

## Current State Analysis

The app is a scaffolded FastAPI service with a working operator client, an enforced auth gate, and a complete error contract — but no instance routes, no request/response schemas, and no tenant-namespace logic yet.

- **The operator client has exactly the primitives this slice builds on.** `app/k8s.py:59-101` — `MariaDBClient` wraps `CustomObjectsApi` with `create_mariadb(namespace, body)`, `get_mariadb(namespace, name)`, and `delete_mariadb(namespace, name)`, using centralized `GROUP="k8s.mariadb.com"`, `VERSION="v1alpha1"`, `PLURAL="mariadbs"` (`app/k8s.py:18-20`). It deliberately lets `ApiException` propagate for the error contract to map. **What's missing:** a primitive to ensure a namespace exists (create-if-absent), which this slice adds.
- **The Ready-condition read already exists in test code and generalizes cleanly.** `tests/test_operator_roundtrip.py:62-70` (`_is_ready`) reads `status.conditions[]` and returns true when an entry has `type == "Ready"` and `status == "True"`. This is the seed of the fuller status mapping (add Pending/Error/Unknown).
- **A proven minimal CR body already exists.** `tests/test_operator_roundtrip.py:42-59` (`_mariadb_body`) builds a CR that genuinely reconciles: `spec.rootEmptyPassword: true`, `spec.replicas: 1`, `spec.storage.size: "1Gi"`. The create-schema→CR builder uses this exact shape.
- **The error contract already handles every failure path this slice needs.** `app/errors.py:70` passes `{400, 404, 409, 422}` through unchanged and collapses all else to 502; `app/errors.py:131-149` reshapes `HTTPException` (auth 401, with `WWW-Authenticate` preserved) and validation 422. So a duplicate-name 409 from the operator, a bad-spec rejection, and a missing token all already produce structured bodies — this slice raises/propagates the right exceptions and the contract does the rest.
- **Auth is a drop-in dependency.** `app/auth.py:31` — attach `Depends(require_token)` to a route (or its router) to gate it, exactly as `/auth-check` does today (`app/main.py:53-57`).
- **Config is centralized and env-overridable.** `app/config.py:13-28` — `Settings` (prefix `MARIADB_API_`) holds `namespace` (the fixed scaffold namespace, now superseded per-tenant), `kubeconfig`/`kube_context`, and `token`. A namespace **prefix** setting is added here.
- **Testing is two-tiered.** `tests/test_health.py` / `tests/test_auth.py` / `tests/test_errors.py` use a module-level `TestClient(app)` and always run in CI; `tests/test_operator_roundtrip.py` is guarded by `operator_available()` (`tests/conftest.py:20`) and skips without a cluster. This slice adds cluster-free route tests (mocking the client) **and** extends the live round-trip.
- **Temporary probes are marked for removal.** `/auth-check` (`app/main.py:53`) and `/error-check` (`app/main.py:76`) both carry comments saying they exist only until the real instance routes land. This slice is that landing.

## Desired End State

An authenticated caller can:

1. `POST /instances` with `{name, tenant_id, spec: {storage_size, replicas}}` and a valid Bearer token → the API sanitizes `tenant_id` into a namespace (`tenant-<sanitized>`), ensures that namespace exists, creates a `MariaDB` CR named `name` in it (labeled with the tenant), and returns `201` with the instance representation (id = `{tenant_id}/{name}`, tenant_id, name, namespace, status).
2. `GET /instances/{tenant_id}/{name}` with a valid token → the API reads the CR live and returns its representation with a status derived from the operator's current conditions: `Ready` only when `Ready=True`, else `Pending` / `Error` / `Unknown`.
3. Observe the status transition `Pending → Ready` across repeated GETs as the operator reconciles, matching real Pods/StatefulSets appearing in the cluster.

**Guarantees that hold at the end state:**
- No request without a valid token creates, reads, or mutates anything (401, nothing touched).
- A `Ready` response means the operator genuinely reports `Ready=True` — a still-reconciling or failed instance is never reported `Ready`.
- A repeated `POST` with the same `(tenant_id, name)` yields exactly one instance: the second returns a structured `409 Conflict`, never a duplicate or orphan.
- An invalid spec or operator rejection surfaces as a structured error via the existing contract — no raw Kubernetes detail leaks.

**How to verify:** `make test` passes (cluster-free route/schema/mapping tests always run; the live round-trip runs when a cluster is present); `make lint` clean. Manually, with `make cluster-up` and `make start`: `curl` a `POST /instances` returns 201; repeated GETs show `Pending → Ready`; `kubectl get mariadb -A` shows the CR in the tenant namespace; a second identical POST returns 409; a POST with no token returns a structured 401.

### Key Discoveries:

- `app/k8s.py:59-101` — `MariaDBClient` already has create/get/delete; add only `ensure_namespace`. Group/version/plural centralized at `app/k8s.py:18-20`.
- `tests/test_operator_roundtrip.py:62-70` — the `Ready=True` condition read; generalize into the status mapping (add Pending/Error/Unknown).
- `tests/test_operator_roundtrip.py:42-59` — the proven reconciling CR body shape (`rootEmptyPassword`, `replicas`, `storage.size`); reuse for the CR builder.
- `app/errors.py:70` — `{400,404,409,422}` pass through, else→502; the duplicate-name 409 and bad-spec paths need no new handler.
- `app/auth.py:31` — `Depends(require_token)` gates a route/router; mirror `/auth-check`.
- `app/config.py:13-28` — add a namespace-prefix setting here; env-overridable via `MARIADB_API_`.
- Namespace names must be valid DNS-1123 labels (lowercase alphanumeric + `-`, ≤63 chars); labels values have their own constraints — sanitize `tenant_id` once, shared by namespace derivation and the tenant label.
- Lesson to honor (`context/foundation/lessons.md`): no planning identifiers (S-01, FR-xxx, phase numbers) in code comments; write comments for a newcomer, spelling out domain terms.

## What We're NOT Doing

- **No list route** (`GET /instances`) and **no tenant-filtered listing** — that is S-02. This slice stamps the tenant label that S-02 will select on, but builds no list endpoint.
- **No delete route** — that is S-03. (The live test still deletes its own CR for cleanup via the existing client primitive, but no `DELETE /instances` route ships.)
- **No update/PATCH** — that is S-04 (nice-to-have).
- **No auth-based tenant binding.** `tenant_id` comes from the request body (trusted caller); the token is not tenant-scoped. Deferred per PRD.
- **No namespace teardown.** The tenant namespace is created on first use and left in place; teardown is deferred.
- **No soft-delete / confirmation / PVC cleanup logic.** Out of scope for this slice.
- **No arbitrary operator-spec passthrough.** The create schema exposes a small fixed set of fields (storage size, replicas); callers cannot inject arbitrary operator fields.
- **No ResourceQuota / NetworkPolicy** per namespace — resource-consumption isolation is out of MVP scope.
- **No caching of status.** Every GET reads live from the cluster (the core rule).

## Implementation Approach

Introduce a thin domain/service layer between the routes and the raw client, keeping routes declarative and all K8s-shaping logic testable in isolation:

1. **Schemas** (`app/schemas.py`, new) — Pydantic request/response models: `InstanceSpec` (storage_size, replicas with defaults), `CreateInstanceRequest` (name, tenant_id, spec), and `InstanceResponse` (id, tenant_id, name, namespace, status). `status` is an enum (`Ready`/`Pending`/`Error`/`Unknown`). These give typed contracts at the boundary and populate OpenAPI.

2. **Instance service** (`app/instances.py`, new) — pure functions plus a small orchestration layer:
   - `namespace_for_tenant(tenant_id)` → sanitize to `tenant-<dns-1123>`.
   - `tenant_label_value(tenant_id)` → sanitized label value; label keys are constants.
   - `build_mariadb_body(name, tenant_id, spec)` → the CR dict (reusing the proven reconciling shape) with the tenant label in `metadata.labels`.
   - `status_from_cr(cr)` → map `status.conditions` to the status enum (Ready only if `Ready=True`; Error if a failure condition is present; Pending while reconciling; Unknown if status/conditions absent).
   - `create_instance(client, req)` and `get_instance(client, tenant_id, name)` → orchestrate ensure-namespace + create/get, returning `InstanceResponse`. These take the client as a parameter so tests can pass a mock.

3. **Client primitive** (`app/k8s.py`) — add `ensure_namespace(name)`: create the namespace, treating an already-exists 409 as success (idempotent), leaving all other `ApiException`s to propagate to the error contract.

4. **Routes** (`app/routes/instances.py` or a section of `app/main.py` — follow whichever the app already implies; a dedicated router module is cleaner) — an `APIRouter` gated by `Depends(require_token)`, with `POST /instances` (201) and `GET /instances/{tenant_id}/{name}`. A `MariaDBClient` dependency is injected so route tests can override it. Routes call the service functions and let exceptions flow to the contract.

5. **Wiring + cleanup** (`app/main.py`) — include the instances router; remove `/auth-check` and `/error-check` and their now-dead helper imports; keep `_ERROR_RESPONSES` attached to the instance routes so the error shape stays documented.

6. **Tests** — cluster-free route/schema/mapping tests (mock the client) that always run in CI, plus an extension to the live round-trip driving `POST → GET-until-Ready → cleanup` through the real API.

## Critical Implementation Details

- **`Ready` must be provable, never assumed.** `status_from_cr` returns `Ready` **only** when a condition has `type == "Ready"` and `status == "True"`. A CR with no `status`, no `conditions`, or an unreadable shape maps to `Unknown` (or `Pending`), never `Ready`. This single function is the guard for the core "no false Ready" NFR — test it against absent-status, in-progress, ready, and failed fixtures explicitly.
- **Sanitize `tenant_id` once, use it for both namespace and label.** Kubernetes namespaces must be valid DNS-1123 labels (lowercase alphanumeric and `-`, start/end alphanumeric, ≤63 chars). The `tenant-` prefix guards against collisions with system namespaces and against an empty/leading-digit-only tenant id producing an invalid name. Validate `tenant_id` format on input so two distinct raw ids can't silently collapse to one namespace — reject with a 422 if it can't form a valid label.
- **`ensure_namespace` is idempotent by design.** A 409 (namespace already exists) is the expected path on every create after the first for a tenant; swallow only the 409, re-raise every other `ApiException` so genuine failures still reach the error contract.
- **Duplicate create returns 409 via the operator, not a pre-check.** Do not read-before-create (it races). Just create; if the operator returns 409 because the CR name is taken in that namespace, the existing error contract surfaces it as a structured 409. This keeps "exactly one instance or none" without extra state.
- **The live round-trip is the only place the real condition→status mapping is proven.** The mock-based tests assert the mapping logic against fixtures; only the live test proves those fixtures match what the real operator actually emits. Keep the generous poll timeout (minutes) from the existing round-trip — a cold cluster pulling the MariaDB image is slow, and an impatient timeout would read as a broken mapping.

## Phase 1: Instance domain & service layer

### Overview

Build the typed schemas, the tenant→namespace/label derivation, the CR body builder, the condition→status mapping, and the `ensure_namespace` client primitive. All pure/near-pure logic, fully covered by cluster-free unit tests. No routes yet — this phase is the testable core the routes will call.

### Changes Required:

#### 1. Instance schemas

**File**: `app/schemas.py` (new)

**Intent**: Define the typed request/response contracts at the API boundary so validation, OpenAPI docs, and the status enum all derive from one place.

**Contract**: Pydantic models:
- `InstanceStatus` — a string enum: `Ready`, `Pending`, `Error`, `Unknown`.
- `InstanceSpec` — `storage_size: str` (default `"1Gi"`), `replicas: int` (default `1`, ≥1). Reasonable validation bounds.
- `CreateInstanceRequest` — `name: str`, `tenant_id: str`, `spec: InstanceSpec` (default-constructed if omitted). `name` and `tenant_id` validated to non-empty; `tenant_id` constrained so it can form a valid DNS-1123 label after sanitization (or a clear rule the service enforces).
- `InstanceResponse` — `id: str` (the composite `{tenant_id}/{name}`), `tenant_id: str`, `name: str`, `namespace: str`, `status: InstanceStatus`.

#### 2. Instance service layer

**File**: `app/instances.py` (new)

**Intent**: Own all the logic that turns a request into a CR and a CR into a response, isolated from HTTP and from the raw client so it is unit-testable without a cluster.

**Contract**: Functions:
- `namespace_for_tenant(tenant_id: str) -> str` — returns `tenant-<sanitized>`; sanitization lowercases and replaces invalid chars, enforces the DNS-1123 label rules and length cap. Raises a clear error (mapped to 422) if a valid label can't be formed.
- `tenant_label_value(tenant_id: str) -> str` — sanitized value for the tenant label; label key(s) as module constants (e.g. a `managed-by` marker plus a tenant label).
- `build_mariadb_body(req: CreateInstanceRequest) -> dict` — the CR dict reusing the proven reconciling shape (`rootEmptyPassword: true`, `replicas`, `storage.size`), with `metadata.name`, `metadata.labels` (tenant + managed-by), and the spec fields from the request.
- `status_from_cr(cr: dict) -> InstanceStatus` — maps `status.conditions`: `Ready` iff a `Ready` condition has `status == "True"`; `Error` if a failure-signalling condition is present; `Pending` while reconciling; `Unknown` if status/conditions are absent or unreadable.
- `create_instance(client, req) -> InstanceResponse` and `get_instance(client, tenant_id, name) -> InstanceResponse` — orchestrate ensure-namespace + create/get and build the response. Client is a parameter (dependency-injected) so tests pass a mock.

**Note on the status heuristic**: distinguishing `Error` from `Pending` is the one non-obvious bit — base it on the operator's condition `reason`/`message` or a non-Ready terminal condition rather than guessing. Verify the exact condition shapes against the live operator in Phase 3; until then the mapping errs toward non-Ready (Pending/Unknown), never toward a false Ready.

#### 3. Namespace-ensure client primitive

**File**: `app/k8s.py`

**Intent**: Give the service a way to guarantee a tenant namespace exists before creating a CR in it, idempotently.

**Contract**: Add `MariaDBClient.ensure_namespace(name: str) -> None` using `client.CoreV1Api().create_namespace(...)`. A 409 (already exists) is swallowed as success; every other `ApiException` propagates unchanged (the error contract maps it). Add a `CoreV1Api` handle alongside the existing `CustomObjectsApi` in `__init__`.

#### 4. Config: namespace prefix

**File**: `app/config.py`

**Intent**: Make the tenant-namespace prefix configurable rather than hard-coded, consistent with the existing settings pattern.

**Contract**: Add a `namespace_prefix: str = "tenant-"` field (env-overridable `MARIADB_API_NAMESPACE_PREFIX`). `namespace_for_tenant` reads it via `get_settings()`. The existing `namespace` scaffold field can remain for the (soon-removed) round-trip usage or be retired once Phase 3 repoints the live test.

#### 5. Unit tests for the domain/service layer

**File**: `tests/test_instances.py` (new)

**Intent**: Lock in the pure logic — especially the status mapping — without a cluster, so CI proves the core rules on every PR.

**Contract**: Cluster-free tests:
- `namespace_for_tenant`: sanitizes uppercase/underscores/spaces; rejects (422-mapped error) input that can't form a valid label; enforces the length cap; stable/deterministic.
- `build_mariadb_body`: produces the expected CR shape with the tenant + managed-by labels and the spec fields; defaults applied when spec omitted.
- `status_from_cr`: **explicit fixtures** for — no `status` key → non-Ready (Unknown); `conditions` present but Ready=False → Pending; Ready=True → Ready; a failure condition → Error. This is the NFR-critical test.
- `create_instance` / `get_instance` with a **mock client**: create calls `ensure_namespace` then `create_mariadb` with the built body and returns the composite id; get calls `get_mariadb` and maps status.

### Success Criteria:

#### Automated Verification:

- Unit tests pass: `make test` (the new `tests/test_instances.py` runs and is green, cluster-free)
- Linting passes: `make lint`
- `status_from_cr` has explicit test cases for all four states, and the absent-status and Ready=False fixtures both map to non-Ready.
- `ensure_namespace` test proves a 409 is swallowed and any other `ApiException` propagates.

#### Manual Verification:

- Reading `app/instances.py`, the `Ready` branch is reachable only when a condition is explicitly `Ready=True`.
- Namespace/label sanitization produces human-legible names (`tenant-acme`), not hashes.

**Implementation Note**: After completing this phase and all automated verification passes, pause here for manual confirmation from the human before proceeding. Phase blocks use plain bullets — the corresponding `- [ ]` checkboxes live in the `## Progress` section at the bottom.

---

## Phase 2: Instance routes, wiring & probe removal

### Overview

Expose the service through two gated routes, wire them into the app, and remove the temporary `/auth-check` and `/error-check` probes now that the real routes exercise the auth gate and operator-error mapping. Cover the routes with cluster-free tests using a mocked client, and re-point the auth/error coverage the probes used to carry onto the real instance routes.

### Changes Required:

#### 1. Instance router

**File**: `app/routes/instances.py` (new; or an equivalent router section if the app keeps routes in `main.py`)

**Intent**: Provide `POST /instances` and `GET /instances/{tenant_id}/{name}`, gated by the Bearer token, delegating all logic to the service layer and letting exceptions flow to the error contract.

**Contract**: An `APIRouter` with `dependencies=[Depends(require_token)]` and `responses=_ERROR_RESPONSES` on the routes so the structured error shape is documented:
- `POST /instances` — body `CreateInstanceRequest`, returns `InstanceResponse` with `201 Created`. Calls `create_instance`. A duplicate `(tenant_id, name)` produces an operator 409 that the contract surfaces as a structured 409; a bad spec/operator rejection surfaces via the contract.
- `GET /instances/{tenant_id}/{name}` — returns `InstanceResponse`; a not-found CR surfaces as a structured 404 (operator 404 passes through the contract).
- The `MariaDBClient` is provided via a FastAPI dependency (e.g. a `get_client` provider) so tests can `app.dependency_overrides` it with a mock.

#### 2. App wiring + probe removal

**File**: `app/main.py`

**Intent**: Activate the instance routes and delete the now-redundant temporary scaffolding.

**Contract**: `app.include_router(instances_router)`. Remove the `/auth-check` route (`app/main.py:53-64`) and the `/error-check` route (`app/main.py:76-93`), plus their now-unused imports (`require_token` import here if only used by the probe — it moves to the router; `ApiException` import if only used by `/error-check`). Keep `register_exception_handlers(app)` and `/healthz` unchanged. Keep `_ERROR_RESPONSES` (now referenced by the instance routes).

#### 3. Route tests (cluster-free, mocked client)

**File**: `tests/test_instances_api.py` (new)

**Intent**: Prove the HTTP surface — success, auth gating, validation, and the error paths — without a cluster, always running in CI.

**Contract**: Module-level `TestClient(app)` with the client dependency overridden by a mock (mirroring the fixture style in `tests/test_auth.py`):
- `POST /instances` happy path → 201 with the `InstanceResponse` body (mock client returns a created CR); assert `ensure_namespace` + `create_mariadb` were called with the derived namespace and built body.
- `POST /instances` without a token → 401 structured body with `WWW-Authenticate: Bearer` (this replaces the `/auth-check` coverage).
- `POST /instances` with an invalid body (missing name / bad replicas) → 422 structured body, no client call.
- `POST /instances` when the mock client raises a 409 `ApiException` → structured 409 (duplicate name).
- `GET /instances/{tenant}/{name}` happy path → 200 with mapped status; not-found (mock raises 404) → structured 404. (These replace the `/error-check` operator-mapping coverage.)

#### 4. Update existing probe-coupled tests

**File**: `tests/test_auth.py`, `tests/test_errors.py`

**Intent**: The probes are gone, so tests that hit `/auth-check` or `/error-check` must move to the real routes without losing coverage.

**Contract**: Re-point auth-gate assertions (missing/malformed/wrong/valid token, fail-closed, non-ASCII) onto a real gated route (e.g. `GET /instances/...` or `POST /instances`), and re-point the operator-error-mapping assertions onto the mocked-client route behavior. Keep the "never leak internals" assertions. `tests/test_health.py` is untouched (liveness stays open).

### Success Criteria:

#### Automated Verification:

- All tests pass: `make test`
- Linting passes: `make lint`
- No reference to `/auth-check` or `/error-check` remains in `app/` or `tests/` (`grep -r auth-check app tests` and `grep -r error-check app tests` return nothing).
- Route tests cover: 201 create, 401 no-token (with `WWW-Authenticate`), 422 bad body, 409 duplicate, 200 get, 404 not-found.

#### Manual Verification:

- `make start` (with `make cluster-up` done and `MARIADB_API_TOKEN` set); `/docs` shows `POST /instances` and `GET /instances/{tenant_id}/{name}` with the `Authorize` button and the `ErrorResponse`/`InstanceResponse` schemas, and no probe routes.
- `curl -X POST .../instances` with no token → structured 401; with a valid token and body → 201.

**Implementation Note**: After completing this phase and all automated verification passes, pause here for manual confirmation from the human before proceeding.

---

## Phase 3: Live end-to-end proof

### Overview

Prove the north-star loop against a real operator: drive `POST /instances → GET until Ready → cleanup` through the actual API (not the raw client), confirming the condition→status mapping matches what the real operator emits. This is the only place the real reconciliation is exercised; it skips cleanly where no cluster is present.

### Changes Required:

#### 1. Extend the live round-trip to exercise the API

**File**: `tests/test_operator_roundtrip.py` (extend) or `tests/test_instances_live.py` (new, same skip guard)

**Intent**: Validate the full user-facing loop end-to-end, so the "status is live truth, never a false Ready" claim is proven against the real operator through the API surface, not just the client.

**Contract**: Guarded by the existing `operator_available()` skip (`tests/conftest.py:20`). Using `TestClient(app)` with a real (non-mocked) client and `MARIADB_API_TOKEN` configured:
- `POST /instances` with a test tenant + name → 201; assert the CR appears in the derived tenant namespace (`kubectl`-equivalent via the client, or a follow-up GET).
- Poll `GET /instances/{tenant}/{name}` until `status == "Ready"` within the generous existing timeout (minutes); assert it transitions through non-Ready first (never a premature Ready).
- Cleanup in a `finally` block: delete the CR (existing `delete_mariadb` primitive) and tolerate a 404, mirroring `tests/test_operator_roundtrip.py:88-116` — no orphan left behind. Also pre-clean any leftover from a prior killed run before creating.
- If the live test creates the tenant namespace, leaving it in place afterward is acceptable (teardown is out of scope) — only the CR must be cleaned.

#### 2. Retire or repoint the raw-client round-trip

**File**: `tests/test_operator_roundtrip.py`

**Intent**: Avoid two overlapping live tests; the API-level test now covers the seam end-to-end.

**Contract**: Either fold the raw-client round-trip into the new API-level test or keep it as a lower-level seam check — decide during implementation to avoid redundant cluster time. If the `MARIADB_API_NAMESPACE` scaffold setting is now unused, retire it from `app/config.py` and `docker-compose.local.yml`.

### Success Criteria:

#### Automated Verification:

- `make test` with a cluster present: the live API test runs and reaches `Ready`, then leaves no `MariaDB` CR behind (`make cluster-status` shows none for the test instance afterward).
- `make test` without a cluster: the live test skips (via `operator_available()`), the rest of the suite is green.
- Linting passes: `make lint`.

#### Manual Verification:

- `make cluster-up` + `make start`; `curl -X POST .../instances` (valid token) → 201; repeated `curl .../instances/{tenant}/{name}` shows `Pending` then `Ready` within a few minutes; `kubectl get mariadb -A` shows the CR in `tenant-<...>`; a second identical POST returns 409; deleting the CR (or via S-03 later) makes cluster resources disappear.
- Confirm no false Ready: the status is `Pending`/`Unknown` while Pods are still starting, flips to `Ready` only once the operator's `Ready` condition is `True`.

**Implementation Note**: After completing this phase and all automated verification passes, pause here for final manual confirmation from the human that the north-star loop works before considering the slice done.

---

## Testing Strategy

### Unit tests (cluster-free, always run in CI):

- `status_from_cr`: absent status → non-Ready; Ready=False → Pending; Ready=True → Ready; failure condition → Error (the NFR-critical cases).
- `namespace_for_tenant` / `tenant_label_value`: sanitization, invalid-input rejection, length cap, determinism.
- `build_mariadb_body`: correct CR shape, labels, spec defaults.
- `ensure_namespace`: 409 swallowed, other `ApiException` propagates.

### Integration tests (cluster-free via `TestClient`, mocked client):

- `POST /instances`: 201 happy path (asserts derived namespace + built body), 401 no-token (with `WWW-Authenticate`), 422 bad body, 409 duplicate.
- `GET /instances/{tenant}/{name}`: 200 with mapped status, 404 not-found.
- Auth-gate and operator-error-mapping coverage re-pointed from the removed probes.

### Live test (skips without a cluster):

- `POST → GET-until-Ready → cleanup` through the API against a real operator; no orphan left.

### Manual Testing Steps:

1. `make cluster-up` (once), set `MARIADB_API_TOKEN`, `make start`.
2. Open `/docs`; confirm the two instance routes, the `Authorize` button, and the schemas; confirm no probe routes.
3. `curl -X POST localhost:18800/instances` with no token → structured 401.
4. `curl -X POST` with a valid token + `{name, tenant_id, spec}` → 201.
5. `curl localhost:18800/instances/{tenant_id}/{name}` repeatedly → `Pending` → `Ready`.
6. `kubectl get mariadb -A` → CR in `tenant-<sanitized>` namespace with the tenant label.
7. Repeat the POST → structured 409.

## Performance Considerations

Live reads on every GET are a conscious choice (eliminating state drift matters more than read latency at MVP scale). No caching. `ensure_namespace` runs on every create but is a cheap idempotent call; the create path is not latency-sensitive for a provisioning API.

## Migration Notes

None — no data store. The two temporary probe routes (`/auth-check`, `/error-check`) are removed; the only consumer of their old behavior is the test suite, which is updated in Phase 2. If the `MARIADB_API_NAMESPACE` scaffold setting is retired in Phase 3, `docker-compose.local.yml` drops the corresponding env var.

## References

- Roadmap slice: `context/foundation/roadmap.md` (S-01, provision-and-observe-instance)
- PRD: `context/foundation/prd.md` (US-01, FR-002, FR-003, FR-008, FR-001, FR-007; NFRs on live-truth status and no orphans/duplicates)
- Client primitives to build on: `app/k8s.py:59-101`
- Proven reconciling CR body + Ready-condition read: `tests/test_operator_roundtrip.py:42-70`
- Error contract (passthrough + 502 collapse): `app/errors.py:70`, `app/errors.py:152-166`
- Auth dependency: `app/auth.py:31`; probe to mirror then remove: `app/main.py:53`
- Test style to mirror: `tests/test_auth.py`, `tests/test_errors.py`; live-skip guard: `tests/conftest.py:20`
- Lessons: `context/foundation/lessons.md` (no planning IDs in comments; write for a newcomer)

## Progress

> Convention: `- [ ]` pending, `- [x]` done. Append ` — <commit sha>` when a step lands. Do not rename step titles. See `references/progress-format.md`.

### Phase 1: Instance domain & service layer

#### Automated

- [x] 1.1 Unit tests pass: `make test` (new `tests/test_instances.py` green, cluster-free) — 1f60ae2
- [x] 1.2 Linting passes: `make lint` — 1f60ae2
- [x] 1.3 `status_from_cr` has explicit cases for all four states; absent-status and Ready=False both map to non-Ready — 1f60ae2
- [x] 1.4 `ensure_namespace` test proves 409 swallowed and other `ApiException` propagates — 1f60ae2

#### Manual

- [x] 1.5 `Ready` branch in `app/instances.py` reachable only when a condition is explicitly `Ready=True` — 1f60ae2
- [x] 1.6 Namespace/label sanitization produces human-legible names (`tenant-acme`), not hashes — 1f60ae2

### Phase 2: Instance routes, wiring & probe removal

#### Automated

- [x] 2.1 All tests pass: `make test` — 7415934
- [x] 2.2 Linting passes: `make lint` — 7415934
- [x] 2.3 No `/auth-check` or `/error-check` reference remains in `app/` or `tests/` — 7415934
- [x] 2.4 Route tests cover 201 create, 401 no-token (with `WWW-Authenticate`), 422 bad body, 409 duplicate, 200 get, 404 not-found — 7415934

#### Manual

- [x] 2.5 `/docs` shows both instance routes + `Authorize` + schemas, and no probe routes — 7415934
- [x] 2.6 `curl` POST with no token → structured 401; with valid token + body → 201 — 7415934

### Phase 3: Live end-to-end proof

#### Automated

- [x] 3.1 With a cluster: live API test runs, reaches `Ready`, leaves no CR behind — 516b6c2
- [x] 3.2 Without a cluster: live test skips; rest of suite green — 516b6c2
- [x] 3.3 Linting passes: `make lint` — 516b6c2

#### Manual

- [x] 3.4 `curl` POST → 201; repeated GET shows `Pending → Ready`; `kubectl get mariadb -A` shows CR in `tenant-<...>`; second POST → 409 — 516b6c2
- [x] 3.5 No false Ready: status is Pending/Unknown while Pods start, flips to Ready only when the operator's Ready condition is True — 516b6c2
