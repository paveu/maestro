# Retry-safe Instance Create Implementation Plan

## Overview

Make `POST /instances` safe to retry: when the requested instance already exists exactly as asked (same tenant, same name, same API-set fields), answer `200 OK` with the live instance instead of `409 Conflict`. A different request on a taken name stays a `409`, now with a message that says why. No new storage: the live `MariaDB` custom resource is the only source of truth.

## Current State Analysis

From the frame brief (`frame.md`, confidence HIGH):

- `create_instance` (`app/instances.py:218-232`) does a bare create; the API-server `409 AlreadyExists` flows unchanged through `_OPERATOR_PASSTHROUGH_STATUSES` (`app/errors.py:70`) into a structured `409 conflict`.
- `ensure_namespace` already treats its own `409` as success (`app/k8s.py:96-100`), so the create path's first step is retry-safe; only the resource create is not.
- The instance name is caller-chosen and becomes `metadata.name` (`app/instances.py:153`), so `(tenant_id, name)` is a natural idempotency key. The only caller is the trusted panel, and it retries only its own requests; an `Idempotency-Key` header is not needed.
- `build_mariadb_body` (`app/instances.py:140-164`) sets exactly: labels `managed-by` + `tenant`, `spec.replicas`, `spec.storage.size`, `spec.rootEmptyPassword`. The operator adds further spec fields on its own.
- Current behaviour is locked in by `tests/test_instances.py:238-246` and `tests/test_instances_api.py:235-253`.

## Desired End State

- First create: `201 Created` (unchanged).
- Retry of an identical create (any number of times): `200 OK`, body is the instance with its live status; exactly one `MariaDB` CR in the cluster.
- Create on a taken name with a different spec or tenant label: `409 conflict` with a message naming the instance and stating the existing one differs.
- Two concurrent identical creates: one `201`, one `200`, one CR.

### Key Discoveries:

- `MariaDBClient.get_mariadb` (`app/k8s.py:135-144`) already exists with the request timeout; no new client primitive needed.
- The route fixes `status_code=201` on the decorator (`app/routes/instances.py:66`); returning `200` on the retry path needs FastAPI's injected `Response` to override the status.
- Comments must follow `context/foundation/lessons.md`: no planning IDs or jargon, written for a newcomer.

## What We're NOT Doing

- No `Idempotency-Key` header and no stored request records (frame decision).
- No mapping of Kubernetes client timeouts (urllib3 errors) to `504`; today they surface as a generic `500`. Recorded as a follow-up.
- No overall deadline across the two sequential Kubernetes calls on create.
- No comparison of operator-defaulted spec fields; only fields the API itself sets.
- No change to update, delete or list behaviour.

## Prerequisites

- Phase 1: none (cluster-free).
- Phase 2 manual checks (2.4, 2.5): a local kind cluster with the MariaDB Operator (`make cluster-up`), which needs `kind`, `kubectl` and `helm` installed. Without them the live rows stay pending and the live test skips.

## Implementation Approach

Catch the conflict in the service layer, read the existing resource once, and compare it to the body the API would have sent. The comparison lives in a small pure function so it is unit-testable without a cluster. The service returns whether the instance was newly created; the route turns that into `201` or `200`. A concurrent create needs no locking: Kubernetes name uniqueness picks one winner, and the loser takes the same conflict-then-compare path.

## Critical Implementation Details

**State sequencing**: if the follow-up read after a `409` returns `404` (the instance was deleted between the two calls), re-raise the original `409` rather than retrying the create; a retry loop here could recreate an instance someone just deleted.

## Phase 1: Retry-safe create in the service layer

### Overview

Teach `create_instance` to recognise an identical existing instance and report whether it created anything.

### Changes Required:

#### 1. Match function

**File**: `app/instances.py`

**Intent**: Decide whether an existing `MariaDB` resource is the one this request asks for, using only the fields the API sets.

**Contract**: `matches_request(existing: dict, desired: dict) -> bool` where `desired` is the output of `build_mariadb_body`. True when the `managed-by` and tenant labels, `spec.replicas` and `spec.storage.size` are equal. `rootEmptyPassword` is deliberately not compared: the API always sets it, so it carries no signal and only adds the risk of a false mismatch if the operator rewrites it. Also expose which fields differ (for logging), e.g. a helper returning the list of differing field names. Must tolerate missing/`None` `metadata`, `labels`, `spec` or `storage` without raising (treat as no match).

#### 2. Create outcome

**File**: `app/instances.py`

**Intent**: On a `409` from `create_mariadb`, read the existing resource; identical means success without creation, different means a clear conflict.

**Contract**: `create_instance(client, req) -> tuple[InstanceResponse, bool]` (second element: `created`). Paths:
- create succeeds: `(response, True)`.
- `ApiException(status=409)`: `get_mariadb`; if `matches_request` then log at info level that an existing identical instance was returned and return `(response from existing CR, False)`; else log at info level the names of the differing fields and raise `HTTPException(409, detail=...)` naming the instance and saying an instance with that name already exists with a different configuration.
- follow-up `get_mariadb` raises `ApiException(status=404)`: re-raise the original `409` exception.
- any other `ApiException` from create or the read: propagate unchanged.

#### 3. Unit tests

**File**: `tests/test_instances.py`

**Intent**: Cover every path above by configuring the existing fake client, which already supports a configured `get_mariadb` result or exception (`tests/test_instances.py:74-78`).

**Contract**: replace `test_create_instance_propagates_conflict` with tests for: created path returns `True`; identical existing returns `False` and the existing status; differing replicas, storage size or tenant label raise `409`; read-after-conflict `404` re-raises the original `409`; non-409 create error propagates; `matches_request` on malformed shapes returns `False`.

### Success Criteria:

#### Automated Verification:

- Unit tests pass: `make test`
- Linting passes: `make lint`
- Every `create_instance` path (created, identical, different, vanished, other error) has a dedicated test

#### Manual Verification:

- Read `matches_request` and confirm it compares only API-set fields and cannot raise on malformed input
- With a cluster: confirm the live CR keeps `spec.storage.size` exactly as sent (no false mismatch from operator defaulting)

**Implementation Note**: After completing this phase and all automated verification passes, pause here for manual confirmation from the human before proceeding.

---

## Phase 2: Route contract, API tests, live proof and docs

### Overview

Expose the outcome as `201`/`200`, document it, and prove it end to end.

### Changes Required:

#### 1. Route

**File**: `app/routes/instances.py`

**Intent**: Return `201` when created and `200` when an identical instance already existed; document both.

**Contract**: `create` takes FastAPI's `Response` and sets `response.status_code = 200` when `created` is false. Decorator keeps `status_code=201` and adds `responses={200: {"description": ...}}` alongside `ERROR_RESPONSES`. Docstring describes retry semantics and the remaining `409` case.

#### 2. API tests

**File**: `tests/test_instances_api.py`

**Intent**: Lock the HTTP contract.

**Contract**: replace `test_create_duplicate_name_surfaces_structured_409` with: identical retry returns `200` with the instance body; differing spec returns structured `409` with `code == "conflict"`; no-token retry still `401` and touches nothing.

#### 3. Live round-trip

**File**: `tests/test_instances_live.py`

**Intent**: Prove against a real operator that a repeated identical POST returns `200` and leaves exactly one CR, and a differing POST returns `409`.

**Contract**: new test in the existing module (inherits the module-level skip when no cluster is reachable); cleans up its CR.

#### 4. README

**File**: `README.md`

**Intent**: Document retry semantics in the routes table and design guarantees; fix the create example, which sends `"storage"` while the field is `storage_size` (the unknown field is silently ignored today).

**Contract**: `POST /instances` row and "No orphans, no duplicates" guarantee mention `200` on identical retry; curl example uses `{"storage_size": "1Gi"}`.

### Success Criteria:

#### Automated Verification:

- All tests pass: `make test` (live test skips without a cluster)
- Linting passes: `make lint`
- `/openapi.json` lists both `200` and `201` for `POST /instances`

#### Manual Verification:

- With a cluster: POST twice with the same body gives `201` then `200`; `kubectl get mariadb -A` shows one CR
- With a cluster: POST with the same name and different `replicas` gives a structured `409`
- `/docs` shows the `200` response and the updated description

**Implementation Note**: After completing this phase and all automated verification passes, pause here for manual confirmation from the human before proceeding.

---

## Testing Strategy

### Unit Tests:

- `matches_request`: equal, each differing field, missing/`None` sections.
- `create_instance`: all five paths listed in Phase 1.

### Integration Tests:

- API layer with the fake client: `201`, `200` retry, `409` mismatch, `401`.
- Live: create, identical retry, differing retry, cleanup.

### Manual Testing Steps:

1. `make start`, POST the README example twice: `201`, then `200`.
2. POST the same name with `replicas: 2`: `409` with a readable message.
3. `kubectl get mariadb -A`: one CR in `tenant-acme`.

## Performance Considerations

The retry path adds one GET to the API server, only after a `409`. The first-create path is unchanged.

## Migration Notes

Behaviour change for callers: an identical retry now returns `200` instead of `409`. The only caller treats 2xx as success, so no coordinated rollout is needed.

## References

- Frame brief: `context/changes/idempotent-create/frame.md`
- Similar pattern: `app/k8s.py:96-100` (`ensure_namespace` treats its own conflict as success)

## Progress

> Convention: `- [ ]` pending, `- [x]` done. Append ` — <commit sha>` when a step lands. Do not rename step titles. See `references/progress-format.md`.

### Phase 1: Retry-safe create in the service layer

#### Automated

- [x] 1.1 Unit tests pass: `make test` — e1c2d09
- [x] 1.2 Linting passes: `make lint` — e1c2d09
- [x] 1.3 Every `create_instance` path (created, identical, different, vanished, other error) has a dedicated test — e1c2d09

#### Manual

- [x] 1.4 Read `matches_request` and confirm it compares only API-set fields and cannot raise on malformed input — e1c2d09
- [ ] 1.5 With a cluster: confirm the live CR keeps `spec.storage.size` exactly as sent (no false mismatch from operator defaulting)

### Phase 2: Route contract, API tests, live proof and docs

#### Automated

- [x] 2.1 All tests pass: `make test` (live test skips without a cluster) — 4d6f257
- [x] 2.2 Linting passes: `make lint` — 4d6f257
- [x] 2.3 `/openapi.json` lists both `200` and `201` for `POST /instances` — 4d6f257

#### Manual

- [ ] 2.4 With a cluster: POST twice with the same body gives `201` then `200`; `kubectl get mariadb -A` shows one CR
- [ ] 2.5 With a cluster: POST with the same name and different `replicas` gives a structured `409`
- [ ] 2.6 `/docs` shows the `200` response and the updated description
