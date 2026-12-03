# Operator Connectivity Scaffold — Plan Brief

> Full plan: `context/changes/operator-connectivity-scaffold/plan.md`

## What & Why

Stand up the real FastAPI app skeleton (`app.main:app`) and a thin Kubernetes client wrapper, then **prove the integration seam** — that the app can drive the MariaDB Operator — with a live-cluster test that creates a `MariaDB` Custom Resource, polls it to `Ready`, and deletes it. This is **F-01**, the roadmap's first foundation: it has no functional requirement of its own but retires the single biggest integration risk against a 1-week budget, before auth (F-02), the error contract (F-03), or any user-facing route (S-01) is built.

## Starting Point

A bare `uv init` scaffold: a hello-world root `main.py` (which AGENTS.md forbids building on), `fastapi` + `uvicorn` in `pyproject.toml`, and nothing else — no `app/`, no `tests/`, no `kubernetes` client, no config, no CI. README already documents the local cluster + operator setup this plan depends on.

## Desired End State

`uv run uvicorn app.main:app --reload` boots the app with a `/healthz` liveness + cluster-reachability route; `app/k8s.py` offers `create_mariadb`/`get_mariadb`/`delete_mariadb` over the operator's CR; `uv run pytest` runs a round-trip that proves the seam against a local cluster (and **skips** cleanly when none is present); `uv run ruff check .` passes; and a PR-only GitHub Actions workflow goes green. The root `main.py` stub is gone.

## Key Decisions Made

| Decision | Choice | Why (1 sentence) | Source |
| --- | --- | --- | --- |
| How to prove the seam | pytest round-trip vs a live cluster, skips absent one | Repeatable, matches AGENTS.md "prefer real cluster over mocking", seeds S-01's proof-of-life test | Plan |
| K8s config loading | in-cluster → kubeconfig fallback | Works locally today and unchanged when run as a pod later | Plan |
| Client wrapper scope | thin create/get/delete primitives only | Proves the seam without guessing list/update/namespace interfaces that later slices own | Plan |
| App skeleton | `app.main:app` + `pydantic-settings` Settings + `/healthz` | Matches the mandated entrypoint and gives an always-on connectivity signal | Plan |
| Env & CI | document setup; ruff + pytest on PRs; cluster tests skip in CI | "Green = tested" per tech-stack.md without needing a cluster in CI | Plan |
| Scope guard | auth, error contract, routes, tenant/status-mapping all excluded | Keeps F-01 a pure connectivity proof; those are F-02/F-03/S-01 | Plan |

## Scope

**In scope:** `app/` package + `app.main:app`; `pydantic-settings` config; `/healthz`; `app/k8s.py` config loader + thin CR wrapper; live-cluster round-trip test with skip guard; a `/healthz` unit test; ruff + PR-only CI; removal of root `main.py`.

**Out of scope:** auth/401 (F-02); structured error contract (F-03); `/instances` routes, tenant-namespace ensure, condition→status mapping (S-01); list/update/full CRUD; ephemeral cluster in CI; Dockerfile/cloud deploy.

## Architecture / Approach

Inside-out in four phases: **app skeleton + settings + `/healthz`** → **client wrapper (the seam)** → **live round-trip test proving it** → **lint + CI**. Dependencies added via `uv add`. The round-trip test uses a skip guard keyed on cluster+operator reachability so the suite is green both locally-with-cluster and in CI-without. F-01 checks the operator's **raw** `Ready` condition directly; mapping it to an API status is deliberately left to S-01.

## Phases at a Glance

| Phase | What it delivers | Key risk |
| --- | --- | --- |
| 1. App skeleton & settings | Runnable `app.main:app`, Settings, `/healthz`; stub removed | Over-building settings before slices need them |
| 2. K8s client wrapper | Config loader + create/get/delete CR seam | In-cluster branch untested until deploy |
| 3. Round-trip test | Live create→Ready→delete proof, skips absent cluster | Slow reconcile; skip guard must not mask a broken seam |
| 4. Lint & CI | ruff + PR-only GitHub Actions, green without cluster | Round-trip can't run in CI — must skip, not fail |

**Prerequisites:** local `kind`/`k3d` cluster reachable via kubeconfig with the MariaDB Operator installed via Helm (README § Running locally).
**Estimated effort:** ~1 session across 4 phases; the round-trip poll timing (minutes to Ready) is the main time sink.

## Open Risks & Assumptions

- A minimal CR must genuinely reconcile to `Ready` — needs `replicas: 1` + a dev root-password approach (operator-generated, or `rootEmptyPassword: true`), not just `storage.size`.
- Reaching `Ready` is slow (image pull + StatefulSet); the poll timeout must be generous or a working seam looks broken.
- The skip guard must distinguish "no cluster" (skip) from "seam broken" (fail); the test must always delete the CR in teardown so a timeout leaves no orphan.
- The in-cluster config branch is not exercised until an eventual deployment.

## Success Criteria (Summary)

- Against a local cluster + operator, `uv run pytest` creates a `MariaDB` CR, watches it reach `Ready`, and deletes it with no orphan left behind.
- Without a cluster, the suite is green (round-trip skips, `/healthz` test passes) and so is PR CI.
- `uv run uvicorn app.main:app --reload` serves `/docs` and `/healthz`; `uv run ruff check .` passes.
