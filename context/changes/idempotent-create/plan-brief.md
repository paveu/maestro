# Retry-safe Instance Create - Plan Brief

> Full plan: `context/changes/idempotent-create/plan.md`
> Frame brief: `context/changes/idempotent-create/frame.md`

## What & Why

A create retried for an instance that already exists exactly as requested is answered as a conflict instead of a success. The panel retries after its own client timeout and treats the resulting `409` as a failure, although its first request did create the instance.

## Starting Point

`POST /instances` does a bare create and passes the API-server `409` through unchanged. The name is caller-chosen, so `(tenant_id, name)` already identifies the target; nothing compares an existing resource with the request.

## Desired End State

An identical retry returns `200 OK` with the live instance; the first create stays `201`; a different request on a taken name is a `409` that says why. Exactly one `MariaDB` resource exists either way, with no new storage.

## Key Decisions Made

| Decision | Choice | Why (1 sentence) | Source |
| --- | --- | --- | --- |
| Idempotency mechanism | Natural key `(tenant_id, name)`, no `Idempotency-Key` header | Client chooses the id and only one caller retries, so a separate key adds storage without benefit. | Frame |
| Retry status | `200 OK` | Honest (nothing was created by this call) and any 2xx is success for the panel. | Plan |
| "Identical" means | Labels, replicas, storage size (not the constant rootEmptyPassword) | Lets retries through while ignoring fields the operator adds or may rewrite. | Plan + plan review |
| Observability | Info log on returned-existing and refused-conflict (with differing fields) | Makes retry frequency and false mismatches visible. | Plan review |
| Vanished between 409 and read | Re-raise original `409` | Never recreate an instance someone just deleted. | Plan |
| Timeout-to-504 mapping | Out of scope, follow-up | The panel sees silence, not a 5xx; keeps the change small. | Plan |

## Scope

**In scope:** service-layer match + create outcome, `201`/`200` route contract, unit/API/live tests, README (retry semantics + `storage_size` example fix).

**Out of scope:** `Idempotency-Key`, timeout mapping, overall create deadline, update/delete/list changes.

## Architecture / Approach

Route -> `create_instance` -> `create_mariadb`; on `409` the service reads the existing CR once and runs a pure `matches_request(existing, desired)`. The service returns `(response, created)`; the route sets `200` when `created` is false. Concurrency relies on Kubernetes name uniqueness.

## Phases at a Glance

| Phase | What it delivers | Key risk |
| --- | --- | --- |
| 1. Service layer | `matches_request`, `(response, created)` outcome, unit tests | Comparing a field the operator rewrites, causing false `409`s |
| 2. Route, tests, docs | `200`/`201` contract, API + live tests, README | Live check needs a cluster (not on this machine) |

**Prerequisites:** none for Phase 1; a kind cluster with the MariaDB Operator (kind, kubectl, helm installed) for the live manual checks.
**Estimated effort:** ~1 session, 2 phases.

## Open Risks & Assumptions

- Assumes the API server stores `spec.storage.size` as sent (no quantity normalisation on this CRD); the live test is the check.
- Not reproduced on a live cluster yet.

## Success Criteria (Summary)

- Same POST twice: `201`, then `200`, one CR.
- Same name, different spec: structured `409` with a clear message.
