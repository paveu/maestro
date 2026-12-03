# List Instances (`GET /instances`) — Plan Brief

> Full plan: `context/changes/list-instances/plan.md`

## What & Why

Add `GET /instances` (FR-004): let an authenticated caller list instances read **live from the
cluster**, optionally filtered by `tenant_id`. This completes the instance read surface — the
provision slice deliberately deferred it but stamped the tenant label at create time so this
listing could select on it.

## Starting Point

Two routes exist on a Bearer-gated router (`POST /instances`, `GET /instances/{tenant_id}/{name}`).
Every created `MariaDB` CR is already stamped with `managed-by=maestro` and a `maestro/tenant`
label, and the service layer already has reusable helpers to map a CR to a status
(`status_from_cr`) and to a response (`_to_response`). Missing: a list primitive on the client and
an envelope response schema.

## Desired End State

`GET /instances` returns `{"instances": [...]}` — every maestro-managed instance across all tenant
namespaces, each with a live-derived status, sorted by `(tenant_id, name)`. `?tenant_id=acme`
narrows via a label selector; an unknown/empty tenant returns an empty list (200); an
unsanitizable `tenant_id` returns a structured 422; no token returns a structured 401.

## Key Decisions Made

| Decision            | Choice                                              | Why (1 sentence)                                                            | Source |
| ------------------- | --------------------------------------------------- | --------------------------------------------------------------------------- | ------ |
| List mechanism      | One cluster-wide `list_cluster_custom_object` + label selector | Single API call; managed-by label scopes to our resources, tenant label filters | Plan   |
| Empty/unknown tenant | Empty list, 200 (never 404)                        | List semantics: "no matches" is empty, not an error; no tenant registry exists | Plan   |
| Response shape      | Envelope `{"instances": [...]}`                     | Room to add count/pagination later without a breaking change                | Plan   |
| Listed identity     | Derived from CR labels/metadata (`maestro/tenant`, `metadata.name/namespace`) | Cluster is the single source of truth; uniform for filtered + unfiltered    | Plan   |
| Filter validation   | Reuse `tenant_label_value` → 422 on invalid         | One rule for a valid tenant id across all three endpoints; selector uses the stamped label value | Plan   |
| Ordering            | Sort by `(tenant, name)`                            | K8s list order isn't guaranteed; deterministic output for callers and tests | Plan   |

## Scope

**In scope:** `GET /instances`; optional `tenant_id` filter via label selector; client
`list_mariadb` primitive; `InstanceListResponse` envelope; sorted output; full route + service
tests; live round-trip list assertion.

**Out of scope:** pagination/limits; per-token tenant enforcement (cross-tenant visibility is
intentional for MVP); raw-tenant round-tripping via annotations; namespace-existence checks;
changes to create/get behavior.

## Architecture / Approach

Same layering as the existing endpoints: a thin route reads the optional `tenant_id` query param
and delegates to a new `list_instances(client, tenant_id=None)` service function. The service
builds a label selector (`managed-by=maestro`, plus the tenant label when filtered), calls the new
`MariaDBClient.list_mariadb(label_selector)`, maps each CR through the existing
`status_from_cr`/response helpers, and returns the list sorted by `(tenant, name)`. Auth and error
mapping are inherited from the router and the app-wide error contract.

## Phases at a Glance

| Phase                          | What it delivers                                              | Key risk                                              |
| ------------------------------ | ------------------------------------------------------------ | ----------------------------------------------------- |
| 1. Client primitive & schema   | `list_mariadb` on the client; `InstanceListResponse` model   | Wrong `list_cluster_custom_object` arg/response shape |
| 2. Service layer               | `list_instances` (selector, mapping, sort) + unit tests      | Selector/label mismatch → filter returns nothing      |
| 3. Route wiring & E2E tests    | `GET /instances` route; route tests; live-list assertion     | `GET`/`POST` coexisting at `""`; live test flakiness  |

**Prerequisites:** provision-and-observe slice is merged (labels stamped at create); for the live
test, a local `kind`/`k3d` cluster with the MariaDB Operator and `MARIADB_API_TOKEN` set.
**Estimated effort:** ~1 session across 3 small phases.

## Open Risks & Assumptions

- Assumes the `maestro/tenant` label is present on every managed CR (it is, stamped at create) —
  the mapping falls back to an empty `tenant_id` if a label is ever missing.
- The reported `tenant_id` is the sanitized label value, which may differ from the caller's
  original raw POST input — accepted as consistent MVP behavior.
- The label selector `managed-by=maestro` is the sole guard against surfacing foreign namespaces'
  resources in the cluster-wide list.

## Success Criteria (Summary)

- A caller can list all managed instances, and filter to one tenant, with statuses read live.
- An unknown tenant returns an empty list (not an error); an invalid `tenant_id` returns 422; no
  token returns 401.
- The live round-trip proves a freshly created instance appears in a filtered list against a real
  cluster.
