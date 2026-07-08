# MariaDB Instance Provisioning API

A small, authorized, audited HTTP API that provisions **MariaDB database instances inside a Kubernetes cluster** on demand — a clean API boundary *over* the [MariaDB Operator](https://github.com/mariadb-operator/mariadb-operator), so a platform control plane never touches raw manifests or runs `kubectl apply` by hand.

The API accepts a *desired state* (name, minimal spec, tenant) and materializes a real, reconciling `MariaDB` Custom Resource in the cluster. It reports each instance's status as the **live truth of the cluster's reconciliation** — never a stored guess. That "declarative wish → real reconciled resource" gap is the whole point; this is not empty CRUD over a database table.

> **Status: implemented / portfolio exercise.** The full instance CRUD, Bearer-token auth, live status reporting, per-tenant namespaces, and structured errors are built and tested (unit, API, and a live round-trip against a real cluster). This project runs entirely on a local Kubernetes cluster — there is no cloud deploy.

---

## What it does

A trusted internal caller (a platform's service panel) drives the full instance lifecycle:

| Method | Route | Purpose |
|---|---|---|
| `POST` | `/instances` | Create a MariaDB instance from a name + minimal spec + `tenant_id`; provisions a `MariaDB` CR in the tenant's namespace. |
| `GET` | `/instances/{tenant_id}/{name}` | Read a single instance's status, read **live** from operator/cluster reconciliation. |
| `GET` | `/instances` | List instances (live from the cluster), optionally filtered by `tenant_id`. |
| `PATCH` | `/instances/{tenant_id}/{name}` | Update an instance's spec (currently its replica count); applied as a merge-patch to the `MariaDB` CR. |
| `DELETE` | `/instances/{tenant_id}/{name}` | Remove the CR and its associated cluster resources. |

**The core loop that proves it works:** `POST /instances` → the operator reconciles → repeated `GET /instances/{tenant_id}/{name}` shows the status transition **Pending → Ready** as real Pods/StatefulSets/Services appear in the cluster → `DELETE` makes them disappear.

### Design guarantees

- **Auth required.** Every route is gated by a static Bearer token in the `Authorization` header. No valid token → `401`, and nothing is touched in the cluster.
- **No false "Ready".** The status the API reports never contradicts the real cluster state; a still-reconciling instance is never reported as Ready.
- **No orphans, no duplicates.** A failed or repeated create request leaves exactly one intended instance — or none. Failures surface as a structured error, never a silent partial resource.
- **Tenant isolation & attribution.** Each tenant's instances live in a tenant-derived Kubernetes namespace (created on first use); every instance is tagged with its `tenant_id` and lists are tenant-filterable.
- **Errors mapped, never leaked.** Raw Kubernetes API-server / operator errors are mapped to a single structured error contract, never passed through raw.

---

## Tech stack

- **[FastAPI](https://fastapi.tiangolo.com/)** — typed Pydantic schemas give explicit contracts at the boundary (structured errors, live-status mapping) and auto-generated OpenAPI docs.
- **[uv](https://docs.astral.sh/uv/)** — Python packaging & environment management.
- **Official [Kubernetes Python client](https://github.com/kubernetes-client/python)** — creates, reads, and deletes the operator's `MariaDB` Custom Resources.
- **Python 3.14+**

---

## Scope (MVP)

**In scope:** Bearer-token auth · instance CRUD via the operator · live status · per-tenant namespaces + attribution · structured errors.

**Out of scope:** no frontend/UI · no backups/DR/metrics · no per-token tenant binding (the sole caller is trusted) · no in-instance DB/user/grant management · no hardened ResourceQuota/NetworkPolicy isolation.

---

## Running locally

This project runs **entirely on your machine** — no cloud deploy. You need a local Kubernetes cluster with the MariaDB Operator installed once, then the API runs against it.

### Prerequisites

- [`uv`](https://docs.astral.sh/uv/getting-started/installation/)
- [`kind`](https://kind.sigs.k8s.io/) or [`k3d`](https://k3d.io/) — a local Kubernetes cluster
- [`kubectl`](https://kubernetes.io/docs/tasks/tools/) and [`helm`](https://helm.sh/docs/intro/install/)

### 1. Create a local cluster

```bash
kind create cluster --name mariadb-api
```

### 2. Install the MariaDB Operator (one-time infrastructure setup)

The operator is a controller you install **once** — the API does not create it. It watches for `MariaDB` Custom Resources and reconciles them into real workloads.

```bash
helm repo add mariadb-operator https://helm.mariadb.com/mariadb-operator
helm repo update
helm install mariadb-operator mariadb-operator/mariadb-operator \
  --namespace mariadb-operator --create-namespace
```

Verify the operator is running:

```bash
kubectl get pods -n mariadb-operator
```

### 3. Run the API

```bash
uv sync
uv run uvicorn app.main:app --reload
```

The API reads your local kubeconfig (`~/.kube/config`) to talk to the cluster. Interactive OpenAPI docs will be available at `http://localhost:8000/docs`.

### 4. Try the core flow

```bash
# Create an instance
curl -X POST http://localhost:8000/instances \
  -H "Authorization: Bearer <token>" \
  -H "Content-Type: application/json" \
  -d '{"name": "demo", "tenant_id": "acme", "spec": {"storage": "1Gi"}}'

# Watch it reconcile Pending -> Ready
curl http://localhost:8000/instances/acme/demo -H "Authorization: Bearer <token>"

# See the real cluster resources appear
kubectl get mariadb -A

# Tear it down
curl -X DELETE http://localhost:8000/instances/acme/demo -H "Authorization: Bearer <token>"
```

---

## Development

CI runs on GitHub Actions: **tests + lint on every pull request** (no deploy step — this is a local-only project). A green check signals a tested codebase without anything shipping live.

```bash
uv run pytest        # tests
uv run ruff check .  # lint
```

---

## Project layout

```
app/
  main.py           # FastAPI app + exception handlers
  auth.py           # Static Bearer-token dependency
  config.py         # Settings (token, kubeconfig)
  schemas.py        # Pydantic request/response contracts
  errors.py         # Structured error contract
  k8s.py            # Kubernetes client wrapper (MariaDB CR CRUD)
  instances.py      # Service layer (create/get/list/update/delete)
  routes/
    instances.py    # The five instance routes
tests/              # Unit, API, and live round-trip tests
```
