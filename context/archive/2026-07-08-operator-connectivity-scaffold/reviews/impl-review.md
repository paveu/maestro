<!-- IMPL-REVIEW-REPORT -->
# Implementation Review: Operator Connectivity Scaffold

- **Plan**: context/changes/operator-connectivity-scaffold/plan.md
- **Scope**: All 4 phases (full plan)
- **Date**: 2026-07-08
- **Verdict**: NEEDS ATTENTION
- **Findings**: 0 critical, 3 warnings, 5 observations

## Verdicts

| Dimension | Verdict |
|-----------|---------|
| Plan Adherence | PASS |
| Scope Discipline | WARNING |
| Safety & Quality | WARNING |
| Architecture | PASS |
| Pattern Consistency | WARNING |
| Success Criteria | PASS |

Automated criteria all pass: `uv sync` exit 0; `from app.main import app` and `import app.k8s` clean; `uv run ruff check .` passes; `uv run pytest -rs` → 2 passed (round-trip runs/skips correctly, no cluster present); `kubernetes` + `pydantic-settings` in `uv.lock`.

## Findings

### F1 — `create_mariadb` sits outside the try/finally; a stale resource orphans the test permanently

- **Severity**: ⚠️ WARNING
- **Impact**: 🔎 MEDIUM — real tradeoff; pause to reason through it
- **Dimension**: Safety & Quality
- **Location**: tests/test_operator_roundtrip.py:86
- **Detail**: `k8s.create_mariadb(...)` (line 86) runs *before* the `try:` at line 88; cleanup lives only in that `try`'s `finally`. If a prior run died hard (SIGKILL, machine reboot) leaving `roundtrip-scaffold` behind, this create raises `ApiException` 409 Conflict outside the `try`, so the `finally` never runs and the stale CR is never deleted. Every subsequent run then errors until someone manually deletes the CR — directly contradicting the plan's no-orphan / always-clean intent (plan Critical Implementation Details: "The test must always attempt cleanup ... so a failed run leaves no orphan").
- **Fix**: Best-effort pre-clean before create — delete `_INSTANCE_NAME` ignoring 404, then create. Given the fixed instance name this is the cleanest guard and makes the test idempotent across hard-killed prior runs.
  - Strength: Makes the test self-healing against orphans from crashed runs; matches the existing 404-tolerant delete idiom already in the `finally`.
  - Tradeoff: One extra API call per run.
  - Confidence: HIGH — behavior reproduces deterministically when a CR of that name pre-exists.
  - Blind spot: None significant.
- **Decision**: FIXED — pre-clean (delete, ignore 404) added before create; create moved inside the try/finally. Lint + suite green.

### F2 — Dockerfile / docker-compose / Makefile contradict the explicit "no Dockerfile" non-goal

- **Severity**: ⚠️ WARNING
- **Impact**: 🔎 MEDIUM — real tradeoff; pause to reason through it
- **Dimension**: Scope Discipline
- **Location**: Dockerfile, docker-compose.local.yml, Makefile
- **Detail**: The plan's "What We're NOT Doing" states: *"No production config, Dockerfile, or cloud deploy — local-only."* All three files were added in commit `ccca3c9 "adding initial makefile/docker setup"` — a separate, non-plan-prefixed commit, so this looks like deliberate developer infra work rather than accidental scope creep by the implementer. All three stay within the *spirit* of "local-only" (host-network compose to reach a local kind/k3d cluster, kind lifecycle + operator install in the Makefile, no registry push, no cloud deploy), but the Dockerfile directly violates the *letter* of the non-goal. Worth an explicit sign-off so the source of truth and the tree agree.
- **Fix A ⭐ Recommended**: Document in the plan as an addendum — note the local-dev container tooling as accepted scope with a one-line rationale (containerized local run against a local cluster).
  - Strength: Preserves working tooling; realigns the plan (ground truth for future reviews) with reality; honors the local-only spirit.
  - Tradeoff: The "no Dockerfile" non-goal becomes a documented exception.
  - Confidence: HIGH — the files are self-contained local-dev helpers with no cloud/deploy machinery.
  - Blind spot: None significant.
- **Fix B**: Remove the three files and track containerized local run as separate follow-up work.
  - Strength: Keeps scope discipline strict to the letter of the plan.
  - Tradeoff: Discards working, useful local tooling; likely re-added later.
  - Confidence: MEDIUM — depends whether the team's workflow already relies on `make`/compose.
  - Blind spot: Haven't checked whether README or other docs reference these targets.
- **Decision**: FIXED (Fix A) — plan updated with a dated addendum accepting the local-dev container tooling and narrowing the "no Dockerfile" non-goal to production/deploy only.

### F3 — Docstring uses planning jargon ("downstream slices"), not newcomer language

- **Severity**: ⚠️ WARNING
- **Impact**: 🏃 LOW — quick decision; fix is obvious and narrowly scoped
- **Dimension**: Pattern Consistency
- **Location**: app/config.py:3
- **Detail**: `"Centralizes config reading so downstream slices don't re-invent it."` — "slices" is vertical-slice planning vocabulary a repo newcomer won't recognize. This trips the accepted lessons rule "Write comments for a newcomer to the project" (context/foundation/lessons.md). The rest of the tree is clean of hard planning identifiers (F-xx/S-xx/PRD/phase), so this is the one residual leak.
- **Fix**: Reword in plain language, e.g. "so other parts of the app don't re-read the environment themselves."
- **Decision**: FIXED — docstring reworded to "so other parts of the app don't re-read the environment themselves."

### F4 — CR wrapper is a `MariaDBClient` class, not the planned module-level functions

- **Severity**: 🔵 OBSERVATION
- **Impact**: 🏃 LOW — quick decision; fix is obvious and narrowly scoped
- **Dimension**: Plan Adherence
- **Location**: app/k8s.py:59-101
- **Detail**: Plan specified module-level `create_mariadb(namespace, body)` / `get_mariadb(namespace, name)` / `delete_mariadb(namespace, name)`. Implemented as methods on `MariaDBClient` instead. Behavior, signatures (minus `self`), hard-coded GVK, delegation, and raw `ApiException` propagation all match exactly; callers/tests use `MariaDBClient().create_mariadb(...)` consistently. A reasonable design choice; noted only as a surface deviation.
- **Fix**: Accept as-is — the class form is a sensible, consistent choice; no change needed unless the team prefers the flat function API.
- **Decision**: ACCEPTED — class form kept as-is; benign deviation.

### F5 — Group/version constants duplicated between app and tests

- **Severity**: 🔵 OBSERVATION
- **Impact**: 🏃 LOW — quick decision; fix is obvious and narrowly scoped
- **Dimension**: Pattern Consistency
- **Location**: tests/conftest.py:16-17 vs app/k8s.py:18-20
- **Detail**: The operator's group/version strings are declared in both places. A future `v1alpha1` bump would need two edits and the test guard could silently drift from the app. Duplication looks intentional (test independence) but is a DRY snag.
- **Fix**: Optional — import `GROUP`/`VERSION` from `app.k8s` in `conftest.py`, or add a one-line comment noting the intentional duplication.
- **Decision**: FIXED — `conftest.py` now imports `GROUP`/`VERSION`/`PLURAL` from `app.k8s` (single source of truth); membership check uses `PLURAL`. Lint + suite green.

### F6 — Local container runs as root and mounts the real kubeconfig

- **Severity**: 🔵 OBSERVATION
- **Impact**: 🏃 LOW — quick decision; fix is obvious and narrowly scoped
- **Dimension**: Safety & Quality
- **Location**: Dockerfile:27-37 (no `USER`), docker-compose.local.yml:35
- **Detail**: No non-root `USER` in the runtime stage, so uvicorn runs as root; compose mounts `${HOME}/.kube` into `/root/.kube`. Acceptable for a documented local-only scaffold, but a footgun if this pattern is copied somewhere less local.
- **Fix**: When convenient, add a non-root user in the runtime stage and mount the kubeconfig to that user's home. Fine to defer for a local scaffold.
- **Decision**: FIXED — runtime stage adds `useradd --uid 1000 app` + `USER app`; compose mounts kubeconfig to `/home/app/.kube`. (Not rebuilt — standard non-root pattern.)

### F7 — No `.dockerignore`; `COPY . /app` pulls the whole tree into the build context

- **Severity**: 🔵 OBSERVATION
- **Impact**: 🏃 LOW — quick decision; fix is obvious and narrowly scoped
- **Dimension**: Safety & Quality
- **Location**: Dockerfile:22
- **Detail**: No `.dockerignore` exists, so the builder's `COPY . /app` copies `.git/`, `.github/`, `tests/`, local venvs, etc. into the build context/layer. The final runtime image is still clean (it copies only `/app/.venv` and `/app/app`), so this is build-context bloat, not a leak into the shipped image.
- **Fix**: Add a `.dockerignore` covering `.git`, `.github`, `tests`, `__pycache__`, `.venv`, `*.md`.
- **Decision**: FIXED — added `.dockerignore` (`.git`, `.github`, `tests`, `__pycache__`, `*.pyc`, `.venv`, `.ruff_cache`, `.pytest_cache`, `*.md`).

### F8 — Placeholder project description left from the `uv init` template

- **Severity**: 🔵 OBSERVATION
- **Impact**: 🏃 LOW — quick decision; fix is obvious and narrowly scoped
- **Dimension**: Pattern Consistency
- **Location**: pyproject.toml:4
- **Detail**: `description = "Add your description here"` — leftover boilerplate.
- **Fix**: Replace with the real one-line description (the FastAPI app title/description in `app/main.py` is a good source).
- **Decision**: FIXED — set to "Provisions MariaDB instances in Kubernetes via the MariaDB Operator." (from the FastAPI app description).
