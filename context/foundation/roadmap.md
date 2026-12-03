---
project: "MariaDB Instance Provisioning API"
version: 1
status: draft
created: 2026-07-08
updated: 2026-07-08
prd_version: 1
main_goal: speed
top_blocker: time
---

# Roadmap: MariaDB Instance Provisioning API

> Derived from `context/foundation/prd.md` (v1) + auto-researched codebase baseline.
> Edit-in-place; archive when superseded.
> Slices below are listed in dependency order. The "At a glance" table is the index.

## Vision recap

A platform/service-panel caller needs a fresh MariaDB instance running in Kubernetes on demand, without hand-writing operator manifests and running `kubectl apply`. This API is the stable, authorized, audited boundary over the MariaDB Operator: a caller declares a desired instance (name, minimal spec, tenant) and the API materializes and maintains the real Custom Resource in the cluster. Its defining rule — the thing that makes it not empty CRUD — is that reported status is the cluster's *live truth* (read fresh from operator reconciliation), never a stored guess, and a failed or repeated request leaves no orphaned or duplicated resources behind.

## North star

**S-01: a caller provisions an instance and watches it reach a live Ready status** — this is the smallest end-to-end slice whose success proves the core product hypothesis, so it is placed as early as its Prerequisites allow because everything else only matters if this works.

> "North star" here means: the one flow that, if it works, demonstrates the product is real. For this API that flow is authenticated create → operator provisions a Custom Resource in the tenant's namespace → GET reflects the live reconciliation until Ready. It proves both the Kubernetes/operator integration *and* the "status is live truth, never a stored guess" business rule in a single loop. Full lifecycle (list, delete, update) extends this loop; the caller picked create-and-observe-Ready as the validation milestone.

## At a glance

| ID   | Change ID                     | Outcome (user can …)                                                     | Prerequisites    | PRD refs                        | Status   |
| ---- | ----------------------------- | ------------------------------------------------------------------------ | ---------------- | ------------------------------- | -------- |
| F-01 | operator-connectivity-scaffold | (foundation) app boots and performs a verified CR round-trip vs operator | —                | —                               | done     |
| F-02 | static-bearer-auth            | (foundation) requests without a valid Bearer token are rejected 401      | F-01             | FR-001                          | done     |
| F-03 | structured-error-contract     | (foundation) all failures return one structured error shape, never raw   | F-01             | FR-007                          | done     |
| S-01 | provision-and-observe-instance | provision an instance into a tenant namespace and observe it reach Ready | F-01, F-02, F-03 | US-01, FR-002, FR-003, FR-008, FR-001, FR-007 | done |
| S-02 | list-instances                | list instances live from the cluster, filtered by tenant                 | S-01, F-02       | FR-004                          | done |
| S-03 | delete-instance               | delete an instance, removing its CR and cluster resources                | S-01             | FR-005                          | done |
| S-04 | update-instance-spec          | update an existing instance's spec                                       | S-01             | FR-006                          | done |

## Streams

Navigation aid — groups items that share a Prerequisites chain. Canonical ordering still lives in the dependency graph below; this table is the proposed reading order across parallel tracks.

| Stream | Theme                          | Chain                                        | Note                                                                          |
| ------ | ------------------------------ | -------------------------------------------- | ----------------------------------------------------------------------------- |
| A      | Operator integration & lifecycle | `F-01` → `S-01` → `S-02` / `S-03` / `S-04`  | The core loop; north star `S-01` sits here. Speed bias runs this chain first. |
| B      | API boundary (auth + errors)   | `F-02`, `F-03`                               | Thin cross-cutting contracts; both join Stream A at `S-01`, which first exercises them. |

## Baseline

What's already in place in the codebase as of `2026-07-08` (auto-researched + user-confirmed).
Foundations below assume these are present and do NOT re-scaffold them.

- **Frontend:** absent — none by design; PRD Non-Goals states "API only, no web interface".
- **Backend / API:** partial — `fastapi>=0.139.0` and `uvicorn>=0.50.2` declared in `pyproject.toml:9-10`, but only a `main.py` hello-world stub exists; no app object, routes, or handlers.
- **Data:** absent — no DB/ORM/migrations, and none intended: Kubernetes Custom Resources are the source of truth (PRD Business Logic).
- **Auth:** absent — no Bearer-token verification and no auth dependency anywhere.
- **Deploy / infra:** absent — no Dockerfile, no `.github/workflows`, no k8s/kind/Helm manifests. Target per `tech-stack.md`: local kind/k3d cluster with the MariaDB Operator Helm-installed once, run via uvicorn/Docker (no cloud deploy).
- **Observability:** absent — no logging config, error tracking, or metrics; `main.py` uses a bare `print`.

## Foundations

### F-01: Operator connectivity scaffold

- **Outcome:** (foundation) the FastAPI app boots and, using a configured Kubernetes client, performs a verified Custom Resource round-trip (apply + read-back) against the MariaDB Operator in a local cluster — proving the integration seam works before any user-facing route is built.
- **Change ID:** operator-connectivity-scaffold
- **PRD refs:** — (enabler for FR-002/003/004/005/008; no FR of its own)
- **Unlocks:** S-01 (and transitively S-02/S-03/S-04); reduces the operator-integration unknown (Open Question #3's implementation surface) — the single biggest time risk in the build.
- **Prerequisites:** local kind/k3d cluster reachable via kubeconfig with the MariaDB Operator installed via Helm (dev-environment setup, done as part of this foundation).
- **Parallel with:** —
- **Blockers:** —
- **Unknowns:** —
- **Risk:** Sequenced first because the whole product hinges on this seam and it carries the most integration risk against a 1-week budget; a broken client/operator connection here would invalidate every downstream slice, so proving a raw CR round-trip early de-risks all of them.
- **Status:** done

### F-02: Static Bearer auth

- **Outcome:** (foundation) a FastAPI auth dependency verifies a static Bearer token on every instance route; requests without a valid token are rejected with 401 and reach no cluster operation.
- **Change ID:** static-bearer-auth
- **PRD refs:** FR-001
- **Unlocks:** every S-NN slice (all routes are gated); the US-01 acceptance criterion "a request without a valid token is rejected (401) and creates nothing".
- **Prerequisites:** F-01
- **Parallel with:** F-03
- **Blockers:** —
- **Unknowns:** —
- **Risk:** Kept deliberately minimal — a single static service token, matching the PRD's conscious MVP shortcut (no rotation/scopes). Sequenced before slices so gating is enforced from the first user-facing route rather than retrofitted; production hardening is Open Roadmap Question #1.
- **Status:** done

### F-03: Structured error contract

- **Outcome:** (foundation) a single structured error response shape and the exception handlers that map validation failures, auth rejections, and operator/API-server errors onto it — raw Kubernetes internals are never leaked to the caller.
- **Change ID:** structured-error-contract
- **PRD refs:** FR-007
- **Unlocks:** the guardrail "a failed provision surfaces as a clear API error, not a silent partial resource"; the error path of every S-NN slice, which plugs into this contract.
- **Prerequisites:** F-01
- **Parallel with:** F-02
- **Blockers:** —
- **Unknowns:** —
- **Risk:** A thin contract, not a layer — it defines the error shape and handlers, and each slice supplies its own error cases. Sequenced before slices so no slice invents its own ad-hoc error format; the "never raw" mapping is load-bearing for the audited-boundary value proposition even on a speed build.
- **Status:** done

## Slices

### S-01: Provision an instance and observe live Ready

- **Outcome:** an authenticated caller can POST a name, minimal spec, and tenant identifier; the API ensures the tenant's namespace exists, creates the MariaDB Operator Custom Resource in it, and returns the instance with an initial status — and subsequent GETs reflect the live operator reconciliation until the instance reaches Ready.
- **Change ID:** provision-and-observe-instance
- **PRD refs:** US-01, FR-002, FR-003, FR-008, FR-001, FR-007
- **Prerequisites:** F-01, F-02, F-03
- **Parallel with:** —
- **Blockers:** —
- **Unknowns:**
  - Operator condition → API status mapping: how MariaDB Operator CR conditions map to the API's simple status (Pending / Ready / Error). Owner: user. Block: no (resolved during implementation of this slice; PRD Open Question #3).
  - Tenant namespace lifecycle on create: MVP creates the namespace on first instance and leaves it in place. Owner: user. Block: no (MVP behavior is decided; teardown deferred — PRD Open Question #5).
- **Risk:** This is the north star and the highest-value slice; the main hazard is the operator-condition→status mapping producing a false "Ready" (violates the core NFR). Sequenced immediately after foundations so the live-truth rule and no-orphans-on-failure guarantee are validated before any secondary lifecycle work.
- **Status:** done

### S-02: List instances, filtered by tenant

- **Outcome:** an authenticated caller can list instances read live from the cluster, optionally filtered by tenant identifier, seeing only the attribution-tagged instances that match.
- **Change ID:** list-instances
- **PRD refs:** FR-004
- **Prerequisites:** S-01, F-02
- **Parallel with:** S-03, S-04
- **Blockers:** —
- **Unknowns:**
  - Tenant filtering is attribution-based, not auth-enforced — the trusted caller can still list across tenants. Owner: user. Block: no (explicit MVP scope; enforcement is PRD Open Question #2).
- **Risk:** Depends on the instance read/serialization machinery from S-01, so sequenced after it. Filtering is by `tenant_id` attribution only; presenting it as isolation would overstate the MVP, so the response and docs must frame it as attribution.
- **Status:** done

### S-03: Delete an instance

- **Outcome:** an authenticated caller can delete an instance, removing its Custom Resource and associated cluster resources; the resources disappear from the cluster to match.
- **Change ID:** delete-instance
- **PRD refs:** FR-005
- **Prerequisites:** S-01
- **Parallel with:** S-02, S-04
- **Blockers:** —
- **Unknowns:**
  - Deletion safety: MVP does a hard delete and relies on operator garbage-collection of PVCs/secrets; no confirmation or soft-delete. Owner: user. Block: no (MVP hard-delete is decided; PRD Open Question #4).
- **Risk:** Independent of list/update, so parallel with them. Main hazard is orphaned PVCs/secrets if the operator's cascade-delete assumptions are wrong — verify the CR deletion actually reclaims dependent resources rather than leaving them behind (NFR: no orphans).
- **Status:** done

### S-04: Update an instance's spec

- **Outcome:** an authenticated caller can update an existing instance's spec, with the operator reconciling the change.
- **Change ID:** update-instance-spec
- **PRD refs:** FR-006
- **Prerequisites:** S-01
- **Parallel with:** S-02, S-03
- **Blockers:** —
- **Unknowns:**
  - Which spec fields are safely mutable in-place vs. which trigger an operator-side restart/migration. Owner: user. Block: no (resolved during implementation; scope can be narrowed to safe fields).
- **Risk:** The only nice-to-have and explicitly outside the core MVP flow (Success Criteria: not required for the flow to count as working). Given the 1-week/after-hours budget, this is the first slice to cut under time pressure — sequenced last and safe to defer to Parked if the must-have path consumes the budget.
- **Status:** done

## Backlog Handoff

| Roadmap ID | Change ID                      | Suggested issue title                                          | Ready for `/core-plan` | Notes |
| ---------- | ------------------------------ | -------------------------------------------------------------- | --------------------- | ----- |
| F-01       | operator-connectivity-scaffold | Scaffold FastAPI app + verified MariaDB Operator CR round-trip | yes                   | Run `/core-plan operator-connectivity-scaffold`; unlocks the north star |
| F-02       | static-bearer-auth             | Add static Bearer-token auth dependency (401 on missing/invalid) | no                  | Needs F-01 app skeleton first |
| F-03       | structured-error-contract      | Define structured error contract + exception handlers          | no                    | Needs F-01 app skeleton first |
| S-01       | provision-and-observe-instance | Provision an instance into a tenant namespace and observe live Ready | no              | North star; needs F-01, F-02, F-03 |
| S-02       | list-instances                 | List instances live, filtered by tenant                        | no                    | Needs S-01 |
| S-03       | delete-instance                | Delete an instance (CR + cluster resources)                    | no                    | Needs S-01; parallel with S-02/S-04 |
| S-04       | update-instance-spec           | Update an existing instance's spec                             | no                    | Nice-to-have; needs S-01; first cut candidate under time pressure |

## Open Roadmap Questions

1. **Production auth hardening** — static Bearer token is an MVP shortcut. Production path: token rotation + scopes, or mTLS for in-cluster service-to-service. Owner: user / platform team. Block: roadmap-wide (production path; does not block any MVP slice).
2. **Tenant identity source** — MVP takes `tenant_id` from the request body (trusted caller). Production: derive tenant from the authenticated identity and enforce per-tenant visibility. Owner: user / platform team. Block: roadmap-wide (affects F-02, S-02 framing; not an MVP planning blocker).

(Per-slice unknowns — operator condition→status mapping, namespace lifecycle, deletion safety, updatable fields — stay in their slices above.)

## Parked

- **Frontend / UI** — Why parked: PRD Non-Goals; the deliverable is the API only, the service panel is the caller not part of this build.
- **Backups / disaster recovery / metrics** — Why parked: PRD Non-Goals; out of scope for the provisioning slice.
- **Auth-based tenant binding (per-token tenant scoping / enforced per-tenant visibility)** — Why parked: PRD Non-Goals; sole caller is trusted, so attribution + filtering suffices for MVP (Open Question #2).
- **In-instance database management (databases, users, grants inside a provisioned instance)** — Why parked: PRD Non-Goals; the slice manages the instance, not its internal objects.
- **Hardened resource-consumption isolation (ResourceQuota / NetworkPolicy per namespace)** — Why parked: PRD Non-Goals; not built in MVP (Open Question #5).
- **Namespace teardown when a tenant's last instance is deleted** — Why parked: MVP leaves the namespace in place; teardown deferred (Open Question #5).
- **S-04 update-instance-spec (if budget runs out)** — Why parked (conditional): nice-to-have, explicitly outside the core MVP flow; under the speed goal + time blocker it is the first slice to drop. Kept as a slice for now but flagged as the natural cut.

## Done

- **F-01: (foundation) the FastAPI app boots and, using a configured Kubernetes client, performs a verified Custom Resource round-trip (apply + read-back) against the MariaDB Operator in a local cluster — proving the integration seam works before any user-facing route is built.** — Archived 2026-07-08 → `context/archive/2026-07-08-operator-connectivity-scaffold/`. Lesson: —.
- **F-02: (foundation) a FastAPI auth dependency verifies a static Bearer token on every instance route; requests without a valid token are rejected with 401 and reach no cluster operation.** — Archived 2026-07-08 → `context/archive/2026-07-08-static-bearer-auth/`. Lesson: —.
- **F-03: (foundation) a single structured error response shape and the exception handlers that map validation failures, auth rejections, and operator/API-server errors onto it — raw Kubernetes internals are never leaked to the caller.** — Archived 2026-07-08 → `context/archive/2026-07-08-structured-error-contract/`. Lesson: —.
- **S-01: an authenticated caller can POST a name, minimal spec, and tenant identifier; the API ensures the tenant's namespace exists, creates the MariaDB Operator Custom Resource in it, and returns the instance with an initial status — and subsequent GETs reflect the live operator reconciliation until the instance reaches Ready.** — Archived 2026-07-08 → `context/archive/2026-07-08-provision-and-observe-instance/`. Lesson: —.
- **S-02: an authenticated caller can list instances read live from the cluster, optionally filtered by tenant identifier, seeing only the attribution-tagged instances that match.** — Archived 2026-07-08 → `context/archive/2026-07-08-list-instances/`. Lesson: —.
- **S-03: an authenticated caller can delete an instance, removing its Custom Resource and associated cluster resources; the resources disappear from the cluster to match.** — Archived 2026-07-08 → `context/archive/2026-07-08-delete-instance/`. Lesson: —.
- **S-04: an authenticated caller can update an existing instance's spec, with the operator reconciling the change.** — Archived 2026-07-08 → `context/archive/2026-07-08-update-instance-spec/`. Lesson: —.
