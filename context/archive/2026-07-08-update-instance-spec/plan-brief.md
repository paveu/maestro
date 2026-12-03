# Update Instance Spec — Plan Brief

> Full plan: `context/changes/update-instance-spec/plan.md`

## What & Why

Add `PATCH /instances/{tenant_id}/{name}` so an authenticated caller can update a running instance's spec, applied to the underlying MariaDB Operator Custom Resource. This is slice S-04 — the final nice-to-have of the MariaDB Provisioning API — and it closes the last gap in the PRD's primary flow (update spec, FR-006).

## Starting Point

The instance API is a settled three-layer stack (routes → service → k8s client) with create/list/delete already shipped. `MariaDBClient` has create/list/get/delete primitives but **no patch/update method**, and there is no update-request schema. The central error contract already maps 404/409/422/operator-rejection, so the update path needs no error-handling work.

## Desired End State

A caller PATCHes a partial spec (`{"spec": {"replicas": 3}}`); the API applies a JSON merge-patch to the CR, returns 200 with the existing `InstanceResponse` (status read live), and the operator reconciles the new replica count. Storage changes and empty patches are rejected 422 before any cluster call; a missing instance is a structured 404; no token is 401.

## Key Decisions Made

| Decision            | Choice                                  | Why (1 sentence)                                                                          | Source |
| ------------------- | --------------------------------------- | ----------------------------------------------------------------------------------------- | ------ |
| HTTP verb           | PATCH, partial spec                     | Matches the declarative operator's merge-patch model; caller changes one field, not all.  | Plan   |
| Mutable fields      | `replicas` only (storage rejected 422)  | PVC resize/shrink isn't safely reconcilable; keeps the nice-to-have provably safe.        | Plan   |
| Response shape      | Existing `InstanceResponse`, unchanged  | Zero churn to the contract create/get/list already depend on.                             | Plan   |
| Empty/storage patch | Reject 422 before cluster call          | Fails fast, never issues a no-op or unsupported patch to the operator.                    | Plan   |
| Patch mechanics     | Merge-patch, no prior GET               | One cluster call, no `resourceVersion` juggling; 404 propagates for free.                 | Plan   |
| Phasing             | 3 phases (client+schema → service → route+live) | Matches the list-instances template (it also added a client primitive first).     | Plan   |

## Scope

**In scope:** PATCH route, `patch_mariadb` client primitive, `UpdateInstanceRequest` schema, replicas-only update, cluster-free unit + route tests, live round-trip, README + docstring updates.

**Out of scope:** PUT/full-replace verb, storage_size updates, echoing spec in the response, optimistic concurrency, error-contract changes, auth changes.

## Architecture / Approach

Mirror the existing CRUD layering. New `MariaDBClient.patch_mariadb(namespace, name, body)` wraps `patch_namespaced_custom_object` (dict body → `application/merge-patch+json`). New `update_instance` service fn validates tenant/name/spec, rejects empty-or-storage-only with 422, builds `{"spec": {"replicas": N}}`, applies the patch, returns `_to_response(...)`. A one-line PATCH route delegates to it, inheriting the router's auth gate and shared error responses.

## Phases at a Glance

| Phase                              | What it delivers                                   | Key risk                                             |
| ---------------------------------- | -------------------------------------------------- | ---------------------------------------------------- |
| 1. Client primitive & schema       | `patch_mariadb` + `UpdateInstanceRequest` + unit tests | Merge-patch content-type unproven until Phase 3   |
| 2. Service `update_instance`       | Validation + replicas-only patch body + unit tests | Empty/storage-only rejection logic must be airtight  |
| 3. Route, live round-trip & docs   | PATCH route + mocked tests + live proof + docs     | Operator may reject merge-patch content type (live)  |

**Prerequisites:** S-01 (done). Local kind cluster + MariaDB Operator (`make cluster-up`) for the Phase 3 live test only.
**Estimated effort:** ~1 session across 3 small commits, following the delete/list cadence.

## Open Risks & Assumptions

- **Merge-patch content type**: assumes the client's default `application/merge-patch+json` is accepted by the MariaDB Operator for a `spec` field change — proven only in the Phase 3 live round-trip; fallback is an explicit content type if the operator rejects it.
- **Replicas-only is acceptable for the slice**: storage growth via API is deliberately deferred (recreate instead) — an explicit MVP limit, documented in the README.

## Success Criteria (Summary)

- Caller can PATCH replicas and observe the operator reconcile the new count (live round-trip green).
- Storage-only, empty-spec, missing-instance, and no-token requests all return the correct structured status (422/422/404/401) — covered by cluster-free tests.
- Full suite + lint + format pass; `/docs`, README, and route docstring reflect the fifth endpoint.
