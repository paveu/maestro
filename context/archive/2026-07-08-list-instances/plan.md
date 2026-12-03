# List Instances (`GET /instances`) Implementation Plan

## Overview

Add the third and final instance-lifecycle read endpoint: **`GET /instances`** (FR-004).
An authenticated caller lists instances read **live from the cluster**, optionally
filtered by `tenant_id`. The endpoint performs one cluster-wide, label-selected read
(`app.kubernetes.io/managed-by=maestro`, plus the tenant label when filtered), maps each
returned `MariaDB` CR to the existing `InstanceResponse` shape, and returns them in a
stable order inside an envelope object.

This slice was explicitly deferred from the provision-and-observe slice, which stamped the
tenant label at create time precisely so this listing feature could select on it (see
`context/archive/2026-07-08-provision-and-observe-instance/plan.md:51`).

## Current State Analysis

The instance API today exposes two routes on a single Bearer-gated router
(`app/routes/instances.py`): `POST /instances` and `GET /instances/{tenant_id}/{name}`.
The machinery a list endpoint needs already exists:

- **Labels are stamped at create.** Every `MariaDB` CR carries
  `app.kubernetes.io/managed-by=maestro` (`MANAGED_BY_LABEL`/`MANAGED_BY_VALUE`) and
  `maestro/tenant=<sanitized-tenant>` (`TENANT_LABEL`) — `app/instances.py:21-27`,
  `build_mariadb_body` at `app/instances.py:129-153`.
- **Status mapping is reusable.** `status_from_cr` (`app/instances.py:156-192`) maps operator
  conditions → `InstanceStatus`, defensively tolerating malformed payloads.
- **Response assembly is reusable.** `_to_response` (`app/instances.py:236-244`) builds an
  `InstanceResponse` from `(tenant_id, name, namespace, cr)`.
- **Tenant sanitization is reusable.** `tenant_label_value` (`app/instances.py:94-104`) turns a
  raw tenant id into the exact label value stamped at create, raising a 422 (`_reject_tenant`)
  when it can't.
- **The auth gate and error contract are declared on the router**
  (`app/routes/instances.py:40-45`) and the app (`app/errors.py`), so a new route inherits both
  the Bearer gate and the structured `{"code","message"}` error mapping — including operator
  `ApiException` → mapped status — automatically.

What is missing:

- `MariaDBClient` (`app/k8s.py:60-133`) has `create`/`get`/`delete` primitives but **no list
  primitive**.
- There is **no list/envelope response schema** — only `InstanceResponse` for a single instance
  (`app/schemas.py:75-88`).

Key constraint discovered: a listed CR carries only the **sanitized** tenant label
(e.g. `acme`), its `metadata.name`, and its `metadata.namespace` — **not** the caller's original
raw `tenant_id`. Listed-instance identity is therefore derived from the CR itself (see Key
Discoveries), which is consistent across filtered and unfiltered lists.

## Desired End State

An authenticated caller can `GET /instances` and receive `{"instances": [...]}` — every
maestro-managed instance across all tenant namespaces, each with a live-derived status — sorted
by `(tenant_id, name)`. Adding `?tenant_id=acme` restricts the result to that tenant via a label
selector; a tenant with no instances (or one never seen) returns `{"instances": []}` with 200; a
`tenant_id` that cannot form a valid label returns a structured 422. No token → structured 401,
and nothing in the cluster is read.

Verified by: cluster-free route + service tests covering unfiltered, filtered, empty, invalid
filter (422), and auth (401) paths; and the live round-trip test asserting the instance it
creates appears in a filtered list.

### Key Discoveries:

- Tenant labels stamped at create (`app/instances.py:21-27`, `:143-146`) are the selector this
  endpoint filters on — the whole reason they exist (`.../provision-and-observe-instance/plan.md:51`).
- `status_from_cr` (`app/instances.py:156`) and `_to_response` (`app/instances.py:236`) already
  turn a CR into an `InstanceResponse`; the list maps each item through the same helpers.
- The Kubernetes Python client exposes `CustomObjectsApi.list_cluster_custom_object(group,
  version, plural, label_selector=..., _request_timeout=...)`, returning `{"items": [...]}` — the
  cluster-wide analogue of the existing `get_namespaced_custom_object` call (`app/k8s.py:113-122`).
- A listed CR's identity comes from `metadata.labels["maestro/tenant"]`,
  `metadata.name`, and `metadata.namespace` — the reported `tenant_id` is the **sanitized** form,
  consistent but not necessarily byte-identical to the caller's original POST input.
- The error contract already maps operator `ApiException`s (`app/errors.py:152-166`), so a raw
  list failure needs no new handling in this slice.

## What We're NOT Doing

- **No pagination, no page-size limits, no continue tokens.** The envelope leaves room to add
  them later without a breaking change, but they are not built now.
- **No per-token tenant enforcement.** The filter is attribution-based only; the trusted caller
  can still list every tenant (PRD Non-Goals, FR-004 Socrates note). Cross-tenant visibility is
  intentional for MVP.
- **No raw-tenant round-tripping.** We do not add a create-time annotation to recover the
  caller's original tenant string; the sanitized label value is the reported identity.
- **No namespace-existence check** for a filtered list; "no matches" is an empty list, never a 404.
- **No changes to `POST`/`GET`/create-path behavior**, beyond adding the new route and the client
  primitive.

## Implementation Approach

Follow the same layering the existing endpoints use: a thin route delegates to a service function,
which builds a label selector and calls a new client primitive, then maps each CR through the
existing `status_from_cr`/response helpers. Filtering is pushed to the API server via the label
selector (not done in Python). The filter's `tenant_id`, when present, is validated through the
existing `tenant_label_value` sanitizer so "what is a valid tenant id" is one rule across all
three endpoints, and so the selector uses exactly the label value stamped at create. Results are
sorted deterministically by `(tenant_id, name)` before returning, since Kubernetes does not
guarantee list order.

## Phase 1: Client list primitive & envelope schema

### Overview

Add the two building blocks the service layer needs: a cluster-wide list method on the
Kubernetes client wrapper, and an envelope response model.

### Changes Required:

#### 1. Kubernetes client list primitive

**File**: `app/k8s.py`

**Intent**: Give `MariaDBClient` a `list_mariadb` method that lists `MariaDB` CRs across all
namespaces, filtered by a label selector, so the service layer can select only maestro-managed
(and optionally tenant-scoped) resources in one API call. Mirror the existing single-resource
methods' shape and timeout handling; let `ApiException` propagate to the contract as the other
methods do.

**Contract**: `def list_mariadb(self, label_selector: str) -> list[dict]` — calls
`self._api.list_cluster_custom_object(group=GROUP, version=VERSION, plural=PLURAL,
label_selector=label_selector, _request_timeout=self._request_timeout)` and returns the
response's `"items"` list (defaulting to `[]` if absent). Group/version/plural come from the
module constants (`app/k8s.py:19-21`).

#### 2. List envelope response model

**File**: `app/schemas.py`

**Intent**: Define the response shape for the list endpoint as an envelope wrapping the existing
per-instance model, leaving room to add fields (e.g. count/pagination) later without breaking the
contract.

**Contract**: `class InstanceListResponse(BaseModel)` with a single field
`instances: list[InstanceResponse]`. Reuses `InstanceResponse` unchanged.

### Success Criteria:

#### Automated Verification:

- Type checking passes: `uv run ruff check .`
- Existing tests still pass: `uv run pytest`

#### Manual Verification:

- None for this phase (no behavior wired yet); covered by Phase 3.

---

## Phase 2: Service layer — `list_instances`

### Overview

Add the domain function that builds the label selector, calls the client, and maps each CR into a
sorted list of `InstanceResponse`. Cover it with cluster-free unit tests.

### Changes Required:

#### 1. `list_instances` service function

**File**: `app/instances.py`

**Intent**: Provide the list logic between the route and the client. Build a label selector that
always constrains to maestro-managed resources and, when a `tenant_id` is given, adds the tenant
label; validate that `tenant_id` through the existing sanitizer so an unsanitizable filter is a
422 (consistent with create/get); map each returned CR to an `InstanceResponse` using the
existing helpers; return them sorted by `(tenant_id, name)`.

**Contract**: `def list_instances(client: object, tenant_id: str | None = None) ->
list[InstanceResponse]`.
- Selector when unfiltered: `f"{MANAGED_BY_LABEL}={MANAGED_BY_VALUE}"`.
- Selector when filtered: append `f",{TENANT_LABEL}={tenant_label_value(tenant_id)}"`
  (`tenant_label_value` raises the shared 422 on an unsanitizable id).
- For each CR: read `name` from `metadata.name`, `namespace` from `metadata.namespace`, and the
  per-item `tenant_id` from `metadata.labels[TENANT_LABEL]` (fall back to the empty string if the
  label is missing), then build the response via the existing `_to_response` /
  `InstanceResponse` path (`id = f"{tenant}/{name}"`, status via `status_from_cr`).
- Sort the resulting list by `(tenant_id, name)` before returning.

#### 2. Service-layer tests

**File**: `tests/test_instances.py`

**Intent**: Verify the mapping and selector logic without a cluster, matching how the existing
service tests exercise `build_mariadb_body`/`status_from_cr`.

**Contract**: Tests using a fake client that records the `label_selector` it was called with and
returns canned CR `items`. Cover: (a) unfiltered selector is managed-by only; (b) filtered
selector appends the sanitized tenant label; (c) each item maps to the right `id`/`tenant_id`/
`name`/`namespace`/`status`; (d) results come back sorted by `(tenant, name)` regardless of input
order; (e) an unsanitizable `tenant_id` filter raises the 422 (`HTTPException`).

### Success Criteria:

#### Automated Verification:

- Service tests pass: `uv run pytest tests/test_instances.py`
- Full suite passes: `uv run pytest`
- Linting passes: `uv run ruff check .`

#### Manual Verification:

- None for this phase; behavior is exercised end-to-end in Phase 3.

---

## Phase 3: Route wiring & end-to-end tests

### Overview

Expose `GET /instances` on the existing gated router, add cluster-free route tests across all
paths, and extend the live round-trip to prove a created instance appears in a filtered list.

### Changes Required:

#### 1. `GET /instances` route

**File**: `app/routes/instances.py`

**Intent**: Add a route that reads the optional `tenant_id` query parameter, delegates to
`list_instances`, and returns the envelope. It inherits the Bearer gate and error responses from
the router declaration, so no auth or error handling is added here.

**Contract**: `@router.get("")` handler
`def list_(tenant_id: str | None = None, client: MariaDBClient = Depends(get_client)) ->
InstanceListResponse` — returns `InstanceListResponse(instances=list_instances(client,
tenant_id))`. Import `list_instances` and `InstanceListResponse`. (Note the `POST` handler is
also mounted at `""`; the two coexist because they differ by HTTP method.)

#### 2. Route-level tests

**File**: `tests/test_instances_api.py`

**Intent**: Exercise the full HTTP surface of the list endpoint with the mocked client, matching
the coverage bar the create/get tests set.

**Contract**: Extend `_FakeClient` with a `list_mariadb` recorder returning canned items (and
recording the selector). Tests: (a) unfiltered list → 200 with envelope containing the mapped
instances; (b) `?tenant_id=acme` → 200 and the selector included the sanitized tenant label; (c)
empty result → 200 `{"instances": []}`; (d) unsanitizable `tenant_id` (e.g. a value that
sanitizes to empty) → structured 422; (e) no token → structured 401 with `WWW-Authenticate:
Bearer` and the client never touched.

#### 3. Live round-trip assertion

**File**: `tests/test_instances_live.py`

**Intent**: Prove the list endpoint works against the real operator by asserting the instance the
test provisions shows up in a tenant-filtered list (still skipped when no cluster is present).

**Contract**: After the create succeeds (and while the instance exists), `GET
/instances?tenant_id=roundtrip` returns 200 and its `instances` include an entry whose `id`
equals `roundtrip/roundtrip-live`. Placed so it runs before the `finally` cleanup deletes the
resource.

### Success Criteria:

#### Automated Verification:

- Route tests pass: `uv run pytest tests/test_instances_api.py`
- Full suite passes: `uv run pytest`
- Linting passes: `uv run ruff check .`

#### Manual Verification:

- With a local cluster + operator and `MARIADB_API_TOKEN` set, `uv run uvicorn app.main:app`:
  `GET /instances` (with the token) returns all managed instances; `?tenant_id=<t>` narrows to one
  tenant; an unknown tenant returns an empty list; no token returns a structured 401.
- `/docs` shows `GET /instances` with the `tenant_id` query parameter, the `Authorize` button,
  and the `InstanceListResponse` schema.
- The live round-trip test passes end-to-end against the cluster (create → appears in filtered
  list → Ready → deleted).

**Implementation Note**: After completing this phase and all automated verification passes, pause
for manual confirmation that the manual testing (including the live round-trip against a real
cluster) succeeded before considering the change done.

---

## Testing Strategy

### Unit Tests:

- Selector construction: managed-by-only when unfiltered; tenant label appended when filtered.
- CR → `InstanceResponse` mapping: `id`/`tenant_id`/`name`/`namespace`/`status` all derived
  correctly from labels/metadata/conditions.
- Deterministic sort by `(tenant, name)` regardless of API-server order.
- Invalid `tenant_id` filter → 422 (reusing `tenant_label_value`).

### Integration Tests:

- Route: unfiltered 200, filtered 200 (+ selector assertion), empty 200, invalid-filter 422,
  auth 401 (mocked client, no cluster).

### Manual Testing Steps:

1. Start the API with a token and a reachable cluster that already has ≥1 provisioned instance.
2. `GET /instances` with the token → 200, envelope lists all managed instances.
3. `GET /instances?tenant_id=<existing>` → 200, only that tenant's instances.
4. `GET /instances?tenant_id=<never-used>` → 200, `{"instances": []}`.
5. `GET /instances` with no/invalid token → structured 401.
6. Confirm `/docs` renders the new route, query param, and `InstanceListResponse` schema.

## Performance Considerations

The list is a single cluster-wide API call; filtering happens server-side via the label selector.
At MVP scale this is well within the live-read tradeoff the PRD already accepted (FR-003/004
Socrates notes). No pagination is added, consistent with What We're NOT Doing.

## Migration Notes

None. Purely additive — a new route, a new client method, and a new schema. No data or existing
contract changes.

## References

- PRD requirement: FR-004 (`context/foundation/prd.md`) — list, optionally tenant-filtered, read
  live from the cluster.
- Deferred from: `context/archive/2026-07-08-provision-and-observe-instance/plan.md:51`
  ("No list route … This slice stamps the tenant label that S-02 will select on").
- Reuse targets: `app/instances.py:94-104` (`tenant_label_value`), `:156-192` (`status_from_cr`),
  `:236-244` (`_to_response`); `app/k8s.py:113-122` (single-resource read pattern);
  `app/schemas.py:75-88` (`InstanceResponse`).

## Progress

> Convention: `- [ ]` pending, `- [x]` done. Append ` — <commit sha>` when a step lands. Do not rename step titles. See `references/progress-format.md`.

### Phase 1: Client list primitive & envelope schema

#### Automated

- [x] 1.1 Type checking passes: `uv run ruff check .` — 3f130f5
- [x] 1.2 Existing tests still pass: `uv run pytest` — 3f130f5

### Phase 2: Service layer — `list_instances`

#### Automated

- [x] 2.1 Service tests pass: `uv run pytest tests/test_instances.py` — 7cbf30c
- [x] 2.2 Full suite passes: `uv run pytest` — 7cbf30c
- [x] 2.3 Linting passes: `uv run ruff check .` — 7cbf30c

### Phase 3: Route wiring & end-to-end tests

#### Automated

- [x] 3.1 Route tests pass: `uv run pytest tests/test_instances_api.py` — a564ad3
- [x] 3.2 Full suite passes: `uv run pytest` — a564ad3
- [x] 3.3 Linting passes: `uv run ruff check .` — a564ad3

#### Manual

- [x] 3.4 API manual check: unfiltered lists all, filter narrows, unknown tenant empty, no-token 401 — a564ad3
- [x] 3.5 `/docs` shows `GET /instances` with `tenant_id` param and `InstanceListResponse` schema — a564ad3
- [x] 3.6 Live round-trip passes end-to-end (create → appears in filtered list → Ready → deleted) — a564ad3
