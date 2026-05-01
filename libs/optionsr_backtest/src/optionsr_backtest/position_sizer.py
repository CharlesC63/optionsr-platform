"""Position sizer — Eighth-Kelly schedule + 4 hard caps.

Locked schedule (``MASTER_LOG.md`` rule 7 + ``003_backtest_design.md`` §4.2):

    trades_completed     fraction
    ---------------------------------
    0     -  100         0.125 x full_kelly
    100   -  250         0.25  x full_kelly
    250   -  500         0.5   x full_kelly
    500   +              0.75  x full_kelly
    Full Kelly is NEVER permitted.

Hard caps (binding override; smaller of all four wins):

    1. $300 per name (absolute, ``MASTER_LOG.md`` rule 15).
    2. 25% per sleeve.
    3. 2% per day.
    4. 1% bankroll per IV-vega point (only binds when the candidate has
       non-zero per-IV-pt vega; otherwise non-binding).

If the resulting size implies less than 1 contract (rounded), the trade
is refused with reason ``size_below_minimum_one_contract``.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

import structlog

logger = structlog.get_logger(__name__)


class KellyTier(str, Enum):
    """Kelly schedule tiers."""

    EIGHTH = "eighth"
    QUARTER = "quarter"
    HALF = "half"
    THREE_QUARTER = "three_quarter"


KELLY_FRACTIONS: dict[KellyTier, float] = {
    KellyTier.EIGHTH: 0.125,
    KellyTier.QUARTER: 0.25,
    KellyTier.HALF: 0.5,
    KellyTier.THREE_QUARTER: 0.75,
}


def kelly_tier_for_trade_count(trades_completed: int) -> KellyTier:
    """Return the Kelly tier permitted at the given trade count.

    Promotion through the tiers also requires Sharpe / DD gates per the
    docs, but the trade-count threshold is the necessary condition. The
    backtest sizer uses trade count alone; the live system layers the
    Sharpe / DD gates on top.
    """
    if trades_completed >= 500:
        return KellyTier.THREE_QUARTER
    if trades_completed >= 250:
        return KellyTier.HALF
    if trades_completed >= 100:
        return KellyTier.QUARTER
    return KellyTier.EIGHTH


@dataclass(frozen=True)
class SizingDecision:
    """Outcome of a sizing call."""

    allowed: bool
    sizing_dollars: float
    kelly_tier: KellyTier
    kelly_fraction: float
    full_kelly_fraction: float
    binding_caps: tuple[str, ...]
    reason: str


@dataclass(frozen=True)
class SizerConfig:
    """Tunable sizer knobs.

    Defaults match Phase 1 docs.
    """

    per_name_usd: float = 300.0
    per_sleeve_pct: float = 0.25
    per_day_pct: float = 0.02
    per_iv_vega_pct: float = 0.01  # 1% of bankroll per IV-vega pt
    min_contract_cost_usd: float = 50.0  # below this, refuse


class PositionSizer:
    """Eighth-Kelly + caps sizer.

    Pure function over (Kelly inputs, portfolio context). Deterministic.

    The full-Kelly fraction for a binary {+W, -L} payoff is

        f_full = (P_win x W - P_loss x L) / (W x L)

    where W and L are dollar-per-unit-bankroll-at-risk gains and losses.
    For Sleeve A long calls with the +60% / -50% triple-barrier, W = 0.6
    and L = 0.5 by default.

    The dollar size suggested by Kelly is

        kelly_dollars = max(0, f_full x tier_multiplier x bankroll)

    The four caps then bind sequentially; the smallest cap wins.
    """

    def __init__(self, config: SizerConfig | None = None) -> None:
        self.config = config or SizerConfig()

    def compute_full_kelly(
        self,
        p_win: float,
        win_payoff_frac: float = 0.60,
        loss_payoff_frac: float = 0.50,
    ) -> float:
        """Return the full-Kelly fraction for the given inputs.

        Args:
            p_win: Modeled win probability ∈ [0, 1].
            win_payoff_frac: Fractional gain on win (0.60 = +60%).
            loss_payoff_frac: Fractional loss on loss (0.50 = -50%).

        Returns:
            f_full ∈ R. Negative or zero values mean the trade has no
            positive edge under the Kelly criterion.
        """
        if not 0.0 <= p_win <= 1.0:
            raise ValueError(f"p_win must be in [0,1], got {p_win}")
        if win_payoff_frac <= 0.0 or loss_payoff_frac <= 0.0:
            raise ValueError("payoff fractions must be > 0")
        p_loss = 1.0 - p_win
        # Standard Kelly for binary payoff: f = (pW - qL) / (W x L)
        numerator = p_win * win_payoff_frac - p_loss * loss_payoff_frac
        denominator = win_payoff_frac * loss_payoff_frac
        return numerator / denominator

    def size(
        self,
        *,
        p_win: float,
        bankroll_usd: float,
        sleeve_exposure_usd: float,
        day_exposure_usd: float,
        position_iv_vega: float,
        trades_completed: int,
        daily_pnl_usd: float = 0.0,
        win_payoff_frac: float = 0.60,
        loss_payoff_frac: float = 0.50,
    ) -> SizingDecision:
        """Run the Kelly schedule + caps.

        Args:
            p_win: Win probability.
            bankroll_usd: Current account equity.
            sleeve_exposure_usd: Existing $ exposure in this sleeve.
            day_exposure_usd: Existing $ exposure opened today.
            position_iv_vega: Per-IV-pt vega for the proposed position.
                Pass 0 if not vega-bearing (sizer cap is then non-binding).
            trades_completed: Number of completed trades (for the
                Kelly-tier gate).
            daily_pnl_usd: Today's running P&L. If P&L breaches the -2%
                daily-halt threshold, the sizer refuses.
            win_payoff_frac, loss_payoff_frac: Triple-barrier fractions.
        """
        cfg = self.config

        # Daily auto-halt at -2% bankroll.
        halt_threshold_usd = cfg.per_day_pct * bankroll_usd
        if daily_pnl_usd <= -halt_threshold_usd:
            return SizingDecision(
                allowed=False,
                sizing_dollars=0.0,
                kelly_tier=kelly_tier_for_trade_count(trades_completed),
                kelly_fraction=0.0,
                full_kelly_fraction=0.0,
                binding_caps=("daily_2pct_halt",),
                reason=(
                    f"Daily auto-halt: P&L {daily_pnl_usd:.2f} ≤ "
                    f"-{halt_threshold_usd:.2f} (2% of {bankroll_usd:.2f})."
                ),
            )

        f_full = self.compute_full_kelly(p_win, win_payoff_frac, loss_payoff_frac)
        if f_full <= 0.0:
            return SizingDecision(
                allowed=False,
                sizing_dollars=0.0,
                kelly_tier=kelly_tier_for_trade_count(trades_completed),
                kelly_fraction=0.0,
                full_kelly_fraction=f_full,
                binding_caps=("kelly_negative_edge",),
                reason="Full-Kelly fraction ≤ 0 (no edge).",
            )

        tier = kelly_tier_for_trade_count(trades_completed)
        tier_mult = KELLY_FRACTIONS[tier]
        kelly_fraction = tier_mult * f_full
        kelly_dollars = max(0.0, kelly_fraction * bankroll_usd)

        # Compute each cap.
        cap_per_name = cfg.per_name_usd
        cap_per_sleeve = max(0.0, cfg.per_sleeve_pct * bankroll_usd - sleeve_exposure_usd)
        cap_per_day = max(0.0, cfg.per_day_pct * bankroll_usd - day_exposure_usd)
        if abs(position_iv_vega) > 0:
            cap_per_vega = (cfg.per_iv_vega_pct * bankroll_usd) / abs(position_iv_vega)
        else:
            cap_per_vega = float("inf")

        caps_by_name = {
            "per_name_$300": cap_per_name,
            "per_sleeve_25pct": cap_per_sleeve,
            "per_day_2pct": cap_per_day,
            "per_iv_vega_1pct": cap_per_vega,
        }

        capped = min(kelly_dollars, *caps_by_name.values())
        capped = max(capped, 0.0)

        binding: list[str] = []
        for name, value in caps_by_name.items():
            if value <= capped + 1e-9 and value < kelly_dollars - 1e-9:
                binding.append(name)

        # Refuse below 1 contract.
        if capped < cfg.min_contract_cost_usd:
            return SizingDecision(
                allowed=False,
                sizing_dollars=0.0,
                kelly_tier=tier,
                kelly_fraction=kelly_fraction,
                full_kelly_fraction=f_full,
                binding_caps=tuple(binding) or ("size_below_minimum_one_contract",),
                reason=(
                    f"Sized at ${capped:.2f}, below minimum contract cost "
                    f"${cfg.min_contract_cost_usd:.2f}."
                ),
            )

        return SizingDecision(
            allowed=True,
            sizing_dollars=capped,
            kelly_tier=tier,
            kelly_fraction=kelly_fraction,
            full_kelly_fraction=f_full,
            binding_caps=tuple(binding),
            reason=(
                f"{tier.value}-Kelly @ {kelly_fraction:.4f} on bankroll "
                f"${bankroll_usd:.2f}; capped at ${capped:.2f}"
                + (f" by {', '.join(binding)}." if binding else " (no cap binding).")
            ),
        )
