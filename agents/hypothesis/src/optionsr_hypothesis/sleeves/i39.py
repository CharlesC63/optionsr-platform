"""Sleeve I39 — 39-Minute Intraday (index-ETF scalper).

Implements Sleeve Research Plan v1 §I39 (and the Sleeve-I39 fine-tune
ship memo, ``optionsr_logs/reviews/2026-05-01_sleeve_i39_fine_tune.md``).

Two sub-modes per the activation table:

| Sub-mode      | Activating regime                                  | Strategy        | Term  |
|---------------|----------------------------------------------------|-----------------|-------|
| Directional   | ``gex == "negative"`` & ``vol ∈ {normal, elev}``   | long-call/put   | 0 DTE |
| VWAP fade     | ``gex == "positive"`` & ``vol == "normal"``        | debit spread    | 1 DTE |

Universe is restricted to index ETFs (SPY, QQQ); SPY is preferred at
rank 1 because of materially higher options ADV / tighter bid-ask.

Lock-12 risk-off gating
-----------------------

The agent forwards regime-context allocation overrides into
:attr:`MarketState.sleeve_overrides`. I39 is the first sleeve to
*actually* consume that field (per the Lock-12 decision — see
``optionsr_logs/decisions/2026-05-01_b3_locks_7_to_12.md``). The rules:

* ``sleeve_overrides["I39"] <= 0.0`` — defensive empty result. The
  dispatcher also pauses the sleeve, but we honour it ourselves so a
  malformed dispatcher state cannot accidentally emit live candidates.
* ``0.0 < sleeve_overrides["I39"] <= 0.75`` — *risk-off active*:
  candidate count drops from :data:`MAX_CANDIDATES_DEFAULT` to
  :data:`MAX_CANDIDATES_RISK_OFF`, and ``kelly_fraction`` is haircut by
  :data:`RISK_OFF_KELLY_HAIRCUT` (preserving the schema regex via
  ``Decimal.quantize``).
* ``sleeve_overrides["I39"] > 0.75`` *or* unset — full size, full count.

Only ``kelly_fraction`` is haircut. EV and ``p_win_base`` are
signal-quality numbers — Risk is the right place to convert allocation
overrides into contract counts. Haircutting ``kelly_fraction`` lets
Risk's existing sizing machinery do the math without any new code path.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

from optionsr_hypothesis.candidates import Candidate, LegHint, fmt_decimal
from optionsr_hypothesis.sleeves._stub_factory import build_stub_candidate
from optionsr_hypothesis.sleeves.base import (
    MarketState,
    RegimeBands,
    SleeveScanner,
    SleeveScanResult,
)

# ---------------------------------------------------------------------------
# Module-level constants — the Lock-12 risk-off contract
# ---------------------------------------------------------------------------

#: Index-ETF universe per Sleeve Plan §I39. SPY ranks first by liquidity.
ELIGIBLE_UNDERLYINGS: tuple[str, ...] = ("SPY", "QQQ")

#: Candidate count when no risk-off override is in effect.
MAX_CANDIDATES_DEFAULT: int = 2

#: Candidate count when a risk-off override is in effect.
MAX_CANDIDATES_RISK_OFF: int = 1

#: Lock-12 risk-off threshold. Override values strictly greater than this
#: are treated as "no haircut"; values in (0, threshold] trigger the
#: 25% reduction; values <= 0 short-circuit to an empty result.
RISK_OFF_THRESHOLD: float = 0.75

#: Multiplier applied to ``kelly_fraction`` when risk-off is active.
RISK_OFF_KELLY_HAIRCUT: Decimal = Decimal("0.75")

#: Live-trade tier — directional vs vwap-fade differ so Risk's sizing
#: tier selector can distinguish them.
_N_LIVE_TRADES_DIRECTIONAL: int = 250
_N_LIVE_TRADES_VWAP_FADE: int = 150

Mode = Literal["directional", "vwap_fade"]


def _mode_for(regime: RegimeBands) -> Mode | None:
    """Return the I39 sub-mode activated by *regime*, or None.

    Mirrors the activation table in the module docstring. Wildcards on
    ``trend`` and ``breadth`` are honoured because the entry rules only
    consume ``vol_level`` and ``gex``.
    """
    if regime.gex == "negative" and regime.vol_level in {"normal", "elevated"}:
        return "directional"
    if regime.gex == "positive" and regime.vol_level == "normal":
        return "vwap_fade"
    return None


def _filter_universe(universe: tuple[str, ...]) -> list[str]:
    """Return *universe* filtered to ETFs in :data:`ELIGIBLE_UNDERLYINGS`,
    ordered with SPY before QQQ regardless of input ordering."""
    seen: set[str] = set()
    deduped: list[str] = []
    for sym in universe:
        if sym in ELIGIBLE_UNDERLYINGS and sym not in seen:
            seen.add(sym)
            deduped.append(sym)
    # Stable preference: SPY first, then QQQ. (Same ordering as
    # ELIGIBLE_UNDERLYINGS — sort by index.)
    deduped.sort(key=ELIGIBLE_UNDERLYINGS.index)
    return deduped


def _is_risk_off(overrides_value: float | None) -> bool:
    """Return True iff *overrides_value* is in ``(0, RISK_OFF_THRESHOLD]``."""
    if overrides_value is None:
        return False
    return 0.0 < float(overrides_value) <= RISK_OFF_THRESHOLD


def _haircut_kelly(kelly_str: str | None) -> str | None:
    """Apply the Lock-12 25% kelly haircut, quantising back to 4 places."""
    if kelly_str is None:
        return None
    raw = Decimal(kelly_str) * RISK_OFF_KELLY_HAIRCUT
    return fmt_decimal(raw, places=4)


@dataclass(frozen=True)
class SleeveI39:
    """39-minute intraday scanner — index-ETF directional + VWAP fade."""

    id: str = "I39"
    applicable_regimes: tuple[RegimeBands, ...] = (
        # Directional sub-mode — negative GEX, normal/elevated vol.
        RegimeBands(trend="any", vol_level="normal", breadth="any", gex="negative"),
        RegimeBands(trend="any", vol_level="elevated", breadth="any", gex="negative"),
        # VWAP fade sub-mode — positive GEX, normal vol.
        RegimeBands(trend="any", vol_level="normal", breadth="any", gex="positive"),
    )

    # ------------------------------------------------------------------
    # Candidate builders
    # ------------------------------------------------------------------

    def _build_directional(
        self,
        *,
        underlying: str,
        rank: int,
        trend: str,
        features_payload: object,
    ) -> Candidate:
        """0 DTE long-call (or long-put on bear/strong_down trend)."""
        bear = trend in {"bear", "strong_down"}
        right: Literal["C", "P"] = "P" if bear else "C"
        strategy: Literal["long_call", "long_put"] = "long_put" if bear else "long_call"
        legs = (LegHint(right=right, action="buy", strike_hint="ATM", ratio=1),)
        return build_stub_candidate(
            sleeve_id=self.id,
            underlying=underlying,
            rank=rank,
            strategy_type=strategy,
            target_dte=0,
            legs=legs,
            features=None,
            seed=f"I39|directional|{underlying}|{rank}",
            n_live_trades=_N_LIVE_TRADES_DIRECTIONAL,
        )

    def _build_vwap_fade(
        self,
        *,
        underlying: str,
        rank: int,
        features_payload: object,
    ) -> Candidate:
        """1 DTE 2-leg debit spread (call vertical for ATM fade)."""
        legs = (
            LegHint(right="C", action="buy", strike_hint="ATM", ratio=1),
            LegHint(right="C", action="sell", strike_hint="OTM_1", ratio=1),
        )
        return build_stub_candidate(
            sleeve_id=self.id,
            underlying=underlying,
            rank=rank,
            strategy_type="debit_spread",
            target_dte=1,
            legs=legs,
            features=None,
            seed=f"I39|vwap_fade|{underlying}|{rank}",
            n_live_trades=_N_LIVE_TRADES_VWAP_FADE,
        )

    # ------------------------------------------------------------------
    # Public scan entry point
    # ------------------------------------------------------------------

    def scan(self, state: MarketState) -> SleeveScanResult:
        # Lock-12 defensive gate: a 0.0 (or negative) override pauses
        # this scanner regardless of the dispatcher's status flag.
        override = state.sleeve_overrides.get(self.id)
        if override is not None and float(override) <= 0.0:
            return SleeveScanResult()

        mode = _mode_for(state.regime)
        if mode is None:
            return SleeveScanResult()

        symbols = _filter_universe(state.universe)
        if not symbols:
            return SleeveScanResult()

        risk_off = _is_risk_off(override)
        cap = MAX_CANDIDATES_RISK_OFF if risk_off else MAX_CANDIDATES_DEFAULT
        symbols = symbols[:cap]

        candidates: list[Candidate] = []
        for idx, symbol in enumerate(symbols):
            rank = idx + 1
            features_payload = state.features.get(symbol)
            if mode == "directional":
                cand = self._build_directional(
                    underlying=symbol,
                    rank=rank,
                    trend=state.regime.trend,
                    features_payload=features_payload,
                )
            else:
                cand = self._build_vwap_fade(
                    underlying=symbol,
                    rank=rank,
                    features_payload=features_payload,
                )
            if risk_off:
                cand = cand.model_copy(
                    update={"kelly_fraction": _haircut_kelly(cand.kelly_fraction)}
                )
            candidates.append(cand)

        return SleeveScanResult(candidates=tuple(candidates))


SCANNER: SleeveScanner = SleeveI39()


__all__ = [
    "ELIGIBLE_UNDERLYINGS",
    "MAX_CANDIDATES_DEFAULT",
    "MAX_CANDIDATES_RISK_OFF",
    "RISK_OFF_KELLY_HAIRCUT",
    "RISK_OFF_THRESHOLD",
    "SCANNER",
    "SleeveI39",
    "_mode_for",
]
