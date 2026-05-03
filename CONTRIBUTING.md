# Contributing

Single-operator project (Charles). This file documents the contribution rules so future-Charles, AI assistants, and any future collaborators all play by the same rules.

## Branch policy

- `main` is the trunk. Always green. Always deployable.
- Feature branches off `main` named `feat/<area>-<short-desc>`.
- Bugfix branches: `fix/<area>-<short-desc>`.
- Branch protection on `main`:
  - Required CI checks: `tests`, `lint`, `typecheck`, `terraform-fmt`, `terraform-plan-dev`
  - At least 1 review (self-review acceptable for solo operator, but the review must check the diff against `MASTER_LOG.md` rules)
  - Require linear history (no merge commits)
  - Require signed commits
  - Disallow force pushes
  - Disallow branch deletion

GitHub branch protection settings to apply (manually, since the repo is private and not in this Terraform):

```
Settings -> Branches -> Branch protection rules -> Add rule
Branch name pattern: main
Required status checks before merging:
  - tests
  - lint
  - typecheck
  - terraform-fmt
  - terraform-plan-dev
Require pull request reviews: 1
Require linear history: yes
Require signed commits: yes
Restrict who can push: charlescharlesc63
Disallow force pushes: yes
```

## CI gates

All set in `.github/workflows/ci.yml`.

- **tests** — pytest with coverage. 80% minimum across the workspace, **100% required** on `libs/optionsr_safety/`, `agents/risk/`, and `agents/execution/`.
- **lint** — ruff
- **typecheck** — mypy strict mode
- **terraform-fmt** — `terraform fmt -check -recursive infra/`
- **terraform-plan-dev** — `terraform plan` against the dev environment with backend disabled (dry-run, no AWS credentials needed in CI for plan-only)

## Commit hygiene

- One logical change per commit. No mixing of refactors with feature work.
- Subject line in imperative mood, max 72 chars: `Add 10x Bars indicator parity test`
- Body wraps at 72 chars, explains the why, references the related decision number from `MASTER_LOG.md` (e.g., `Refs decision 11`)
- Sign all commits (`git commit -S`)

## Locked rules — do not violate

These are encoded in `CLAUDE.md` and `optionsr_logs/MASTER_LOG.md`. A PR that violates one is rejected, even by self-review.

- Charts generate trades, UW filters them. Never reverse.
- Multi-lookback ensembles mandatory for any signal going live.
- Sizing tiers stop at three-quarter Kelly. Full Kelly never.
- Hard caps: $300 per name, 25% per sleeve, 2% per day, 1% bankroll per IV-vega point.
- Kill switch: single Python entry point AND CLI, non-negotiable.
- Coverage thresholds (80% / 100% safety+risk+execution) are floors, not targets.
- Indicator math changes require a parity re-test against the TOS CSV export.

## Pre-commit

Install once:

```bash
uv tool install pre-commit
pre-commit install
```

Hooks run on `git commit`. CI runs the same set, so failures locally match failures in CI.

## When in doubt

Read `CLAUDE.md`. Read `optionsr_logs/MASTER_LOG.md`. If something contradicts one of those, the doc wins, not the proposed change.
