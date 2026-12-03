# Provision an Instance and Observe Live Ready — Plan Brief

> Full plan: `context/changes/provision-and-observe-instance/plan.md`

## What & Why

Build the first user-facing slice of the API — the north star: an authenticated caller `POST /instances` (name + minimal spec + tenant_id), the API provisions a `MariaDB` Custom Resource into the tenant's Kubernetes namespace, and `GET /instances/{tenant_id}/{name}` reports status read **live** from operator reconciliation until it reaches `Ready`. This is the loop that proves the product is real: a declarative wish becomes a reconciling cluster resource whose status is the cluster's live truth, never a stored guess.

## Starting Point

The app is scaffolded with three done foundations: a `MariaDBClient` with create/get/delete primitives (`app/k8s.py`), an enforced static Bearer gate (`app/auth.py`), and a complete structured error contract (`app/errors.py`) that already passes 404/409/422/400 through and hides raw Kubernetes detail. There are no instance routes, schemas, or tenant-namespace logic yet — only `/healthz` and two temporary probes (`/auth-check`, `/error-check`) that this slice retires.

## Desired End State

A caller can create an instance and watch it reach `Ready` through the API, with the `MariaDB` CR appearing in a tenant-derived namespace (`tenant-<sanitized>`), labeled with its tenant. A `Ready` response means the operator genuinely reports `Ready=True`; anything else is `Pending`/`Error`/`Unknown`. A repeated create returns `409`, never a duplicate or orphan. Every failure is a structured error.

## Key Decisions Made

| Decision | Choice | Why (1 sentence) | Source |
| --- | --- | --- | --- |
| Instance addressing | Composite `{tenant_id}/{name}` path | The id fully locates the CR (namespace + name) with no stored mapping or cross-namespace search. | Plan |
| Namespace naming | Prefixed + DNS-1123-sanitized (`tenant-<id>`) | Guarantees a valid, legible, collision-resistant namespace even for messy tenant ids. | Plan |
| Status mapping | Ready / Pending / Error / Unknown | Fail-safe: only a proven `Ready=True` reads as Ready, honoring the "no false Ready" NFR. | Plan |
| Create spec | Fixed minimal fields (storage size, replicas) | Typed, validated CRs with safe dev defaults; no operator-internal passthrough. | Plan |
| Duplicate create | 409 Conflict on existing name | Leans on K8s name-uniqueness — exactly one instance or none, no extra state. | Plan |
| Tenant attribution | Kubernetes label on the CR | Native selector mechanism; S-02's tenant-filtered list becomes a label query. | Plan |
| Testing | Both tiers (cluster-free mocked + live e2e) | CI stays green everywhere while the real condition→status mapping is genuinely proven. | Plan |
| Probes | Remove both now | Real routes exercise auth + operator-error mapping; probes honored their "remove when real routes land" contract. | Plan |

## Scope

**In scope:** `POST /instances`, `GET /instances/{tenant_id}/{name}`, tenant-namespace ensure + label, condition→status mapping, typed schemas, probe removal, cluster-free + live tests.

**Out of scope:** list (S-02), delete (S-03), update (S-04); auth-based tenant binding; namespace teardown; soft-delete/PVC cleanup; arbitrary spec passthrough; status caching.

## Architecture / Approach

A thin domain/service layer sits between declarative routes and the raw client. `app/schemas.py` defines typed request/response models and the status enum; `app/instances.py` owns tenant→namespace/label derivation, the CR body builder, the `status_from_cr` mapping, and create/get orchestration (client injected for testability); `app/k8s.py` gains an idempotent `ensure_namespace`; a gated `APIRouter` exposes the two routes and lets exceptions flow to the existing error contract. Routes → service → client, with all K8s-shaping logic unit-testable without a cluster.

## Phases at a Glance

| Phase | What it delivers | Key risk |
| --- | --- | --- |
| 1. Domain & service | Schemas, namespace/label derivation, CR builder, status mapping, `ensure_namespace` + unit tests | The condition→status heuristic (Error vs Pending) — mitigated by erring toward non-Ready |
| 2. Routes, wiring & probe removal | Two gated routes, app wiring, probes removed, mocked-client route tests | Losing auth/error coverage when probes are deleted — mitigated by re-pointing those tests |
| 3. Live e2e proof | `POST → GET-until-Ready → cleanup` against a real operator | Mapping fixtures not matching what the real operator emits — this phase is exactly the check |

**Prerequisites:** F-01, F-02, F-03 (all done); a local kind cluster with the MariaDB Operator (`make cluster-up`) for the live phase.
**Estimated effort:** ~2–3 sessions across 3 phases; Phases 1–2 are cluster-free, Phase 3 needs the cluster.

## Open Risks & Assumptions

- The exact operator condition shapes for a *failed* instance are confirmed only in Phase 3; until then the mapping deliberately errs toward non-Ready, so the worst case is a failure showing as `Pending`/`Unknown`, never a false `Ready`.
- Sanitizing distinct tenant_ids could collapse two to one namespace — mitigated by validating tenant_id format on input and rejecting ids that can't form a valid label.
- `tenant_id` is trusted from the request body (no auth binding) — an accepted MVP shortcut per the PRD.

## Success Criteria (Summary)

- A caller with a valid token can `POST /instances` and watch `GET` transition `Pending → Ready`, with the CR appearing in the tenant namespace.
- No token → structured 401, nothing touched; a repeated create → 409, no duplicate/orphan; a bad spec/operator rejection → structured error, no raw K8s leak.
- `Ready` is reported only when the operator genuinely reports `Ready=True`.
