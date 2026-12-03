# Core workflow skills

Spec-driven workflow for Claude Code, one change at a time. Each change lives in `context/changes/<change-id>/` and moves through:

| Skill | Purpose | Output |
|---|---|---|
| `/core-new` | Open a change folder | `change.md` |
| `/core-research` | Map the existing code when the direction is clear | `research.md` |
| `/core-frame` | Challenge the problem statement when the cause and the fix arrive together | `frame.md` |
| `/core-plan` | Phased implementation plan, question depth scaled to complexity | `plan.md`, `plan-brief.md` |
| `/core-plan-review` | Review the plan before any code is written | `reviews/plan-review.md` |
| `/core-implement` | Execute phase by phase: tests, manual gate, commit of named files, SHA in Progress | code + commits |
| `/core-impl-review` | Plan-vs-code drift and safety review, fix / accept / turn into a rule | `reviews/impl-review.md` |
| `/core-lesson` | Record a recurring rule in `context/foundation/lessons.md` | lesson entry |
| `/core-archive` | Move a finished change to `context/archive/` and update the roadmap | archived folder |

Enforcement layers: project rules and lessons are soft (the agent reads them); the skills' gates (Progress, manual verification, reviews) are process-level; the formatting hook in `.claude/settings.json` and CI (ruff + pytest on pull requests) are hard.

Based on the 10xDevs spec-driven workflow, adapted and renamed for my projects.
