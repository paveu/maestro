# Repository Guidelines

An HTTP API that provisions MariaDB instances in Kubernetes by creating `MariaDB` Custom Resources through the MariaDB Operator. Stack: FastAPI + Pydantic, the official Kubernetes Python client, managed with `uv` on Python 3.14+. See @README.md for the full picture and @context/foundation/prd.md for requirements (FR-xxx IDs).

## Hard rules

These are product invariants from the PRD, not style preferences — a diff that breaks one is wrong:

- **Auth on every route.** No valid static Bearer token → `401`, and nothing is touched in the cluster (FR-001).
- **Never report a false `Ready`.** Instance status must be read live from the operator/cluster reconciliation, never from a stored guess (FR-003).
- **Map errors, never leak them.** Raw Kubernetes API errors are translated into the single structured error contract (FR-007); do not pass them through.
- **No orphans, no duplicates.** A failed or retried create leaves exactly one instance or none.
- The real entrypoint is `app.main:app` (planned). The scaffold stub `main.py` at the root is not it — do not build on it.

## Project structure

- `app/` — FastAPI application _(planned; not yet created)_. Place routes, schemas, and the Kubernetes client wrapper here.
- `tests/` — test suite _(planned)_.
- `context/foundation/`: PRD, roadmap, tech-stack decision, lessons. Read-only source of truth. `context/changes/` holds in-flight changes (frame, plan, reviews), `context/archive/` the finished ones.

## Commands

- `uv sync` — install/refresh the environment from @pyproject.toml.
- `uv add <pkg>` — add a dependency (never hand-edit `pyproject.toml` deps).
- `uv run uvicorn app.main:app --reload` — run the API; OpenAPI docs at `/docs`.
- `uv run pytest` — tests _(planned)_.
- `uv run ruff check .` — lint _(planned)_.

Requires a local cluster (`kind`/`k3d`) with the MariaDB Operator installed via Helm — see @README.md § Running locally.

## Testing

pytest, tests under `tests/`. The proof-of-life flow is `POST /instances` → poll `GET /instances/{id}` for Pending → Ready → `DELETE`. Prefer testing against a real local cluster over mocking the operator away.

## Commit & PR

No commit history yet — convention is to be defined; keep messages imperative and scoped. CI (GitHub Actions) runs tests + lint on pull requests only; there is no deploy step. A green check means tested, not shipped.
