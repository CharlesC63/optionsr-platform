"""Kill-switch checks for the Hypothesis Agent.

This module is the last line of defence between an automated proposal and
a pull request that humans will see. Every gate here is conservative on
purpose — the agent should refuse to propose more often than it should
sneak a bad change through. Reviewers must be confident that any proposal
that reaches the PR queue has cleared every check below.

Static rules enforced here:

1. Mutable-param allowlist per sleeve. Gate thresholds (Sharpe / MaxDD /
   PF / hit / OOS / sample) are NOT mutable and any attempt to alter them
   is a hard reject.
2. PR-rate caps. ≤3 promotions per sleeve per rolling 7d, ≤8 globally.
3. Cooling period. ≥14d between promotions on the same sleeve.
4. Earnings blackout. Sleeve-specific blackout windows (loaded from config).
5. VIX regime gate. Skip the entire night if VIX > 35.
6. Audit-trail enforcement. Every decision must be persistable to
   ``optionsr-hypothesis-runs`` before a PR is opened.
7. Manual pause flag. A row with ``run_id="PAUSE"`` halts the loop.

Real-kernel re-sweep is deferred. Until that lands, every promotion is
labelled `synthetic-kernel` in the PR body and audit row so reviewers
know the limitation.
"""

from __future__ import annotations

import datetime
import logging
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Final

from optionsr_hypothesis.models import Hypothesis, RunRecord, Verdict, utc_now

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants — copy-pasting these from the runbook so a careless edit here
# is visible in code review.
# ---------------------------------------------------------------------------

MAX_PRS_PER_SLEEVE_7D: Final[int] = 3
MAX_PRS_GLOBAL_7D: Final[int] = 8
COOLING_PERIOD_DAYS: Final[int] = 14
VIX_BLACKOUT_CEILING: Final[float] = 35.0

# Param names that the agent is forbidden from proposing changes to. These
# are the *gate-shaped* knobs — the operator must move them, not the
# nightly loop. Sleeves can also declare extra forbidden keys via the
# allowlist below; this list is the universal floor.
GATE_THRESHOLD_KEYS: Final[frozenset[str]] = frozenset(
    {
        "sharpe_floor",
        "profit_factor_floor",
        "hit_rate_floor",
        "max_dd_ceiling",
        "min_trades",
        "param_robustness_k",
        "param_robustness_n",
        "regime_sharpe_floor",
        "oos_is_floor",
        "kelly_tier",
        "per_name_risk_pct",
        "per_day_risk_pct",
    }
)

# Per-sleeve mutable params. Anything outside this set is rejected.
# These mirror the Sleeve Research Plan v1 param coordinates that have
# been validated as safe-to-perturb.
SLEEVE_MUTABLE_PARAMS: Final[dict[str, frozenset[str]]] = {
    "A": frozenset({"lookback", "ema_fib_variant", "ensemble_agreement_pct"}),
    "A2": frozenset({"lookback", "ema_fib_variant", "ensemble_agreement_pct"}),
    "B1": frozenset({"lookback", "ema_fib_variant", "dip_pct"}),
    "B3": frozenset({"lookback", "component_weights", "capitulation_z"}),
    "B4": frozenset({"breakout_lookback", "volume_mult"}),
    "MR": frozenset({"lookback", "rsi_lower", "rsi_upper", "bb_period"}),
    "QB": frozenset({"lookback", "rsi_upper", "bb_period"}),
    "0DTE": frozenset({"entry_window_minutes", "defensive_sigma"}),
    "I39": frozenset({"dte_low", "dte_high", "delta_select"}),
    "I78": frozenset({"dte_low", "dte_high", "delta_select"}),
    "D": frozenset({"dte_low", "dte_high", "delta_select", "premium_floor_bps"}),
    "M": frozenset({"otm_band_low", "otm_band_high", "vix_term_threshold"}),
}

KERNEL_LIMITATION_NOTE: Final[str] = (
    "synthetic-kernel: Modal sweeps run against the deterministic synthetic "
    "kernel until the real-kernel cutover (post-Wave-J). Reviewers must treat "
    "Sharpe and PnL as relative-rank signals, not absolute estimates."
)


# ---------------------------------------------------------------------------
# Result types
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SafetyDecision:
    allowed: bool
    reason: str

    @classmethod
    def ok(cls, reason: str = "passed") -> "SafetyDecision":
        return cls(True, reason)

    @classmethod
    def block(cls, reason: str) -> "SafetyDecision":
        return cls(False, reason)


# ---------------------------------------------------------------------------
# Pre-flight: VIX regime + manual pause
# ---------------------------------------------------------------------------


def check_vix_blackout(vix_close: float | None) -> SafetyDecision:
    """Refuse the run if VIX > 35 — do not introduce new params under stress."""
    if vix_close is None:
        return SafetyDecision.block("VIX close unavailable; refusing to run")
    if vix_close > VIX_BLACKOUT_CEILING:
        return SafetyDecision.block(
            f"VIX={vix_close:.2f} exceeds blackout ceiling {VIX_BLACKOUT_CEILING}"
        )
    return SafetyDecision.ok(f"VIX={vix_close:.2f} within tolerance")


def check_manual_pause(paused: bool) -> SafetyDecision:
    if paused:
        return SafetyDecision.block("manual pause flag set in optionsr-hypothesis-runs")
    return SafetyDecision.ok()


# ---------------------------------------------------------------------------
# Per-hypothesis: param allowlist
# ---------------------------------------------------------------------------


def check_param_allowlist(hypothesis: Hypothesis) -> SafetyDecision:
    """Reject any proposal that touches a gate threshold or a non-allowlisted key."""
    sleeve = hypothesis.sleeve_id
    allowed = SLEEVE_MUTABLE_PARAMS.get(sleeve)
    if allowed is None:
        return SafetyDecision.block(f"sleeve '{sleeve}' has no mutable-param allowlist")

    proposed_keys = set(hypothesis.param_delta.keys())

    forbidden_hits = proposed_keys & GATE_THRESHOLD_KEYS
    if forbidden_hits:
        return SafetyDecision.block(
            f"proposal touches gate thresholds: {sorted(forbidden_hits)}"
        )

    out_of_allowlist = proposed_keys - allowed
    if out_of_allowlist:
        return SafetyDecision.block(
            f"proposal touches non-mutable keys for sleeve {sleeve}: "
            f"{sorted(out_of_allowlist)}"
        )

    return SafetyDecision.ok()


# ---------------------------------------------------------------------------
# Rate limits + cooling period
# ---------------------------------------------------------------------------


def _within_window(record: RunRecord, *, days: int, now: datetime.datetime) -> bool:
    try:
        ts = datetime.datetime.fromisoformat(record.created_at)
    except ValueError:
        logger.warning("malformed created_at on %s; treating as within window", record.run_id)
        return True
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=datetime.UTC)
    return (now - ts) <= datetime.timedelta(days=days)


def _promoted(record: RunRecord) -> bool:
    return record.verdict == Verdict.PROMOTE


def check_rate_limits(
    sleeve_id: str,
    history: Iterable[RunRecord],
    *,
    now: datetime.datetime | None = None,
    sleeve_cap: int = MAX_PRS_PER_SLEEVE_7D,
    global_cap: int = MAX_PRS_GLOBAL_7D,
) -> SafetyDecision:
    """Enforce ≤sleeve_cap PRs/sleeve/7d and ≤global_cap PRs/7d."""
    now = now or utc_now()
    history = list(history)
    recent_promotes = [r for r in history if _promoted(r) and _within_window(r, days=7, now=now)]
    sleeve_promotes = [r for r in recent_promotes if r.sleeve_id == sleeve_id]
    if len(sleeve_promotes) >= sleeve_cap:
        return SafetyDecision.block(
            f"sleeve {sleeve_id} has {len(sleeve_promotes)} PRs in last 7d (cap={sleeve_cap})"
        )
    if len(recent_promotes) >= global_cap:
        return SafetyDecision.block(
            f"global PR rate {len(recent_promotes)} in last 7d (cap={global_cap})"
        )
    return SafetyDecision.ok()


def check_cooling_period(
    sleeve_id: str,
    history: Iterable[RunRecord],
    *,
    now: datetime.datetime | None = None,
    days: int = COOLING_PERIOD_DAYS,
) -> SafetyDecision:
    """No PR within ``days`` of the last promotion on the same sleeve."""
    now = now or utc_now()
    for r in history:
        if r.sleeve_id != sleeve_id or not _promoted(r):
            continue
        if _within_window(r, days=days, now=now):
            return SafetyDecision.block(
                f"sleeve {sleeve_id} cooling: PR {r.run_id} within last {days}d"
            )
    return SafetyDecision.ok()


# ---------------------------------------------------------------------------
# Earnings blackout
# ---------------------------------------------------------------------------


def check_earnings_blackout(
    sleeve_id: str,
    blackout_sleeves: Iterable[str],
) -> SafetyDecision:
    if sleeve_id in set(blackout_sleeves):
        return SafetyDecision.block(f"sleeve {sleeve_id} in earnings-season blackout")
    return SafetyDecision.ok()


# ---------------------------------------------------------------------------
# Composite check — call this from the dispatcher before opening a PR
# ---------------------------------------------------------------------------


def can_open_pr(
    hypothesis: Hypothesis,
    *,
    history: Iterable[RunRecord],
    blackout_sleeves: Iterable[str],
    now: datetime.datetime | None = None,
) -> SafetyDecision:
    """Composite gate. Short-circuits on the first failing check."""
    history = list(history)
    for check in (
        check_param_allowlist(hypothesis),
        check_earnings_blackout(hypothesis.sleeve_id, blackout_sleeves),
        check_rate_limits(hypothesis.sleeve_id, history, now=now),
        check_cooling_period(hypothesis.sleeve_id, history, now=now),
    ):
        if not check.allowed:
            return check
    return SafetyDecision.ok("all PR safety checks passed")
