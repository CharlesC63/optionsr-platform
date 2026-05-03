# Wave J — PR Dependency & Merge-Order Map

**Date:** 2026-05-02
**Scope:** All 17 open PRs against `CharlesC63/optionsr-platform`.
**Owner action required:** Charles signs off on merge sequence before any `gh pr merge` is invoked. This document is plan-only.

---

## 1. PR Inventory & Branch Parentage

| PR | Title (truncated) | Branch | Base on remote | Phase |
|----|-------------------|--------|----------------|-------|
| 1  | Phase 1 Integration: indicators, Sleeve A, cockpit, backtest | `feat/phase-1-integration`     | `main` | P1 |
| 2  | IBKRBroker wrapping ib_async                                 | `feat/ibkr-broker`             | `chore/sleeve-a-design-decisions` (NOT main) | P1 |
| 3  | Modal research substrate + 8-gate validator + S3 artifacts   | `feat/modal-compute-infra`     | `main` | P2 substrate |
| 4  | Sleeve B3 — HOLD on lock                                     | `feat/sleeve-b3-research`      | `main` | P2 |
| 5  | Sleeve B1 — fail-closed                                      | `feat/sleeve-b1-research`      | `main` | P2 |
| 6  | Sleeve D — Premium Collection                                | `feat/sleeve-d-research`       | `main` | P2 |
| 7  | Sleeve MR — Mean Reversion                                   | `feat/sleeve-mr-research`      | `main` | P2 |
| 8  | Sleeve B4 — Breakout-Continuation Long                       | `feat/sleeve-b4-research`      | `main` | P2 |
| 9  | Sleeve A2 — Trend-Pullback Long                              | `feat/sleeve-a2-research`      | `main` | P2 |
| 10 | Sleeve I78 — 7-8 DTE weekly short premium                    | `feat/sleeve-i78-research`     | `feat/modal-compute-infra` (PR 3) | P2 |
| 11 | Sleeve I39 — Income 3-9 DTE short premium                    | `feat/sleeve-i39-research`     | `feat/modal-compute-infra` (PR 3) | P2 |
| 12 | Sleeve QB — Quality Breakout                                 | `feat/sleeve-qb-research`      | `main` | P2 |
| 13 | Sleeve M — Macro tail hedge                                  | `feat/sleeve-m-research`       | `feat/modal-compute-infra` (PR 3) | P2 |
| 14 | Sleeve 0DTE — SPX same-day                                   | `feat/sleeve-0dte-research`    | `feat/modal-compute-infra` (PR 3) | P2 |
| 15 | Phase 3 AWS production substrate                             | `feat/aws-phase-3-cutover`     | `main` | P3 |
| 16 | Phase 5 Cockpit operator UI (read-only)                      | `feat/cockpit-web-ui`          | `main` | P5 |
| 17 | Phase 6 nightly Hypothesis Agent (DRAFT)                     | `feat/hypothesis-nightly-loop` | `main` | P6 |

Three of the eight C1 sleeve PRs (10, 11, 13, 14) are explicitly stacked on PR 3. The other five (4, 5, 6, 7, 8, 9, 12) carry an interim copy of the same substrate inside their diffs because they were forked from an unmerged interim branch. PR 2 is stacked on a never-merged design-decisions branch and must be repointed to `main` before merge.

---

## 2. Topological Order (dependency-only; not yet sequenced for conflict cost)

```
main
  ├── PR 1  (foundation: cockpit/indicators/Sleeve A/backtest)
  ├── PR 3  (Modal substrate + 8-gate validator)
  │     ├── PR 10 (I78)
  │     ├── PR 11 (I39)
  │     ├── PR 13 (M)
  │     └── PR 14 (0DTE)
  ├── PR 4, 5, 6, 7, 8, 9, 12  (sleeve research; carry PR 3 substrate inside their diffs)
  ├── PR 15 (AWS prod substrate)
  ├── PR 16 (Cockpit; appends module.cockpit to prod main.tf)
  ├── PR 17 (Hypothesis batch; appends module.hypothesis_batch to prod main.tf — DRAFT)
  └── PR 2  (IBKRBroker; needs base repoint from chore/sleeve-a-design-decisions to main)
```

PRs 16 and 17 each modify `infra/environments/prod/main.tf` introduced by PR 15. They must land after PR 15 or be rebased.

---

## 3. Conflict Surface (high-risk shared files)

| File | PRs touching | Severity | Resolution |
|------|--------------|----------|------------|
| `infra/environments/prod/main.tf` | 1, 3, 4, 6, 7, 8, 9, 12, 15, 16, 17 | **HIGH** | PR 15 is the authoritative baseline. Any pre-15 PR carrying an older copy must be rebased. PRs 16 and 17 append their own modules and must rebase onto post-15 main. |
| `libs/optionsr_compute/src/optionsr_compute/sleeves/__init__.py` | 6, 7, 8, 9, 10, 11, 12, 14 (PR 3 ships empty) | **HIGH** | Linearise sleeve PR merges; each adds one registration line. Resolve by hand on each rebase. |
| `agents/hypothesis/src/optionsr_hypothesis/sleeves/__init__.py` | 3, 4, 6, 7, 8, 9, 12 | **HIGH** | PR 3 ships skeleton registry; subsequent C1 PRs each touch it. Same linearisation rule. |
| `libs/optionsr_compute/src/optionsr_compute/eight_gate.py` | 3, 4, 6, 7, 8, 9, 12 | **MED** | PR 3 is canonical. The seven downstream copies are interim duplicates; rebasing onto post-3 main makes them no-op. |
| `pyproject.toml` (root) | 1, 2, 3, 4, 6, 7, 8, 9, 12 | **MED** | Standard dependency-bump conflict; resolve per merge. |
| `uv.lock` | 1, 2, 3, 4, 6, 7, 8, 9, 12 | **MED** | **Always hard-conflicts. Regenerate after each merge with `uv lock`.** |
| `docs/architecture.md`, `docs/quickstart.md`, `docs/sleeve_yaml_spec.md` | 1, 3, 4, 6, 7, 8, 9, 12 | **LOW** | Same interim-base artefact; rebases onto post-1+post-3 main are no-ops. |
| `services/cockpit_ui/app/api/ev-gates/check/route.ts` | 1, 3, 4, 6, 7, 8, 9, 12 | **LOW** | Same as above; PR 16 supersedes the cockpit surface anyway. |

PRs touching only their own new files (10, 11, 13, 14, 15, 16, 17, 5, 2) carry low conflict risk once their direct dependencies are merged.

---

## 4. PRs That Must Be Rebased Before Merge

| PR | Reason | Rebase target |
|----|--------|---------------|
| 2  | Base branch is not `main` | Repoint base to `main`, rebase, force-push. |
| 4  | Carries interim substrate that pre-dates PR 3 baseline; must rebase onto post-PR-1+post-PR-3 main. | post-PR-3 main |
| 5  | Same | post-PR-3 main |
| 6  | Same; also adds itself to `sleeves/__init__.py` | rolling main as each prior sleeve lands |
| 7  | Same | rolling main |
| 8  | Same | rolling main |
| 9  | Same | rolling main |
| 10 | Stacked on PR 3 — repoint to `main` after PR 3 merges | post-PR-3 main |
| 11 | Stacked on PR 3 — repoint to `main` after PR 3 merges | post-PR-3 main |
| 12 | Same as 4-9 | rolling main |
| 13 | Stacked on PR 3 — repoint to `main`; introduces `agents/research/` tree (no collision but rebase nonetheless) | post-PR-3 main |
| 14 | Stacked on PR 3 — repoint to `main` | post-PR-3 main |
| 16 | Will conflict on `infra/environments/prod/main.tf` once PR 15 lands | post-PR-15 main |
| 17 | Will conflict on `infra/environments/prod/main.tf` once PR 15+16 land | post-PR-16 main |
| 17 | Currently DRAFT — un-draft before merge | n/a |

PRs 1, 3, and 15 land first against an unchanged base and do not require a pre-merge rebase relative to each other beyond the standard `pyproject.toml` / `uv.lock` regen.

---

## 5. Recommended Merge Sequence

Each step assumes Charles has reviewed the diff and signed the merge. All merges are squash + delete-branch. After each merge, regenerate `uv.lock` on `main` if affected and force the next PR in the sequence to rebase.

### Step 1 — Foundation
```
gh pr merge 1  --squash --delete-branch          # phase-1-integration baseline
gh pr merge 3  --squash --delete-branch          # modal compute substrate
```
After step 1, regenerate `uv.lock` on main, push.

### Step 2 — Repoint and rebase PR 2 onto main
```
gh pr edit 2 --base main
# Charles or maintainer: rebase locally, force-push feat/ibkr-broker
gh pr merge 2  --squash --delete-branch
```

### Step 3 — Sleeve research PRs, linearised on `sleeves/__init__.py`
Order chosen by promotion category (long stock-side first, short premium next, special last) so the registry order on `main` matches Wave J's promotion sequence.

```
# Long stock-side (validation-only on synthetic; real-kernel re-sweep pending)
gh pr merge 9  --squash --delete-branch          # A2
gh pr merge 5  --squash --delete-branch          # B1
gh pr merge 8  --squash --delete-branch          # B4
gh pr merge 12 --squash --delete-branch          # QB

# Short premium
gh pr merge 6  --squash --delete-branch          # D
gh pr merge 11 --squash --delete-branch          # I39
gh pr merge 10 --squash --delete-branch          # I78

# Special-data
gh pr merge 14 --squash --delete-branch          # 0DTE
gh pr merge 13 --squash --delete-branch          # M

# Mean-reversion (validation only)
gh pr merge 7  --squash --delete-branch          # MR

# B3 lock-defence (HOLD verdict — keeps existing lock)
gh pr merge 4  --squash --delete-branch          # B3
```

Between each sleeve merge: rebase the next sleeve PR onto fresh `main`, regenerate `uv.lock`, resolve `sleeves/__init__.py` and `agents/hypothesis/src/optionsr_hypothesis/sleeves/__init__.py` by hand.

### Step 4 — Infrastructure
```
gh pr merge 15 --squash --delete-branch          # AWS prod substrate (terraform NOT applied)
```
After PR 15 lands, rebase PRs 16 and 17 onto fresh `main`.

### Step 5 — Cockpit and Hypothesis
```
# Rebase PR 16 onto post-PR-15 main first
gh pr merge 16 --squash --delete-branch          # Cockpit (read-only)

# Rebase PR 17 onto post-PR-16 main
gh pr ready 17                                    # un-draft
gh pr merge 17 --squash --delete-branch          # Hypothesis nightly loop
```

---

## 6. Per-Step Sanity Gates

After every merge:
- `git pull --ff-only origin main`
- `uv sync` succeeds.
- `pytest -q` runs to completion (failures investigated, not bypassed).
- `terraform validate` clean across `infra/environments/prod/`.
- The next PR in the sequence is rebased onto fresh `main` and force-pushed.

If any sanity gate fails, **stop**. Investigate. Do not continue the sequence.

---

## 7. Why Not Land Everything in Parallel

The same `__init__.py` files and `infra/environments/prod/main.tf` are touched by 8–11 PRs. Parallel merges would produce GitHub merge-conflict markers in `main` and force a destructive cleanup. Linearising the merges costs ~30 min of rebase work per PR but guarantees a clean trunk.

---

## 8. Out-of-Scope for Wave J

- No Terraform `apply`. PR 15 ships only `terraform validate` clean and a planned diff.
- No container images pushed. PR 15 ships Dockerfiles only.
- No live-broker connection. PR 2 paper-only.
- No real-kernel sleeve re-sweep (covered separately in `docs/real_kernel_resweep_plan.md`).

---

## 9. Sign-Off

| Step | Owner | Signed |
|------|-------|--------|
| Review merge sequence | Charles | [ ] |
| Merge PR 1, 3 | Charles | [ ] |
| Merge PR 2 (after rebase) | Charles | [ ] |
| Merge sleeve PRs 4-14 in order | Charles | [ ] |
| Merge PR 15 (AWS substrate) | Charles | [ ] |
| Merge PR 16 (Cockpit) | Charles | [ ] |
| Merge PR 17 (Hypothesis) | Charles | [ ] |

