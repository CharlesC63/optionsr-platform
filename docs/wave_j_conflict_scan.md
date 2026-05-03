# Wave J — Cross-PR Conflict Scan

**Date:** 2026-05-02
**Scope:** Diff-name scan across all 17 open PRs.

---

## 1. Methodology

Each PR's modified file list was collected via `gh pr diff <n> --name-only` and, where the GitHub diff API rejected the request for size, by `git diff --name-only origin/main...origin/<branch>` against the local clone. Every file touched by two or more PRs is listed below with the affected PR numbers and a severity rating.

Severity:
- **HIGH** — guaranteed merge conflict on every overlapping merge; requires manual rebase.
- **LOW** — same content carried by interim base branch; rebases onto post-PR-3 main are usually no-ops.
- **NONE** — single PR touches the file; included only to confirm the file is reserved.

---

## 2. Conflict Hotspots — High-Priority Files

| file_path | touched_by_PRs | severity | notes |
|-----------|----------------|----------|-------|
| `infra/environments/prod/main.tf` | 1, 3, 4, 6, 7, 8, 9, 12, 15, 16, 17 | **HIGH** | PR 15 establishes the file; PR 16 appends `module.cockpit`; PR 17 appends `module.hypothesis_batch`. PRs 1/3/4/6/7/8/9/12 carry interim copies that pre-date PR 15. Linearise: PR 15 → PR 16 → PR 17. |
| `libs/optionsr_compute/src/optionsr_compute/sleeves/__init__.py` | 6, 7, 8, 9, 10, 11, 12, 14 (plus PR 3 ships empty) | **HIGH** | Every C1 sleeve PR registers itself here. One sleeve at a time; manual conflict on every rebase. |
| `agents/hypothesis/src/optionsr_hypothesis/sleeves/__init__.py` | 3, 4, 6, 7, 8, 9, 12 | **HIGH** | Hypothesis-agent skeleton registry; PR 3 ships baseline, downstream PRs add entries. |
| `libs/optionsr_compute/src/optionsr_compute/eight_gate.py` | 3, 4, 6, 7, 8, 9, 12 | **LOW** | PR 3 is canonical. The six other copies are interim duplicates carried because the branches forked off an unmerged base; rebase onto post-PR-3 main resolves cleanly. |
| `libs/optionsr_compute/tests/test_eight_gate.py` | 3, 4, 6, 7, 8, 9, 12 | **LOW** | Same as above. |
| `pyproject.toml` (root) | 1, 2, 3, 4, 6, 7, 8, 9, 12 | **MED** | Standard dependency-bump churn. |
| `uv.lock` | 1, 2, 3, 4, 6, 7, 8, 9, 12 | **HIGH (mechanical)** | Always conflicts; regenerate via `uv lock` on each merge. |
| `docs/architecture.md` | 1, 3, 4, 6, 7, 8, 9, 12 | **LOW** | Interim-base artefact. |
| `docs/quickstart.md` | 1, 3, 4, 6, 7, 8, 9, 12 | **LOW** | Same. |
| `docs/sleeve_yaml_spec.md` | 1, 3, 4, 6, 7, 8, 9, 12 | **LOW** | Same. |

---

## 3. Conflict Hotspots — Foundation Files Carried by Interim Branches

These files were written by PRs 1 and 3 but appear in the diffs of PRs 4/6/7/8/9/12 because those branches forked from an unmerged interim base that already contained PR 1 + PR 3 content. After PRs 1 and 3 land, rebasing each downstream PR onto fresh `main` reduces these to no-op deltas.

| file_path glob | touched_by_PRs | severity |
|----------------|----------------|----------|
| `agents/{execution,hypothesis,monitor,risk,...}/Dockerfile` | 1, 3, 4, 6, 7, 8, 9, 12 (plus PR 15 ships final versions) | **MED** — PR 15 supersedes |
| `agents/{execution,hypothesis,monitor,risk,...}/README.md` | 1, 3, 4, 6, 7, 8, 9, 12 (plus PR 15) | **LOW** |
| `agents/hypothesis/src/optionsr_hypothesis/sleeves/{a,a2,b1,b3,b4,d,i39,i78,m,mr,qb,zerodte}.py` | 3, 4, 6, 7, 8, 9, 12 | **LOW** |
| `services/{visualization_spotgamma,scanner_optionsr,research_lab}/*` | 1, 3, 4, 6, 7, 8, 9, 12 | **LOW** |
| `services/cockpit_ui/{tsconfig.json,tailwind.config.ts,postcss.config.mjs,package.json,package-lock.json,next.config.mjs,mocks/replay_nvda_5m.{json,parquet},lib/types.ts}` | 1, 3, 4, 6, 7, 8, 9, 12 | **LOW** — PR 16 introduces a new cockpit at `apps/cockpit/`; superseded |
| `infra/modules/{secrets,observability}/{main,outputs,variables}.tf` | 1, 3, 4, 6, 7, 8, 9, 12 (older); 15 (final) | **MED** — PR 15 supersedes |
| `services/cockpit_ui/app/api/ev-gates/check/route.ts` | 1, 3, 4, 6, 7, 8, 9, 12 | **LOW** |

---

## 4. Single-PR-Reserved Files (no current conflict)

For completeness and to make the lock-set explicit:

| file | reserved by |
|------|-------------|
| `agents/research/src/research/sleeves/__init__.py` | PR 13 |
| `agents/research/src/research/gates/tail_hedge_effectiveness.py` | PR 13 |
| `agents/research/src/research/data/macro_regime_loader.py` | PR 13 |
| `libs/optionsr_compute/src/optionsr_compute/data/spx_intraday_loader.py` | PR 14 |
| `libs/optionsr_compute/src/optionsr_compute/sleeves/sleeve_0dte.py` | PR 14 |
| `libs/optionsr_compute/src/optionsr_compute/sleeves/sleeve_d.py` | PR 6 |
| `libs/optionsr_compute/src/optionsr_compute/sleeves/sleeve_mr.py` | PR 7 |
| `libs/optionsr_compute/src/optionsr_compute/sleeves/sleeve_b4.py` | PR 8 |
| `libs/optionsr_compute/src/optionsr_compute/sleeves/sleeve_a2.py` | PR 9 |
| `libs/optionsr_compute/src/optionsr_compute/sleeves/sleeve_i78.py` | PR 10 |
| `libs/optionsr_compute/src/optionsr_compute/sleeves/sleeve_i39.py` | PR 11 |
| `libs/optionsr_compute/src/optionsr_compute/sleeves/sleeve_qb.py` | PR 12 |
| `libs/optionsr_compute/configs/b3_validation_grid.yaml` | PR 4 |
| `agents/execution/src/execution/ibkr_broker.py` | PR 2 |
| `infra/modules/cockpit_service/*` | PR 16 |
| `infra/modules/hypothesis_batch/*` | PR 17 |
| `infra/modules/{network,ib_gateway,ecs_fargate,state_store}/*` | PR 15 |
| `apps/cockpit/*` | PR 16 |
| `agents/hypothesis/src/optionsr_hypothesis/{nightly,proposer,dispatcher,evaluator,safety,pr_writer,state,models}.py` | PR 17 |
| `docs/phase3_aws_runbook.md` | PR 15 |
| `docs/cockpit_runbook.md` | PR 16 |
| `docs/hypothesis_runbook.md` | PR 17 |

---

## 5. Locked-Constants Files

No file literally named `locked_constants.py` exists across any PR. Locked constants live as **module-level `SLEEVE_<X>_*` constants inside each sleeve scanner**:

- `libs/optionsr_compute/src/optionsr_compute/sleeves/sleeve_<id>.py` — one file per sleeve, owned by exactly one PR.

Therefore, the cross-PR collision risk for locked constants is **zero**. The canonical registry of locked constants is consolidated separately in `docs/locked_constants.md`.

---

## 6. Counts

- **High-severity conflict files:** 4 (`prod/main.tf`, two `__init__.py`, `uv.lock`).
- **Medium-severity conflict files:** 4 (`pyproject.toml`, agent Dockerfiles, agent READMEs, `infra/modules/secrets|observability/*.tf`).
- **Low-severity conflict files:** ~25 (interim-base artefacts that resolve via post-PR-3 rebases).
- **Total file paths touched by ≥2 PRs:** ~40.

---

## 7. Resolution Pattern (Per Merge)

For each merge in the sequence in `docs/wave_j_merge_order.md`:

1. `gh pr checkout <n>`
2. `git fetch origin && git rebase origin/main`
3. Resolve any conflict in:
   - `libs/optionsr_compute/src/optionsr_compute/sleeves/__init__.py` — keep both registrations.
   - `agents/hypothesis/src/optionsr_hypothesis/sleeves/__init__.py` — keep both registrations.
   - `infra/environments/prod/main.tf` — preserve PR 15's baseline; append modules from PR 16 / PR 17.
   - `pyproject.toml` — keep both dependency additions.
4. `uv lock` → commit regenerated `uv.lock`.
5. `git push --force-with-lease`.
6. `gh pr merge <n> --squash --delete-branch`.

---

## 8. Verification

After all 17 PRs merge:
- `git log --oneline -25` should show 17 squash commits.
- `find libs/optionsr_compute/src/optionsr_compute/sleeves -name 'sleeve_*.py'` should return **11 files**: A2, B1, B3, B4, D, I39, I78, M (under `agents/research/`), MR, QB, 0DTE.
- `terraform validate` in `infra/environments/prod/` should pass.
- `pytest -q` should pass without skips except live-IBKR and Modal-cloud markers.
