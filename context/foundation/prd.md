---
project: "MariaDB Instance Provisioning API"
version: 1
status: draft
created: 2026-07-08
context_type: greenfield
product_type: api
target_scale:
  users: small
  qps: low
  data_volume: small
timeline_budget:
  mvp_weeks: 1
  hard_deadline: null
  after_hours_only: true
---

# MariaDB Instance Provisioning API

## Vision & Problem Statement

A platform/backend engineer at a PaaS provider needs a fresh MariaDB database instance running inside Kubernetes on demand. Today that means hand-writing MariaDB Operator manifests and running `kubectl apply` for every instance — manual, error-prone, un-audited, unauthorized, and impossible to expose as self-service. There is no clean API boundary between "the platform wants a database" and "raw Kubernetes objects exist".

The value is not a thin `kubectl` wrapper. It is a stable, authorized, audited API boundary over the MariaDB Operator so the platform never touches raw manifests directly. Provisioning becomes a governed capability the central service panel can call programmatically, with tenant attribution and lifecycle control — the exact seam a PaaS control plane needs.

## User & Persona

**Primary persona — Platform backend / service panel (trusted service caller).** The API is called *by* the platform's central service panel on behalf of a tenant, not by customers directly. The caller is a trusted internal service acting for a specific customer, which makes tenant attribution / isolation a first-class concern even in this small slice. The moment they reach for it: a provisioning flow (or an operator action in the panel) needs a MariaDB instance created, inspected, or torn down inside the cluster.

**Multi-tenancy posture (MVP).** Two of the three tenancy layers are addressed:
- *Resource isolation* — each tenant's instances live in a tenant-derived Kubernetes namespace (see FR-008), so tenant workloads are separated at the cluster level. **In scope.**
- *Data attribution* — every instance carries a `tenant_id` and lists are tenant-filterable. **In scope.**
- *Auth-based tenant binding* — the token is not bound to a tenant, so the trusted panel can still target any tenant. **Deferred** (Open Questions #2) — acceptable because the sole caller is trusted.

## Success Criteria

Primary MVP flow (the loop that proves the product works):

1. Caller `POST /instances` with a name + minimal spec + auth token.
2. API validates and creates a MariaDB Custom Resource in the Kubernetes cluster via the operator.
3. Caller `GET /instances/{id}` and sees status transition (e.g. Pending → Ready) as the operator reconciles.
4. Caller `GET /instances` (list), `PUT/PATCH /instances/{id}` (update spec), `DELETE /instances/{id}` (removes the CR and its cluster resources).

### Primary
- A caller with a valid token can create a MariaDB instance via the API, observe it reach a Ready status reflecting the actual operator/cluster state, and delete it — with the Kubernetes resources appearing and disappearing to match.

### Secondary
- Update of an existing instance's spec is supported (nice-to-have; operator-side updates can be non-trivial, so this is not required for the flow to count as working).

### Guardrails
- No request without a valid token can create, read, mutate, or delete an instance.
- API-reported instance status never contradicts the real cluster state (no false "Ready").
- A failed provision (bad spec, operator rejects) surfaces as a clear API error, not a silent partial resource left in the cluster.

## User Stories

### US-01: Panel provisions a MariaDB instance for a tenant

- **Given** an authenticated caller (the service panel) with a valid Bearer token
- **When** they POST an instance name, a minimal spec, and a tenant identifier
- **Then** the API creates a MariaDB Operator Custom Resource and returns the instance with an initial status, and subsequent GETs reflect the real operator reconciliation until the instance is Ready

#### Acceptance Criteria
- A request without a valid token is rejected (401) and creates nothing in the cluster.
- The instance is provisioned into the tenant's dedicated namespace (created on first use), tagged with the tenant identifier, and appears in a tenant-filtered list.
- Two different tenants' instances land in different namespaces and never share cluster resources.
- Reported status is derived from live cluster state, never a cached guess.
- An invalid spec or operator rejection returns a structured error and leaves no orphaned resource.

## Functional Requirements

### Authentication
- FR-001: Caller can authenticate to the API by presenting a valid Bearer token. Priority: must-have
  > Socrates: Counter-argument considered: "a single static token without rotation or scopes is naive security." Resolution: kept as a conscious MVP shortcut — a static service token is acceptable for a service-to-service MVP slice; rotation/scopes (and mTLS) noted as the production path in Open Questions.

### Instance lifecycle
- FR-002: Caller can create a MariaDB instance from a name, a minimal spec, and a tenant identifier, which provisions a MariaDB Operator Custom Resource inside that tenant's dedicated Kubernetes namespace. Priority: must-have
  > Socrates: Counter-argument considered: "accepting tenant_id in the body lets the caller impersonate any tenant; in a real platform tenant identity derives from the authenticated identity." Resolution: kept as a conscious MVP shortcut — the caller is a trusted internal panel, so tenant-in-body is acceptable now; deriving tenant from identity is the production path (Open Questions).
- FR-003: Caller can retrieve a single instance's current status, read live from the operator/cluster reconciliation state. Priority: must-have
  > Socrates: Counter-argument considered: "live reads on every GET can be slower / load the API-server versus a cache." Resolution: kept — eliminating state drift matters more than read latency at MVP scale; operator condition → simple status mapping to be defined.
- FR-004: Caller can list instances (read live from the cluster), optionally filtered by tenant identifier. Priority: must-have
  > Socrates: Counter-argument considered: "filtering by tenant_id without enforcing it in auth is illusory isolation — the caller still sees everyone." Resolution: kept — attribution + filter demonstrates multi-tenant thinking; true per-tenant enforcement is explicitly a non-goal for MVP and a production path (Open Questions).
- FR-005: Caller can delete an instance, removing its Custom Resource and associated cluster resources. Priority: must-have
  > Socrates: Counter-argument considered: "DELETE that drops the CR and DB data without confirmation or soft-delete is dangerous on a real platform." Resolution: kept as a conscious MVP shortcut — hard delete is fine for the slice; confirmation/soft-delete and reliance on operator garbage-collection of PVCs/secrets noted for production.
- FR-006: Caller can update an existing instance's spec. Priority: nice-to-have
  > Socrates: Counter-argument considered: "changing a running instance's spec can trigger a restart/migration and doubles validation complexity." Resolution: kept as nice-to-have, explicitly outside the core MVP flow — classification is correct.

### Tenant isolation
- FR-008: When an instance is created for a tenant, the API ensures a tenant-dedicated Kubernetes namespace exists (creating it if absent) and provisions the instance's resources within it, so one tenant's instances are isolated at the cluster level from another's. Priority: must-have

### Errors
- FR-007: Caller receives a clear, structured error when a request is unauthorized, invalid, or rejected by the operator. Priority: must-have
  > Socrates: Counter-argument considered: "proxying raw API-server/operator errors to the client can leak internal K8s detail." Resolution: kept and strengthened — errors are mapped to a single structured error contract, never passed through raw.

## Non-Functional Requirements

- The status the API reports for any instance never contradicts the real state of that instance in the cluster — a "Ready" response means the instance is genuinely reconciled and reachable as such, and a still-reconciling instance is never reported as Ready.
- A request that fails, or the same create request issued more than once, leaves no orphaned and no duplicated instance resources in the cluster — the observable outcome matches exactly one intended instance per distinct request, or none.

## Business Logic

**One-sentence rule.** Given a declarative instance request, the API materializes and maintains a corresponding MariaDB instance in Kubernetes and reports each instance's status as the live truth of the cluster's reconciliation — never as a stored guess.

This is why the product is not empty CRUD: it does not store records the user could keep in a spreadsheet. The input is a desired state (name, minimal spec, tenant); the output is a real, reconciling resource in a live cluster plus a faithful status derived from that cluster. The caller encounters the rule as the gap between "I asked for an instance" and "the instance is actually Ready" — a gap the API tracks by reading live truth rather than echoing what it was told. A failed or repeated request must not leave orphaned or duplicated resources behind.

## Access Control

**Auth mechanism.** Bearer token / API key presented in the `Authorization` header. This is the "basic authorization" from the original brief, made precise: a static credential suited to a service-to-service call from the platform panel.

**Role model.** Flat — a single authenticated caller (the service panel) has full CRUD access to instance operations. There is no admin/member/guest separation in the MVP. Any request to a mutating or instance route without a valid token is rejected (401). Read routes are gated too.

**Tenant note.** Tenant *isolation* via auth (per-token tenant scoping) is out of MVP scope, but tenant *attribution* — tagging each provisioned instance with a tenant identifier supplied by the caller — is in scope (FR-002/004), revisited in Business Logic / Non-Goals.

## Non-Goals

- **No frontend / UI.** The deliverable is the API only. The platform service panel is the *caller*, not part of this deliverable — no web interface is built.
- **No backups / disaster recovery / metrics.** Instance backups, DR, and monitoring are out of scope for the provisioning slice.
- **No auth-based tenant binding.** Per-token tenant scoping / enforced per-tenant visibility is deferred (Open Questions #2) — the sole caller is trusted, so tenant attribution + filtering is sufficient for MVP.
- **No in-instance database management.** Managing databases, users, or grants *inside* a provisioned MariaDB instance is out of scope — the slice provisions and manages the instance, not its internal objects.
- **No hardened resource-consumption isolation.** ResourceQuota / NetworkPolicy per namespace for true resource-consumption isolation is not built in the MVP (may surface downstream — Open Questions #5).

## Open Questions

1. **Production auth hardening** — static Bearer token is an MVP shortcut. Production path: token rotation + scopes, or mTLS for in-cluster service-to-service. Owner: user / platform team.
2. **Tenant identity source** — MVP takes `tenant_id` from the request body (trusted caller). Production: derive tenant from the authenticated identity and enforce per-tenant visibility. Owner: user / platform team.
3. **Operator condition → status mapping** — define how MariaDB Operator CR conditions map to the API's simple status (e.g. Pending / Ready / Error). Owner: user; resolve during implementation.
4. **Deletion safety** — MVP does hard delete. Production may need confirmation / soft-delete and explicit handling of PVC/secret cleanup. Owner: user / platform team.
5. **Tenant namespace lifecycle** — MVP creates a tenant namespace on first instance; does it get torn down when the tenant's last instance is deleted, or left in place? Also: ResourceQuota / NetworkPolicy per namespace for true resource-consumption isolation. Owner: user; resolve during impl.
