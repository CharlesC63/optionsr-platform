"""Nightly orchestration entrypoint.

Run flow:

    pre-flight   ─→  pause? VIX>35? earnings blackout pulled?
    propose      ─→  bayesian | gap | regime | LLM, dedupe, cap-3-per-sleeve
    dispatch     ─→  Modal sweep per hypothesis under cost cap
    evaluate     ─→  8-gate + uplift + OOS/IS
    safety       ─→  per-sleeve allowlist, rate-limit, cooling
    promote      ─→  open draft PR (auto-merge off)
    audit        ─→  write RunRecord to DynamoDB; ship sweep df to S3

Usage:

    python -m hypothesis.nightly             # production loop
    python -m hypothesis.nightly --dry-run   # propose + evaluate, no PR
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from optionsr_hypothesis.dispatcher import (
    CostCapExceeded,
    DispatchConfig,
    Dispatcher,
)
from optionsr_hypothesis.evaluator import evaluate as evaluate_hypothesis
from optionsr_hypothesis.models import (
    Hypothesis,
    HypothesisVerdict,
    NightlyBudget,
    RunRecord,
    Verdict,
    utc_now_iso,
)
from optionsr_hypothesis.pr_writer import (
    DEFAULT_BASE_BRANCH,
    DEFAULT_PR_LABEL,
    GHCliBackend,
    PRBackend,
    PyGithubBackend,
    build_pr_artifact,
    open_pr,
)
from optionsr_hypothesis.proposer import (
    DEFAULT_LLM_TOKEN_BUDGET,
    DEFAULT_PER_SLEEVE_CAP,
    AnthropicLLM,
    LLMClient,
    SleeveSnapshot,
    propose_for_all_sleeves,
)
from optionsr_hypothesis.safety import can_open_pr, check_manual_pause, check_vix_blackout
from optionsr_hypothesis.state import HypothesisState

logger = logging.getLogger("hypothesis.nightly")


@dataclass
class NightlyContext:
    """Inputs to the nightly run; assembled by the caller (Batch entrypoint)."""

    snapshots: Sequence[SleeveSnapshot]
    locks: dict[str, dict[str, Any]]
    history: Iterable[RunRecord]
    blackout_sleeves: Iterable[str]
    vix_close: float | None
    state: HypothesisState
    sweep_callable: Any
    universe: Sequence[str]
    folds: Sequence[tuple[str, str]]
    repo: str
    pr_backend: PRBackend
    llm: LLMClient | None = None
    budget: NightlyBudget | None = None
    base_branch: str = DEFAULT_BASE_BRANCH
    pr_label: str = DEFAULT_PR_LABEL
    dry_run: bool = False


@dataclass(frozen=True)
class NightlyResult:
    proposals: int
    promoted: int
    held: int
    killed: int
    skipped: bool
    skipped_reason: str = ""
    pr_urls: tuple[str, ...] = ()


def run_nightly(ctx: NightlyContext) -> NightlyResult:
    """Single-pass nightly loop. Returns a structured tally."""
    pause_check = check_manual_pause(ctx.state.is_paused())
    if not pause_check.allowed:
        return _skip(pause_check.reason)
    vix_check = check_vix_blackout(ctx.vix_close)
    if not vix_check.allowed:
        return _skip(vix_check.reason)

    budget = ctx.budget or NightlyBudget()

    proposals = propose_for_all_sleeves(
        ctx.snapshots,
        llm=ctx.llm,
        llm_token_budget=DEFAULT_LLM_TOKEN_BUDGET,
        cap_per_sleeve=DEFAULT_PER_SLEEVE_CAP,
    )
    logger.info("generated %d proposals across %d sleeves", len(proposals), len(ctx.snapshots))

    dispatcher = Dispatcher(
        sweep=ctx.sweep_callable,
        config=DispatchConfig(universe=ctx.universe, folds=ctx.folds),
        budget=budget,
    )

    pr_urls: list[str] = []
    promoted = held = killed = 0
    history = list(ctx.history)

    for hypothesis in proposals:
        lock = ctx.locks.get(hypothesis.sleeve_id, {})
        try:
            sweep = dispatcher.dispatch(hypothesis, current_lock=lock)
        except CostCapExceeded as exc:
            logger.warning("skipping %s: %s", hypothesis.hypothesis_id, exc)
            killed += 1
            ctx.state.append_run(_record(hypothesis, Verdict.SKIPPED, cost=0.0, note=str(exc)))
            continue

        verdict = evaluate_hypothesis(
            hypothesis,
            sweep.df,
            current_lock_params=lock or None,
        )
        artifact_uri = _write_artifact(ctx.state, hypothesis, sweep.df)
        verdict = verdict.model_copy(update={"artifact_uri": artifact_uri})

        if verdict.verdict == Verdict.KILL:
            killed += 1
        elif verdict.verdict == Verdict.HOLD:
            held += 1
        elif verdict.verdict == Verdict.PROMOTE:
            url = _maybe_open_pr(ctx, hypothesis, verdict, lock, history)
            if url:
                pr_urls.append(url)
                promoted += 1
                history.append(_record(hypothesis, Verdict.PROMOTE, cost=sweep.cost_usd, pr_url=url))
            else:
                # Safety blocked the PR; downgrade to HOLD for accounting.
                held += 1

        ctx.state.append_run(
            _record(hypothesis, verdict.verdict, cost=sweep.cost_usd,
                    pr_url=pr_urls[-1] if (verdict.verdict == Verdict.PROMOTE and pr_urls) else None)
        )

    return NightlyResult(
        proposals=len(proposals),
        promoted=promoted,
        held=held,
        killed=killed,
        skipped=False,
        pr_urls=tuple(pr_urls),
    )


def _skip(reason: str) -> NightlyResult:
    logger.warning("nightly run skipped: %s", reason)
    return NightlyResult(0, 0, 0, 0, skipped=True, skipped_reason=reason)


def _record(
    hypothesis: Hypothesis,
    verdict: Verdict,
    *,
    cost: float,
    note: str = "",
    pr_url: str | None = None,
) -> RunRecord:
    return RunRecord(
        sleeve_id=hypothesis.sleeve_id,
        hypothesis_id=hypothesis.hypothesis_id,
        verdict=verdict,
        pr_url=pr_url,
        cost_usd=cost,
        metadata={"source": hypothesis.source.value, "note": note},
    )


def _write_artifact(
    state: HypothesisState,
    hypothesis: Hypothesis,
    df: Any,
) -> str | None:
    try:
        body = df.to_csv(index=False).encode() if hasattr(df, "to_csv") else b""
        if not body:
            return None
        key = f"hypothesis/{hypothesis.sleeve_id}/{utc_now_iso()}-{hypothesis.hypothesis_id}.csv"
        return state.write_artifact(key, body, content_type="text/csv")
    except Exception as exc:  # noqa: BLE001
        logger.warning("artifact write failed for %s: %s", hypothesis.hypothesis_id, exc)
        return None


def _maybe_open_pr(
    ctx: NightlyContext,
    hypothesis: Hypothesis,
    verdict: HypothesisVerdict,
    lock: dict[str, Any],
    history: list[RunRecord],
) -> str | None:
    decision = can_open_pr(
        hypothesis,
        history=history,
        blackout_sleeves=ctx.blackout_sleeves,
    )
    if not decision.allowed:
        logger.warning("PR blocked for %s: %s", hypothesis.hypothesis_id, decision.reason)
        return None
    if ctx.dry_run:
        logger.info("[dry-run] would open PR for %s", hypothesis.hypothesis_id)
        return None
    artifact = build_pr_artifact(
        hypothesis, verdict, current_lock=lock, artifact_uri=verdict.artifact_uri
    )
    return open_pr(
        artifact,
        backend=ctx.pr_backend,
        repo=ctx.repo,
        base=ctx.base_branch,
        label=ctx.pr_label,
    )


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _build_default_pr_backend() -> PRBackend:  # pragma: no cover
    try:
        return PyGithubBackend()
    except Exception as exc:  # noqa: BLE001
        logger.warning("PyGithub unavailable (%s); falling back to gh CLI", exc)
        return GHCliBackend()


def _build_default_llm() -> LLMClient | None:  # pragma: no cover
    if not os.environ.get("ANTHROPIC_API_KEY"):
        return None
    try:
        return AnthropicLLM()
    except Exception as exc:  # noqa: BLE001
        logger.warning("LLM client unavailable: %s", exc)
        return None


def main(argv: Sequence[str] | None = None) -> int:  # pragma: no cover
    parser = argparse.ArgumentParser(prog="hypothesis-nightly")
    parser.add_argument("--dry-run", action="store_true", help="propose + evaluate, no PR")
    parser.add_argument("--repo", default=os.environ.get("GITHUB_REPO", "CharlesC63/optionsr-platform"))
    parser.add_argument("--base", default=DEFAULT_BASE_BRANCH)
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, stream=sys.stderr,
                        format="%(asctime)s %(levelname)s %(name)s %(message)s")

    # Production assembly is wired in the Batch entrypoint container.
    # We only get here when the loop is invoked locally, in which case
    # the caller is responsible for providing a NightlyContext via env.
    logger.info("hypothesis-nightly invoked: dry_run=%s repo=%s", args.dry_run, args.repo)
    logger.info(
        "Production NightlyContext is assembled by the Batch container; "
        "this CLI is the entrypoint, not the wiring."
    )
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
