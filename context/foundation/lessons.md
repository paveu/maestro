# Lessons Learned

> Append-only register of recurring rules and patterns. Re-read at start by /core-frame, /core-research, /core-plan, /core-plan-review, /core-implement, /core-impl-review.

## No planning/context references in code comments

- **Context**: Any code comment or docstring in shipped source (app/, tests/, etc.) — anywhere source is written during implementation.
- **Problem**: Comments that cite planning identifiers (F-01, S-01, FR-008, Open Q#3, phase numbers, PRD/roadmap) leak planning context into shipped code. Those IDs mean nothing to a reader of the repo, and the context/ folder is gitignored, so the references are unresolvable.
- **Rule**: Never reference planning/context identifiers (F-xx, S-xx, FR-xxx, Open Q#, phase numbers, PRD/roadmap) in code comments or docstrings. Describe the behavior or intent directly instead.
- **Applies to**: implement, impl-review

## Write comments for a newcomer to the project

- **Context**: Any code comment or docstring written in shipped source (app/, tests/, config files, etc.).
- **Problem**: Comments that use jargon, unexplained acronyms, or terse notes assume familiarity with the domain and architecture, so a developer new to the project can't follow why the code does what it does.
- **Rule**: Write comments as if for a junior developer new to the project: explain intent and reasoning in plain language, spell out domain terms, and don't assume prior context.
- **Applies to**: implement, impl-review
