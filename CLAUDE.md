# Repository Guidelines

An HTTP API that provisions MariaDB instances in Kubernetes by creating `MariaDB` Custom Resources through the MariaDB Operator. Stack: FastAPI + Pydantic, the official Kubernetes Python client, managed with `uv` on Python 3.14+. See @README.md for the full picture and @context/foundation/prd.md for requirements (FR-xxx IDs).

## Hard rules

These are product invariants from the PRD, not style preferences. A diff that breaks one is wrong:

- **Auth on every route.** No valid static Bearer token: `401`, and nothing is touched in the cluster (FR-001).
- **Never report a false `Ready`.** Instance status must be read live from the operator/cluster reconciliation, never from a stored guess (FR-003).
- **Map errors, never leak them.** Raw Kubernetes API errors are translated into the single structured error contract (FR-007); do not pass them through.
- **No orphans, no duplicates.** A failed or retried create leaves exactly one instance or none. An identical retry of `POST /instances` returns the existing instance with `200`.
- **No planning IDs in code.** Comments and docstrings never reference F-xx, S-xx, FR-xxx or phase numbers; write them for a newcomer (see @context/foundation/lessons.md).

## Project structure

- `app/`: FastAPI application. `main.py` (app + exception handlers, entrypoint `app.main:app`), `routes/instances.py` (the five instance routes), `instances.py` (service layer), `k8s.py` (Kubernetes client wrapper), `schemas.py`, `errors.py`, `auth.py`, `config.py`.
- `tests/`: cluster-free unit and API tests (mocked client) plus `test_instances_live.py`, which runs against a real cluster and skips itself when none is reachable.
- `context/foundation/`: PRD, roadmap, tech-stack decision, lessons. Read-only source of truth.
- `context/changes/`: in-flight changes, one folder each (frame, plan, reviews). `context/archive/`: finished changes.

## Commands

All everyday commands go through the `Makefile` (`make help` lists them):

- `make sync`: install/refresh the environment (`uv sync`). Add dependencies with `uv add <pkg>`, never by hand-editing `pyproject.toml`.
- `make test`: pytest suite (the live tests skip without a cluster).
- `make lint`: ruff.
- `make cluster-up` / `make cluster-down` / `make cluster-status`: local kind cluster with the MariaDB Operator (slow, one-time).
- `make start` / `make stop` / `make logs`: API container on <http://localhost:18800> (`/docs`, `/healthz`).

Running the API needs `.env` with `MARIADB_API_TOKEN` (see `.env.example`) and a reachable cluster, see @README.md section "Running locally".

## Workflow

Each change goes through the core skills in `.claude/skills/` (see its README): `/core-new` -> `/core-research` or `/core-frame` -> `/core-plan` -> `/core-plan-review` -> `/core-implement` (phase by phase, manual gate, commit per phase) -> `/core-impl-review` -> `/core-archive`. The `## Progress` section of each `plan.md` is the single source of execution state.

A hook in `.claude/settings.json` runs `ruff format` and `ruff check --fix` on every edited Python file.

## Testing

pytest, tests under `tests/`. The proof-of-life flow is `POST /instances`, then poll `GET /instances/{tenant_id}/{name}` for Pending -> Ready, then `DELETE`. Prefer testing against a real local cluster over mocking the operator away; keep the cluster-free tests for every path that does not need one.

## Commit & PR

Conventional Commits scoped by change id, one plain sentence: `feat(<change-id>): <what> (p<N>)` for a plan phase, `fix(<change-id>): address implementation review findings` for review fixes. Stage files by name, never `git add -A`. CI (GitHub Actions) runs lint and tests on pull requests only; there is no deploy step. A green check means tested, not shipped.
