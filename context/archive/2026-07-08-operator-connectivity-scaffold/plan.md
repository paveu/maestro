# Operator Connectivity Scaffold Implementation Plan

## Overview

Stand up the real FastAPI application skeleton (`app.main:app`) with a settings module and a thin Kubernetes client wrapper, then **prove the integration seam** — that the app can talk to a local Kubernetes cluster and drive the MariaDB Operator — with a live-cluster pytest round-trip that creates a `MariaDB` Custom Resource, polls it to `Ready`, and deletes it. Lint (ruff) and a PR-only GitHub Actions workflow are wired so a green check means "tested" (with cluster-dependent tests skipping when no operator is reachable).

This is **F-01** in the roadmap: a foundation enabler with **no functional requirement of its own**. It exists to retire the single largest integration unknown against a 1-week budget — a broken client/operator connection here would invalidate every downstream slice (S-01…S-04). It is sequenced before auth (F-02), the error contract (F-03), and any user-facing route (S-01).

## Current State Analysis

The repository is a bare scaffold produced by `uv init` + `uv add fastapi uvicorn`:

- **`main.py`** at the repo root is a hello-world stub. AGENTS.md is explicit: *"The real entrypoint is `app.main:app` (planned). The scaffold stub `main.py` at the root is not it — do not build on it."*
- **`pyproject.toml`** declares only `fastapi>=0.139.0` and `uvicorn>=0.50.2`, Python `>=3.14`, managed with `uv`. **No `kubernetes` client, no `pydantic-settings`, no dev/test dependencies.**
- **No `app/` package, no `tests/` directory, no config module, no CI workflow, no lint config.** README and AGENTS.md describe these as _(planned)_.
- **README.md § Running locally** already documents the developer-machine prerequisites: `kind`/`k3d`, `kubectl`, `helm`, and the one-time `helm install mariadb-operator …` step. This plan does **not** re-document that; it depends on it.

### Key Discoveries

- **Entrypoint is fixed by convention** — `app.main:app`, runnable via `uv run uvicorn app.main:app --reload` (AGENTS.md:13, README.md:89). The root `main.py` must be removed so nobody builds on it.
- **Structure is dictated by AGENTS.md** — `app/` holds "routes, schemas, and the Kubernetes client wrapper"; `tests/` holds the suite (AGENTS.md:17-18). This plan follows that layout rather than inventing one.
- **Testing philosophy is set** — *"Prefer testing against a real local cluster over mocking the operator away"* (AGENTS.md:33). The round-trip test targets a live cluster and **skips** (does not fail) when none is present.
- **The CR contract is confirmed** (Context7 / MariaDB Operator docs): `apiVersion: k8s.mariadb.com/v1alpha1`, `kind: MariaDB`, group `k8s.mariadb.com`, version `v1alpha1`, plural `mariadbs`. A standalone dev instance is `replicas: 1`, `storage.size: 1Gi`. Root password: the operator **generates a random one if `rootPasswordSecretKeyRef` is omitted**, or `spec.rootEmptyPassword: true` is accepted for dev/test.
- **Readiness signal is confirmed** — `status.conditions[]` contains an entry with `type: Ready`, `status: "True"`, `reason: StatefulSetReady`. F-01 checks this **raw condition directly**; the condition→API-status *mapping* (Pending/Ready/Error) is S-01's job (PRD Open Q#3), not this scaffold's.
- **Python client path is confirmed** — `kubernetes.config.load_kube_config()` locally (reads `~/.kube/config`); `CustomObjectsApi.create_namespaced_custom_object(group, version, namespace, plural, body)` and `get_namespaced_custom_object(...)` / `delete_namespaced_custom_object(...)`. Errors raise `kubernetes.client.rest.ApiException`.
- **CI has no cluster** — GitHub Actions runs "tests + lint on pull requests only … no deploy step" (tech-stack.md:37-39, README.md:117). The live round-trip therefore cannot run in CI and must be gated to skip.

## Desired End State

After this plan:

1. `uv run uvicorn app.main:app --reload` boots a FastAPI app; `GET /healthz` returns app liveness plus a cluster-reachability indicator, and the app appears at `/docs`.
2. `app/k8s.py` exposes a client wrapper that loads cluster config (in-cluster → kubeconfig fallback) and offers `create_mariadb` / `get_mariadb` / `delete_mariadb` over the `k8s.mariadb.com/v1alpha1` `mariadbs` GVK.
3. Against a local cluster with the MariaDB Operator installed, `uv run pytest` runs a round-trip test that creates a `MariaDB` CR, polls it to `Ready`, and deletes it — proving the seam. Without a reachable cluster/operator, that test **skips**, and the rest of the suite passes.
4. `uv run ruff check .` passes; a GitHub Actions workflow runs `uv sync` + ruff + pytest on PRs, and is green because cluster-dependent tests skip in CI.
5. The root `main.py` stub is gone.

## What We're NOT Doing

- **No auth / Bearer token / 401 gating** — that is F-02 (`static-bearer-auth`). A `token` placeholder may live in settings for later, but nothing is gated in F-01. `/healthz` is intentionally ungated.
- **No structured error contract / exception handlers** — that is F-03 (`structured-error-contract`). F-01 may surface a raw `ApiException` in the test; the mapping layer is not built here.
- **No user-facing `/instances` routes** — those are S-01+. The only route in F-01 is the liveness `/healthz`.
- **No tenant namespace ensure/creation logic (FR-008)** and **no condition→API status mapping (Open Q#3)** — both belong to S-01. F-01 uses a **single fixed namespace** and checks the **raw** `Ready` condition.
- **No list / update / full CRUD wrapper** — the wrapper is deliberately thin (create/get/delete only). List (S-02), delete-as-a-feature (S-03), and update (S-04) own their own surface.
- **No ephemeral cluster in CI** — CI runs lint + unit/skipped tests only; spinning up kind + the operator in Actions is out of scope (contradicts the local-only decision).
- **No production config, Dockerfile, or cloud deploy** — local-only per tech-stack.md.

> **Addendum (2026-07-08):** A `Dockerfile`, `docker-compose.local.yml`, and `Makefile` were added as **local developer tooling** (commit `ccca3c9`) and are accepted scope. They run the app in a container against a *local* kind/k3d cluster (host-network compose, read-only kubeconfig mount) plus provide kind lifecycle + operator-install helpers — no registry push, no cloud deploy. This narrows the "no Dockerfile" non-goal to "no *production*/deploy Dockerfile"; the local-only intent is preserved.

## Implementation Approach

Build inside-out in four phases so each is independently verifiable: first a runnable app skeleton with settings and a liveness route (Phase 1), then the client wrapper that is the reusable seam (Phase 2), then the live round-trip test that actually proves the seam works end-to-end (Phase 3), and finally lint + CI wiring so the work is guarded on every PR (Phase 4). Dependencies are added with `uv add` (never hand-editing `pyproject.toml`, per AGENTS.md:24). The live round-trip test uses a pytest skip guard keyed on cluster/operator reachability so the suite is green both locally-with-cluster and in CI-without.

## Critical Implementation Details

- **The CR must actually reconcile, not just be accepted.** A `MariaDB` body with only `storage.size` is accepted by the API server but the round-trip proves nothing unless the operator drives it to `Ready`. Include `replicas: 1` and either omit `rootPasswordSecretKeyRef` (operator generates a random password) or set `spec.rootEmptyPassword: true` for the dev instance, so a real StatefulSet comes up and the `Ready`/`StatefulSetReady` condition genuinely flips to `"True"`.
- **Reaching `Ready` pulls an image and starts a StatefulSet — it is slow.** The poll loop needs a generous timeout (minutes, not seconds) and a sane interval; a too-short timeout will make a working seam look broken. The test must always attempt cleanup (delete the CR) even if the poll times out, so a failed run leaves no orphan (mirrors the product's no-orphans NFR).
- **Skip-guard must distinguish "no cluster" from "seam broken."** The test skips only when the cluster is unreachable or the MariaDB CRD/operator is absent (so CI stays green); once a cluster+operator is present, a failure to reach `Ready` is a real failure, not a skip.

## Phase 1: App skeleton & settings

### Overview

Create the `app/` package, the real `app.main:app` entrypoint with a `/healthz` liveness route, and a `pydantic-settings` configuration module. Add the `kubernetes` and `pydantic-settings` runtime dependencies. Remove the root `main.py` stub.

### Changes Required

#### 1. Runtime dependencies

**File**: `pyproject.toml` (via `uv add`)

**Intent**: Add the official Kubernetes client and settings library the app needs. Use `uv add kubernetes pydantic-settings` — do not hand-edit deps (AGENTS.md:24).

**Contract**: `pyproject.toml [project.dependencies]` gains `kubernetes` and `pydantic-settings`; `uv.lock` updates. FastAPI/uvicorn already present.

#### 2. App package + entrypoint

**File**: `app/__init__.py`, `app/main.py`

**Intent**: Establish the `app.main:app` entrypoint AGENTS.md mandates. `app/main.py` constructs the FastAPI instance and registers the `/healthz` route.

**Contract**: `app/main.py` exposes a module-level `app = FastAPI(...)`. `GET /healthz` returns app liveness plus a cluster-reachability indicator (derived from the Phase 2 wrapper's config-load / lightweight ping; until Phase 2 lands, a static liveness payload is acceptable and gets enriched in Phase 2). Runnable via `uv run uvicorn app.main:app --reload`.

#### 3. Settings module

**File**: `app/config.py`

**Intent**: Centralize configuration so downstream slices don't re-invent config reading. A `pydantic-settings` `Settings` model holds: the fixed target namespace for F-01's round-trip, an optional kubeconfig path/context override, and a `token` placeholder field reserved for F-02 (unused in F-01).

**Contract**: `Settings(BaseSettings)` with env-overridable fields (e.g. `MARIADB_API_` prefix) and a cached accessor (`get_settings()`). Fields include `namespace: str` (default e.g. `mariadb-scaffold`), optional kubeconfig override, and `token: str | None` (placeholder). No auth logic.

#### 4. Remove the stub

**File**: `main.py` (delete)

**Intent**: Delete the root hello-world stub so nothing is built on it (AGENTS.md:13).

**Contract**: Repo root no longer contains `main.py`; the only app entrypoint is `app.main:app`.

### Success Criteria

#### Automated Verification

- Dependencies resolve: `uv sync` exits 0 and `kubernetes` + `pydantic-settings` appear in `uv.lock`.
- App imports cleanly: `uv run python -c "from app.main import app"` exits 0.
- App boots: `uv run uvicorn app.main:app` starts without error (then stop it).
- `/healthz` responds 200 with a liveness payload (via `uv run pytest tests/test_health.py` or a curl smoke check).
- Root stub is gone: `test ! -f main.py`.

#### Manual Verification

- `uv run uvicorn app.main:app --reload` serves interactive docs at `http://localhost:8000/docs`.
- `GET /healthz` returns a sensible payload in the browser / via curl.

**Implementation Note**: After completing this phase and all automated verification passes, pause here for manual confirmation from the human that the manual testing was successful before proceeding to the next phase.

---

## Phase 2: Kubernetes client wrapper (the seam)

### Overview

Create `app/k8s.py`: a cluster-config loader with in-cluster → kubeconfig fallback, and a thin wrapper over `CustomObjectsApi` exposing `create_mariadb` / `get_mariadb` / `delete_mariadb`, hard-coding the MariaDB Operator GVK. Wire `/healthz`'s cluster-reachability indicator to this loader.

### Changes Required

#### 1. Config loader

**File**: `app/k8s.py`

**Intent**: Load Kubernetes client config in a way that works locally today and in-cluster later without code changes — try `load_incluster_config()`, fall back to `load_kube_config()` (honoring the optional override from `Settings`).

**Contract**: A function returning a configured `CustomObjectsApi` (or an object holding it). Standard idiom: attempt in-cluster, except `ConfigException` → kubeconfig. The in-cluster branch is not exercised until deployment.

#### 2. MariaDB CR wrapper

**File**: `app/k8s.py`

**Intent**: Provide the reusable seam every downstream slice builds on — thin primitives over the operator's CR, with the GVK encapsulated in one place.

**Contract**: A small class/module exposing:
- `create_mariadb(namespace, body) -> dict`
- `get_mariadb(namespace, name) -> dict`
- `delete_mariadb(namespace, name) -> None`

hard-coding `group="k8s.mariadb.com"`, `version="v1alpha1"`, `plural="mariadbs"`. Methods delegate to `create_namespaced_custom_object` / `get_namespaced_custom_object` / `delete_namespaced_custom_object`. `ApiException` propagates raw (F-03 will map it later); no error translation here.

#### 3. Health check enrichment

**File**: `app/main.py`

**Intent**: Make `/healthz` report cluster reachability using the loader, so there's an always-on connectivity signal alongside the pytest round-trip.

**Contract**: `/healthz` payload gains a cluster-reachability field derived from a cheap operation (successful config load / lightweight API call). Unreachable cluster → indicator reflects that; the endpoint itself still returns 200 (it reports liveness, not readiness).

### Success Criteria

#### Automated Verification

- Module imports cleanly: `uv run python -c "import app.k8s"` exits 0.
- Config-load fallback works without a cluster (unit test: in-cluster raises → kubeconfig path attempted; assert no crash on load, or that reachability is reported false).
- Lint passes: `uv run ruff check app/k8s.py`.

#### Manual Verification

- With a running local cluster, `GET /healthz` reports the cluster as reachable.
- With the cluster stopped/unreachable, `/healthz` still returns 200 and reports it unreachable (no crash).

**Implementation Note**: After completing this phase and all automated verification passes, pause here for manual confirmation from the human that the manual testing was successful before proceeding to the next phase.

---

## Phase 3: Live-cluster round-trip test (proof of seam)

### Overview

Add the `tests/` suite and the round-trip test that is the whole point of this foundation: create a minimal `MariaDB` CR, poll it to `Ready`, then delete it — against a real local cluster with the operator installed. The test skips when no cluster/operator is reachable so CI stays green.

### Changes Required

#### 1. Test dependencies & config

**File**: `pyproject.toml` (via `uv add --dev`), `tests/__init__.py`, optional `tests/conftest.py`

**Intent**: Add pytest (and `httpx`/`fastapi.testclient` support if used for `/healthz` tests) as dev dependencies; set up shared fixtures.

**Contract**: `uv add --dev pytest` (plus test-client deps as needed). `[tool.pytest.ini_options]` (or equivalent) configured. A fixture/helper detects cluster+operator availability for the skip guard.

#### 2. Round-trip test

**File**: `tests/test_operator_roundtrip.py`

**Intent**: Prove apply + read-back + reconcile-to-Ready + delete against the live operator, using the Phase 2 wrapper.

**Contract**: The test:
- Builds a minimal `MariaDB` body — `apiVersion: k8s.mariadb.com/v1alpha1`, `kind: MariaDB`, `spec.storage.size: 1Gi`, `spec.replicas: 1`, and a dev root-password approach (omit `rootPasswordSecretKeyRef` for operator-generated, or `spec.rootEmptyPassword: true`) — in `Settings.namespace`.
- Creates it via `create_mariadb`, polls `get_mariadb` until `status.conditions[]` has `type=Ready, status="True"` within a generous timeout (minutes), then asserts Ready.
- Always deletes the CR in teardown (even on timeout/failure) so no orphan remains.
- Is decorated with a **skip guard**: skips when the cluster is unreachable or the `mariadbs` CRD/operator is absent; a reachable-cluster failure-to-Ready is a real failure.

**Contract note (skip guard idiom)**:
```python
# skip only when the seam can't be exercised at all — not when it's broken
pytestmark = pytest.mark.skipif(
    not operator_available(),  # cluster reachable AND mariadbs CRD present
    reason="no reachable cluster with MariaDB Operator; skipping live round-trip",
)
```

#### 3. Health-route test (optional, fast)

**File**: `tests/test_health.py`

**Intent**: A cluster-independent test that `/healthz` returns 200, so the suite has a non-skipped test in CI.

**Contract**: Uses FastAPI test client; asserts 200 and liveness payload shape. Runs everywhere (no cluster needed).

### Success Criteria

#### Automated Verification

- Suite runs green locally-with-operator: `uv run pytest` → round-trip test passes (reaches Ready, deletes cleanly).
- Suite runs green without a cluster: `uv run pytest` → round-trip test **skips**, `/healthz` test passes, exit 0.
- No orphan after the test: `kubectl get mariadb -n <namespace>` shows the test CR is gone (verified in teardown; spot-check manually).

#### Manual Verification

- During a local run, `kubectl get mariadb -A` shows the CR appear, reconcile (pods/StatefulSet come up), then disappear after the test.
- Timing out the poll (e.g. operator stopped mid-run) still deletes the CR — no orphan left behind.

**Implementation Note**: After completing this phase and all automated verification passes, pause here for manual confirmation from the human that the manual testing was successful before proceeding to the next phase.

---

## Phase 4: Lint & CI wiring

### Overview

Configure ruff and add a PR-only GitHub Actions workflow running `uv sync` + ruff + pytest, with cluster-dependent tests skipping so the check is green without a cluster.

### Changes Required

#### 1. Ruff configuration

**File**: `pyproject.toml` (via `uv add --dev ruff` + config)

**Intent**: Add ruff as a dev dependency and configure it for the project so `uv run ruff check .` is the lint command AGENTS.md/README promise.

**Contract**: `ruff` in dev deps; `[tool.ruff]` config (target Python version, sensible defaults). `uv run ruff check .` exits 0 on the codebase.

#### 2. GitHub Actions workflow

**File**: `.github/workflows/ci.yml`

**Intent**: Run lint + tests on pull requests only (no deploy), so a green check signals a tested codebase per tech-stack.md.

**Contract**: Workflow triggered `on: pull_request`. Steps: checkout, install `uv`, `uv sync`, `uv run ruff check .`, `uv run pytest`. No cluster provisioning — the round-trip test skips via its guard, so the job passes. No deploy step.

### Success Criteria

#### Automated Verification

- Lint passes: `uv run ruff check .` exits 0.
- Full suite passes without a cluster (as CI runs it): `uv run pytest` exits 0 with the round-trip test skipped.
- Workflow file is valid YAML and triggers on `pull_request` (inspect / `yamllint` if available).

#### Manual Verification

- Opening a PR shows the CI check running lint + tests and going green.
- The CI log shows the round-trip test reported as skipped (not failed) with its skip reason.

**Implementation Note**: After completing this phase and all automated verification passes, pause here for manual confirmation from the human that the manual testing was successful.

---

## Testing Strategy

### Unit Tests

- `/healthz` returns 200 with the expected liveness payload (cluster-independent — always runs).
- Config-load fallback: in-cluster load failure falls back to kubeconfig without crashing; unreachable cluster is reported, not raised through `/healthz`.

### Integration Tests

- The live round-trip: create `MariaDB` CR → poll to `Ready` → delete, against a real local cluster + operator. Skips when no operator is reachable; a real failure when one is.

### Manual Testing Steps

1. Start a local cluster and install the operator (README § Running locally).
2. `uv run uvicorn app.main:app --reload`; hit `/docs` and `/healthz` (reachable = true).
3. `uv run pytest`; in another terminal watch `kubectl get mariadb -A` show the CR appear, reconcile, and disappear.
4. Stop the operator, re-run pytest; confirm the round-trip test **skips** and the suite still exits 0.
5. `uv run ruff check .` passes.

## Performance Considerations

Reaching `Ready` involves pulling the MariaDB image and starting a StatefulSet — expect minutes on a cold local cluster. The poll timeout must accommodate this; this is test-time only and has no bearing on runtime API performance (there is no user-facing API surface in F-01 beyond `/healthz`).

## Migration Notes

Greenfield foundation — no data or existing behavior to migrate. The only removal is the root `main.py` stub, which nothing depends on (AGENTS.md forbids building on it).

## References

- Roadmap F-01: `context/foundation/roadmap.md:63-74`
- PRD (enabler for FR-002/003/004/005/008): `context/foundation/prd.md`
- Repo conventions & hard rules: `AGENTS.md`
- Local setup (cluster + operator): `README.md:52-92`
- Kubernetes Python client `CustomObjectsApi`: https://github.com/kubernetes-client/python/blob/master/kubernetes/docs/CustomObjectsApi.md
- MariaDB CR (standalone dev instance, storage, status conditions): https://github.com/mariadb-operator/mariadb-operator/blob/main/docs/standalone.md

## Progress

> Convention: `- [ ]` pending, `- [x]` done. Append ` — <commit sha>` when a step lands. Do not rename step titles. See `references/progress-format.md`.

### Phase 1: App skeleton & settings

#### Automated

- [x] 1.1 Dependencies resolve: `uv sync` exits 0 and `kubernetes` + `pydantic-settings` in `uv.lock` — 2688731
- [x] 1.2 App imports cleanly: `uv run python -c "from app.main import app"` exits 0 — 2688731
- [x] 1.3 App boots: `uv run uvicorn app.main:app` starts without error — 2688731
- [x] 1.4 `/healthz` responds 200 with a liveness payload — 2688731
- [x] 1.5 Root stub is gone: `test ! -f main.py` — 2688731

#### Manual

- [x] 1.6 Interactive docs served at `http://localhost:8000/docs` — 2688731
- [x] 1.7 `GET /healthz` returns a sensible payload via browser/curl — 2688731

### Phase 2: Kubernetes client wrapper (the seam)

#### Automated

- [x] 2.1 Module imports cleanly: `uv run python -c "import app.k8s"` exits 0 — bdbffce
- [x] 2.2 Config-load fallback works without a cluster (unit test) — bdbffce
- [x] 2.3 Lint passes: `uv run ruff check app/k8s.py` — bdbffce

#### Manual

- [x] 2.4 With a running local cluster, `/healthz` reports cluster reachable — bdbffce
- [x] 2.5 With cluster unreachable, `/healthz` returns 200 and reports unreachable (no crash) — bdbffce

### Phase 3: Live-cluster round-trip test (proof of seam)

#### Automated

- [x] 3.1 Suite green locally-with-operator: round-trip test reaches Ready and deletes cleanly — aa431f8
- [x] 3.2 Suite green without a cluster: round-trip test skips, `/healthz` test passes, exit 0 — aa431f8
- [x] 3.3 No orphan after the test: test CR is gone from the namespace — aa431f8

#### Manual

- [x] 3.4 `kubectl get mariadb -A` shows CR appear, reconcile, then disappear during the run — aa431f8
- [x] 3.5 Poll timeout (operator stopped mid-run) still deletes the CR — no orphan — aa431f8

### Phase 4: Lint & CI wiring

#### Automated

- [x] 4.1 Lint passes: `uv run ruff check .` exits 0 — 189140d
- [x] 4.2 Full suite passes without a cluster: `uv run pytest` exits 0 with round-trip skipped — 189140d
- [x] 4.3 Workflow is valid YAML and triggers on `pull_request` — 189140d

#### Manual

- [x] 4.4 Opening a PR shows the CI check running lint + tests and going green — 6ea4f5f
- [x] 4.5 CI log shows the round-trip test reported as skipped (not failed) with its reason — 6ea4f5f
