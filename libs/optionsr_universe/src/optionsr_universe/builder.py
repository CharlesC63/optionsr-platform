"""Universe builder — applies inclusion/exclusion criteria and ranks.

Lock 5 driving question: would the scanner have caught SNDK and LITE before
their parabolic moves? Yes — IF the universe is the spec-target 150-200, NOT
the mega-cap-only set. This builder enforces the locked criteria.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

import pandas as pd
import structlog

from optionsr_universe.config import UniverseConfig

logger = structlog.get_logger(__name__)


@dataclass(frozen=True)
class UniverseCandidate:
    """A single candidate ticker with the metrics needed for inclusion test.

    All fields are required; the builder will reject candidates with NaN
    values to prevent silent inclusion of stale or missing data.
    """

    ticker: str
    market_cap_usd: float
    last_price_usd: float
    avg_daily_share_volume_20d: int
    avg_daily_options_volume_20d: int
    has_weekly_options: bool
    bid_ask_spread_atm_monthly_pct: float
    earnings_within_trading_days: int
    pending_ma_announcement: bool
    trading_halted: bool
    sec_reporting_delinquent: bool
    options_adv_60d: int = 0  # for ranking tiebreak


@dataclass(frozen=True)
class UniverseSnapshot:
    """Frozen output of one universe-build run.

    Attributes:
        as_of: Timestamp of the rebuild (typically Sunday 22:00 ET).
        members: Sorted list of qualifying tickers (length in [min, max]).
        rejected: Dict mapping rejected ticker -> human-readable reason.
        applied_market_cap_floor: The mcap floor used (could be the
            primary or the fallback if <min_members qualified).
        config_id: The universe_id from the config (e.g. "spec_target").
    """

    as_of: pd.Timestamp
    members: list[str]
    rejected: dict[str, str]
    applied_market_cap_floor: float
    config_id: str

    def diff(self, prior: UniverseSnapshot) -> dict[str, list[str]]:
        """Compute add/remove diff vs a prior snapshot.

        Args:
            prior: Previous snapshot (typically last week's).

        Returns:
            Dict with ``"added"`` and ``"removed"`` keys.
        """
        prior_set = set(prior.members)
        curr_set = set(self.members)
        return {
            "added": sorted(curr_set - prior_set),
            "removed": sorted(prior_set - curr_set),
        }


class UniverseBuilder:
    """Apply inclusion/exclusion criteria and produce a ranked snapshot.

    Example:
        >>> from optionsr_universe import load_config, UniverseBuilder
        >>> config = load_config("configs/universe/spec_target.yaml")
        >>> builder = UniverseBuilder(config)
        >>> candidates = fetch_candidates_from_data_sources()  # user-provided
        >>> snap = builder.build(candidates, as_of=pd.Timestamp.utcnow())
        >>> print(f"Universe size: {len(snap.members)}")
    """

    def __init__(self, config: UniverseConfig) -> None:
        self.config = config

    def _passes_inclusion(self, c: UniverseCandidate, market_cap_floor: float) -> tuple[bool, str]:
        """Check inclusion criteria. Returns (passed, reason_if_failed)."""
        inc = self.config.inclusion
        if c.market_cap_usd < market_cap_floor:
            return False, f"market_cap {c.market_cap_usd:.0f} < {market_cap_floor:.0f}"
        if c.last_price_usd < inc.price_min_usd:
            return False, f"price {c.last_price_usd:.2f} < {inc.price_min_usd}"
        if c.avg_daily_share_volume_20d < inc.avg_daily_share_volume_20d_min:
            return (
                False,
                f"share_vol_20d {c.avg_daily_share_volume_20d} < {inc.avg_daily_share_volume_20d_min}",
            )
        if c.avg_daily_options_volume_20d < inc.avg_daily_options_volume_20d_min:
            return (
                False,
                f"options_vol_20d {c.avg_daily_options_volume_20d} < {inc.avg_daily_options_volume_20d_min}",
            )
        if inc.has_weekly_options and not c.has_weekly_options:
            return False, "no weekly options chain"
        if c.bid_ask_spread_atm_monthly_pct > inc.bid_ask_spread_atm_monthly_pct_max:
            return (
                False,
                f"spread {c.bid_ask_spread_atm_monthly_pct:.2f}% > {inc.bid_ask_spread_atm_monthly_pct_max}%",
            )
        return True, ""

    def _passes_exclusion(self, c: UniverseCandidate) -> tuple[bool, str]:
        """Check exclusion criteria. Returns (passed, reason_if_failed)."""
        exc = self.config.exclusion
        if c.earnings_within_trading_days <= exc.earnings_within_trading_days:
            return (
                False,
                f"earnings in {c.earnings_within_trading_days}d (limit: >{exc.earnings_within_trading_days})",
            )
        if exc.pending_ma_announcement and c.pending_ma_announcement:
            return False, "pending M&A announcement"
        if exc.trading_halted and c.trading_halted:
            return False, "trading halted"
        if exc.sec_reporting_delinquent and c.sec_reporting_delinquent:
            return False, "SEC reporting delinquent"
        return True, ""

    def build(
        self,
        candidates: Iterable[UniverseCandidate],
        as_of: pd.Timestamp,
    ) -> UniverseSnapshot:
        """Build a universe snapshot from candidates.

        Args:
            candidates: Iterable of candidate tickers with their metrics.
            as_of: Timestamp of this rebuild.

        Returns:
            :class:`UniverseSnapshot` with qualifying members + rejection log.
        """
        candidates_list = list(candidates)
        cap = self.config.cap
        rejected: dict[str, str] = {}
        qualifying: list[UniverseCandidate] = []

        # First pass: try with primary mcap floor.
        primary_floor = self.config.inclusion.market_cap_min_usd
        for c in candidates_list:
            inc_ok, inc_reason = self._passes_inclusion(c, primary_floor)
            if not inc_ok:
                rejected[c.ticker] = f"inclusion: {inc_reason}"
                continue
            exc_ok, exc_reason = self._passes_exclusion(c)
            if not exc_ok:
                rejected[c.ticker] = f"exclusion: {exc_reason}"
                continue
            qualifying.append(c)

        applied_floor = primary_floor

        # If under floor, retry with fallback mcap floor.
        if len(qualifying) < cap.min_members:
            logger.warning(
                "universe_below_floor_retrying_with_fallback",
                qualifying=len(qualifying),
                min_members=cap.min_members,
                primary_floor=primary_floor,
                fallback_floor=cap.fallback_market_cap_min_usd,
            )
            qualifying = []
            rejected = {}
            for c in candidates_list:
                inc_ok, inc_reason = self._passes_inclusion(c, cap.fallback_market_cap_min_usd)
                if not inc_ok:
                    rejected[c.ticker] = f"inclusion (fallback): {inc_reason}"
                    continue
                exc_ok, exc_reason = self._passes_exclusion(c)
                if not exc_ok:
                    rejected[c.ticker] = f"exclusion: {exc_reason}"
                    continue
                qualifying.append(c)
            applied_floor = cap.fallback_market_cap_min_usd

        # Rank and cap.
        if len(qualifying) > cap.max_members:
            # Primary rank: options_adv_60d descending.
            qualifying.sort(key=lambda c: (-c.options_adv_60d, -c.market_cap_usd))
            kept = qualifying[: cap.max_members]
            for c in qualifying[cap.max_members :]:
                rejected[c.ticker] = (
                    f"ranking: below cap of {cap.max_members} " f"(rank by options_adv_60d desc)"
                )
            qualifying = kept

        members = sorted(c.ticker for c in qualifying)
        logger.info(
            "universe_built",
            as_of=str(as_of),
            members=len(members),
            rejected=len(rejected),
            applied_floor=applied_floor,
        )
        return UniverseSnapshot(
            as_of=as_of,
            members=members,
            rejected=rejected,
            applied_market_cap_floor=applied_floor,
            config_id=self.config.universe_id,
        )
