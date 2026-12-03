---
bootstrapped_at: 2026-07-08T08:40:36Z
starter_id: fastapi
starter_name: FastAPI
project_name: mariadb-instance-provisioning-api
language_family: python
package_manager: uv
cwd_strategy: native-cwd
bootstrapper_confidence: first-class
phase_3_status: ok
audit_command: pip-audit
---

## Hand-off

Verbatim copy of `context/foundation/tech-stack.md` frontmatter:

```yaml
starter_id: fastapi
package_manager: uv
project_name: mariadb-instance-provisioning-api
hints:
  language_family: python
  team_size: solo
  deployment_target: self-host
  ci_provider: github-actions
  ci_default_flow: manual-promotion
  bootstrapper_confidence: first-class
  path_taken: standard
  quality_override: false
  self_check_answers: null
  has_auth: true
  has_payments: false
  has_realtime: false
  has_ai: false
  has_background_jobs: false
```

**Why this stack** (verbatim from hand-off body):

Solo developer building a Kubernetes-facing provisioning API on a 1-week
after-hours budget. Standard path — FastAPI is the recommended default for
`(api, python)`. The core job is creating, reading, and deleting MariaDB
Operator Custom Resources, so Python's mature official Kubernetes client plus
FastAPI's Pydantic schemas give explicit typed contracts at the boundary —
directly serving the PRD's structured error contract (FR-007) and live-status
mapping (FR-003), and yielding auto-generated OpenAPI docs for a
service-to-service caller. FastAPI clears all four agent-friendly gates (the
per-language-family caveat applies — popular within Python training data).
Auth flag is set (Bearer token, FR-001); payments, realtime, AI, and
background jobs are all out of scope per the PRD. Deployment is local-only: the
API runs on the developer machine (uvicorn or a Dockerfile-built container)
against a local kind/k3d cluster with the MariaDB Operator installed once via
Helm — no cloud deploy. The code lives on GitHub as a portfolio piece. CI on
GitHub Actions runs tests + lint on PRs only (no deploy step), so a green check
signals a tested codebase without anything shipping live.

## Pre-scaffold verification

| Signal      | Value   | Severity | Notes                                                                  |
| ----------- | ------- | -------- | ---------------------------------------------------------------------- |
| npm package | not run | —        | non-JS starter (python); no create-* CLI to resolve from cmd_template  |
| GitHub repo | not run | —        | card.docs_url (`https://fastapi.tiangolo.com`) is not a github.com URL |

No recency signal available. Proceeded to scaffold per WARN-AND-CONTINUE.

## Scaffold log

**Resolved invocation**: `uv init . && uv add fastapi uvicorn`
**Strategy**: native-cwd
**Exit code**: 0
**Pre-flight files-to-touch**: pyproject.toml, main.py, .python-version, README.md, uv.lock
**Files written by CLI**: 5 — `main.py`, `pyproject.toml`, `uv.lock`, `.python-version`, `README.md`
**Pre-existing files preserved**: `context/` (bootstrap chain metadata), `.git/`

Notes:
- First attempt HARD-STOPped: `uv init .` refused because a placeholder
  `pyproject.toml` (project `maestro`, empty dependencies) already existed.
  The user removed that file, then bootstrapper was re-run and succeeded.
- FastAPI 0.139.0 and uvicorn 0.50.2 installed as direct dependencies;
  13 packages resolved into `.venv` / `uv.lock`.
- `.idea/` present in cwd is the user's IDE metadata, not written by the
  scaffold CLI.

## Post-scaffold audit

**Tool**: pip-audit 2.10.1 (run via `uv tool run pip-audit --format json -r <exported-requirements>`)
**Summary**: 0 CRITICAL, 0 HIGH, 0 MODERATE, 0 LOW
**Direct vs transitive**: not distinguished by pip-audit (advisory-list output)

Clean tree — no known vulnerabilities across the 14 resolved packages
(annotated-doc, annotated-types, anyio, click, colorama, fastapi, h11, idna,
pydantic, pydantic-core, starlette, typing-extensions, typing-inspection,
uvicorn).

Invocation note: `pip-audit` was not installed in the project environment and
the uv-managed `.venv` ships no `pip` for pip-audit's default source. The audit
was therefore run against the project's exact resolved dependency set, obtained
via `uv export --format requirements-txt --no-emit-project` and passed to
`pip-audit -r`. This audits the real scaffolded dependencies, not the ephemeral
tool environment.

## Hints recorded but not acted on

| Hint                    | Value            |
| ----------------------- | ---------------- |
| bootstrapper_confidence | first-class      |
| quality_override        | false            |
| path_taken              | standard         |
| self_check_answers      | null             |
| team_size               | solo             |
| deployment_target       | self-host        |
| ci_provider             | github-actions   |
| ci_default_flow         | manual-promotion |
| has_auth                | true             |
| has_payments            | false            |
| has_realtime            | false            |
| has_ai                  | false            |
| has_background_jobs     | false            |

## Next steps

Next: a future skill will set up agent context (CLAUDE.md, AGENTS.md). For now, your project is scaffolded and verified — happy hacking.

Useful manual steps in the meantime:
- `git init` (if you have not already) to start your own repo history. This
  repo already has a `.git/`, so history is in place.
- Review any `.scaffold` siblings the conflict policy created and decide which
  version of each file to keep. (None were created this run — native-cwd wrote
  into cwd directly and no user files collided.)
- Address audit findings per your project's risk tolerance — the full
  breakdown is in this log. (Tree is clean; nothing to address.)
