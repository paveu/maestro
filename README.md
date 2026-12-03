# MariaDB Instance Provisioning API

A small, authorized, audited HTTP API that provisions **MariaDB database instances inside a Kubernetes cluster** on demand — a clean API boundary *over* the [MariaDB Operator](https://github.com/mariadb-operator/mariadb-operator), so a platform control plane never touches raw manifests or runs `kubectl apply` by hand.

The API accepts a *desired state* (name, minimal spec, tenant) and materializes a real, reconciling `MariaDB` Custom Resource in the cluster. It reports each instance's status as the **live truth of the cluster's reconciliation** — never a stored guess. That "declarative wish → real reconciled resource" gap is the whole point; this is not empty CRUD over a database table.

---

## What it does

A trusted internal caller (a platform's service panel) drives the full instance lifecycle:

| Method | Route | Purpose |
|---|---|---|
| `POST` | `/instances` | Create a MariaDB instance from a name + minimal spec + `tenant_id`; provisions a `MariaDB` CR in the tenant's namespace. Safe to retry: `201` when created, `200` when an identical instance already exists. |
| `GET` | `/instances/{tenant_id}/{name}` | Read a single instance's status, read **live** from operator/cluster reconciliation. |
| `GET` | `/instances` | List instances (live from the cluster), optionally filtered by `tenant_id`. |
| `PATCH` | `/instances/{tenant_id}/{name}` | Update an instance's spec (currently its replica count); applied as a merge-patch to the `MariaDB` CR. |
| `DELETE` | `/instances/{tenant_id}/{name}` | Remove the CR and its associated cluster resources. |

**The core loop that proves it works:** `POST /instances` → the operator reconciles → repeated `GET /instances/{tenant_id}/{name}` shows the status transition **Pending → Ready** as real Pods/StatefulSets/Services appear in the cluster → `DELETE` makes them disappear.

### Design guarantees

- **Auth required.** Every route is gated by a static Bearer token in the `Authorization` header. No valid token → `401`, and nothing is touched in the cluster.
- **No false "Ready".** The status the API reports never contradicts the real cluster state; a still-reconciling instance is never reported as Ready.
- **No orphans, no duplicates.** A failed or repeated create request leaves exactly one intended instance — or none. Failures surface as a structured error, never a silent partial resource.
- **Retry-safe create.** Repeating a create (for example after a client-side timeout) returns the existing instance with `200` instead of failing. The `(tenant_id, name)` pair is the idempotency key: only a request for a *different* configuration (replicas or storage size, or a same-named resource this API did not create) under a taken name is refused with a `409` that names the differing fields. An instance that is still being deleted is also a `409`: retry once it is gone.
- **Tenant isolation & attribution.** Each tenant's instances live in a tenant-derived Kubernetes namespace (created on first use); every instance is tagged with its `tenant_id` and lists are tenant-filterable.
- **Errors mapped, never leaked.** Raw Kubernetes API-server / operator errors are mapped to a single structured error contract, never passed through raw. Invalid input is always a `422`, even when no cluster is configured; a missing or broken cluster configuration is a `503` with code `cluster_unavailable`.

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

This project runs **entirely on your machine** — no cloud deploy. The whole workflow is driven by the `Makefile`; run `make help` to list every target.

The two lifecycles are kept separate on purpose: the **local Kubernetes cluster** is slow to build (image pulls take minutes), so you bring it up once and leave it running, while the **API container** starts and stops in seconds against it.

### Prerequisites

- [`kind`](https://kind.sigs.k8s.io/) — the local Kubernetes cluster
- [`kubectl`](https://kubernetes.io/docs/tasks/tools/) and [`helm`](https://helm.sh/docs/intro/install/) — to install and inspect the operator
- [Docker Compose](https://docs.docker.com/compose/) — runs the API container (uses host networking, so **Linux only**)
- [`uv`](https://docs.astral.sh/uv/getting-started/installation/) — only needed to run tests/lint on the host

### 1. Bring up the cluster + MariaDB Operator (one-time, slow)

```bash
make cluster-up
```

This creates the `mariadb-api` kind cluster and installs the MariaDB Operator (CRDs first, then the operator) into the `mariadb-operator` namespace. It's idempotent — re-running skips the create if the cluster already exists. The operator is a controller you install **once**; the API never creates it, it just materializes `MariaDB` Custom Resources that the operator reconciles into real workloads.

Verify it's healthy:

```bash
make cluster-status   # operator pods + any MariaDB instances in the cluster
```

### 2. Start the API

```bash
make start
```

This builds and starts the API container against your local cluster (it mounts `~/.kube` read-only to reach the kind API server). Once up:

- API → <http://localhost:18800>
- Docs → <http://localhost:18800/docs>
- Health → <http://localhost:18800/healthz>

Check `GET /healthz` — a healthy setup returns `{"status": "ok", "cluster_reachable": true}`. `status` is always `ok` (the process is alive); `cluster_reachable` is a live probe of whether the app can talk to your cluster.

> **Auth token.** Protected routes are gated by a static Bearer token read from `MARIADB_API_TOKEN`, and the gate **fails closed** — with no token configured, every protected route returns `401` (only `/healthz` and `/docs` stay open). Before `make start`, copy the template and set a token:
>
> ```bash
> cp .env.example .env
> python3 -c "import secrets; print('MARIADB_API_TOKEN=' + secrets.token_urlsafe(32))" > .env
> ```
>
> `.env` is gitignored; `docker-compose.local.yml` loads it via `env_file`, so `make start` picks the token up automatically. Pass that same token as `Authorization: Bearer <token>` on the instance routes.

> **`cluster_reachable: false` on rootless Docker.** `~/.kube/config` is mode `600` (owner-only). Under [rootless Docker](https://docs.docker.com/engine/security/rootless/) your host UID maps to *in-container root*, so `docker-compose.local.yml` runs the container as `user: "0:0"` (with `KUBECONFIG` pointed at the mounted path) to read it — this is not privileged, it's your unprivileged host user. If you still see `cluster_reachable: false`, confirm the cluster is up (`make cluster-status`) and that the kubeconfig is readable inside the container (`make logs` will show the underlying error, e.g. a `PermissionError` on the config file).

Everyday container commands:

```bash
make logs      # follow the API logs
make restart   # stop + start
make stop      # stop and remove the container
```

### 3. Try the core flow

```bash
# Create an instance
curl -X POST http://localhost:18800/instances \
  -H "Authorization: Bearer <token>" \
  -H "Content-Type: application/json" \
  -d '{"name": "demo", "tenant_id": "acme", "spec": {"storage_size": "1Gi"}}'

# Send the same request again: 200 with the same instance, still exactly one in the cluster

# Watch it reconcile Pending -> Ready
curl http://localhost:18800/instances/acme/demo -H "Authorization: Bearer <token>"

# See the real cluster resources appear
make cluster-status

# Tear it down
curl -X DELETE http://localhost:18800/instances/acme/demo -H "Authorization: Bearer <token>"
```

### 4. Tear down the cluster (when you're done)

```bash
make cluster-down   # deletes the kind cluster and everything in it
```

---

## Development

CI runs on GitHub Actions: **tests + lint on every pull request** (no deploy step — this is a local-only project). A green check signals a tested codebase without anything shipping live.

```bash
make sync   # install/refresh the environment from pyproject.toml
make test   # run the pytest suite (the live round-trip skips without a cluster)
make lint   # lint with ruff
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
