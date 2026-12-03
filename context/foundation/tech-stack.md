---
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
---

## Why this stack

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
