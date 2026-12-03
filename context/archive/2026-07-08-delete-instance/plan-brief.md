# Delete Instance (`DELETE /instances/{tenant_id}/{name}`) — Plan Brief

> Full plan: `context/changes/delete-instance/plan.md`

## What & Why

Add `DELETE /instances/{tenant_id}/{name}` (FR-005): an authenticated caller deletes an instance,
removing its `MariaDB` Custom Resource so the operator and Kubernetes GC reclaim the underlying
cluster resources. This completes the core lifecycle loop the PRD names as the primary success
criterion — create, observe Ready, and delete, "with the Kubernetes resources appearing and
disappearing to match."

## Starting Point

The API has POST, GET-one, GET-list on a single Bearer-gated router. Crucially, the delete client
primitive `MariaDBClient.delete_mariadb` already exists (`app/k8s.py:146-155`) and is used today as
test cleanup — so this slice mostly wires an existing capability into an authorized route. What's
missing is a service-layer `delete_instance` and the route itself.

## Desired End State

`DELETE /instances/{tenant_id}/{name}` returns **204 No Content** on success, a structured **404**
for a missing instance, **422** for an unsanitizable tenant id, and **401** (with
`WWW-Authenticate: Bearer`, client untouched) with no token. The tenant namespace is left in place.
A live test proves the CR is genuinely reclaimed by polling GET to 404 after the API delete.

## Key Decisions Made

| Decision                       | Choice                                   | Why (1 sentence)                                                                 |
| ------------------------------ | ---------------------------------------- | -------------------------------------------------------------------------------- |
| Success response               | 204 No Content                           | REST-conventional for delete; nothing meaningful to return once the resource is gone. |
| Missing-instance behavior      | Surface a structured 404                 | Consistent with GET; accurately reports the instance wasn't there, no swallow logic. |
| Cascade / propagation          | Default (operator + K8s GC)              | Matches roadmap Open Q#4 MVP decision; owner-references reclaim dependents, no new params. |
| Live-test proof depth          | Delete via API, poll GET → 404           | Proves the real path end-to-end and that the CR is reclaimed, without flaky PVC polling. |
| Cluster-free test coverage     | Full mirror of GET route (204/404/422/401) | Matches the coverage bar the other endpoints set.                              |
| Scope                          | Hard-delete only, all extras deferred    | FR-005 + roadmap; keeps the slice a thin mirror within the 1-week budget.        |

## Scope

**In scope:** service-layer `delete_instance`; the `DELETE` route (204 success); cluster-free
route + unit tests (204/404/422/401); live round-trip proof of CR reclamation.

**Out of scope:** namespace teardown (Open Q#5); soft-delete/confirmation/undo (Open Q#4); explicit
PVC/secret cleanup beyond operator GC; bulk/tenant-wide delete; any new client primitive or
propagation-policy parameter.

## Architecture / Approach

Thin route delegating to the service layer, mirroring the existing GET-one path.
`DELETE /instances/{tenant_id}/{name}` → `delete_instance(client, tenant_id, name)` →
`namespace_for_tenant` (422 on bad id) → `client.delete_mariadb(namespace, name)`. The router's
Bearer gate and shared error contract handle 401 and operator-error → structured-status mapping
automatically.

## Phases at a Glance

| Phase                              | What it delivers                                       | Key risk                                              |
| ---------------------------------- | ------------------------------------------------------ | ----------------------------------------------------- |
| 1. Service + unit test             | `delete_instance` + cluster-free unit coverage         | None material — near-copy of `get_instance`.          |
| 2. DELETE route + route tests      | 204 endpoint + 204/404/422/401 cluster-free coverage   | Getting the 204/empty-body wiring right in FastAPI.   |
| 3. Live round-trip proof           | API delete + GET→404 reclamation assertion             | Operator finalizer/GC leaving the CR (the no-orphans NFR). |

**Prerequisites:** S-01 (done). For the Phase 3 manual run: a local cluster with the MariaDB
Operator installed.
**Estimated effort:** ~1 session across 3 small phases; each is a thin mirror of existing code.

## Open Risks & Assumptions

- Assumes the MariaDB Operator sets owner-references (and/or finalizers) so deleting the CR
  cascades to pods/PVCs/secrets — the MVP's stated reliance; the live test proves CR reclamation
  but does not assert PVC/secret removal directly.
- A deleted tenant's now-empty namespace lingers by design (deferred).

## Success Criteria (Summary)

- A caller with a valid token can delete an instance and get 204; the CR disappears from the
  cluster to match.
- Deleting a missing instance returns a clear structured 404; a no-token request returns 401 and
  touches nothing.
- The live round-trip proves the CR is genuinely reclaimed (GET → 404) after an API delete.
