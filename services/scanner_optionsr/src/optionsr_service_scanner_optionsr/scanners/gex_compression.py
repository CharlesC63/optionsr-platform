"""Scanner: ``gex_compression`` — tickers near zero-gamma flip.

Master Plan v2 §5.8 thesis: dealer gamma changes sign at the *flip*
strike. When spot is hugging that strike, hedging flow turns from
mean-reverting (long-gamma) to trend-amplifying (short-gamma); a tight
flip-distance flags candidates where small price moves trigger
outsized realised vol.

Score formula (deterministic, monotone better-when-larger)::

    distance_pct = abs(spot - flip_strike) / spot
    score        = 1.0 / (distance_pct + 1e-4)

Ties broken alphabetically by ticker (see ``_helpers.rank_rows``).

Data dependency: UW ``/api/stock/{ticker}/spot-exposures/strike``.
"""

from __future__ import annotations

from typing import Any, ClassVar

from optionsr_service_scanner_optionsr.scanners._helpers import (
    rank_rows,
    to_float,
)
from optionsr_service_scanner_optionsr.scanners.base import (
    ScanContext,
    register,
)
from optionsr_service_scanner_optionsr.schemas import ParamSpec, ScanResult


@register
class GexCompressionScanner:
    id: ClassVar[str] = "gex_compression"
    title: ClassVar[str] = "GEX Compression"
    thesis: ClassVar[str] = (
        "Tickers whose spot is closest to the dealer zero-gamma flip strike — "
        "sign-flip candidates where hedging dynamics switch from damping to amplifying."
    )
    data_dependencies: ClassVar[tuple[str, ...]] = ("UW /api/stock/{ticker}/spot-exposures/strike",)
    param_spec: ClassVar[tuple[ParamSpec, ...]] = (
        ParamSpec(
            name="universe",
            type="list[str]",
            default=None,
            description="Optional override of the default ticker universe.",
        ),
    )

    @staticmethod
    def _flip_strike(rows: list[dict[str, Any]]) -> tuple[float, float] | None:
        """Return ``(flip_strike, spot)`` from a strike-resolved GEX payload.

        The flip strike is the strike at which net gamma exposure crosses
        zero; we approximate by linearly interpolating between the two
        adjacent strikes whose ``total_gamma`` (or ``net_gamma``) values
        bracket zero.
        """
        triples: list[tuple[float, float, float]] = []
        spot: float = 0.0
        for r in rows:
            strike = to_float(r.get("strike") or r.get("price"))
            net = to_float(
                r.get("total_gamma") or r.get("net_gamma") or r.get("gamma") or r.get("gex")
            )
            sp = to_float(r.get("price") or r.get("spot"))
            if sp > 0.0:
                spot = sp
            if strike <= 0.0:
                continue
            triples.append((strike, net, sp))
        if not triples or spot <= 0.0:
            return None
        triples.sort(key=lambda t: t[0])
        for i in range(len(triples) - 1):
            k0, g0, _ = triples[i]
            k1, g1, _ = triples[i + 1]
            if g0 == 0.0:
                return (k0, spot)
            if (g0 < 0.0) != (g1 < 0.0) and (g1 - g0) != 0.0:
                # linear interpolation across the sign change
                alpha = -g0 / (g1 - g0)
                return (k0 + alpha * (k1 - k0), spot)
        # No sign change observed; fall back to the strike with the
        # smallest absolute net gamma so the scanner still produces a
        # deterministic, defensible answer.
        nearest = min(triples, key=lambda t: abs(t[1]))
        return (nearest[0], spot)

    async def run(self, ctx: ScanContext) -> list[ScanResult]:
        universe_param = ctx.params.get("universe")
        if isinstance(universe_param, list | tuple):
            universe = tuple(str(t).upper() for t in universe_param)
        elif isinstance(universe_param, str) and universe_param:
            universe = tuple(t.strip().upper() for t in universe_param.split(",") if t.strip())
        else:
            universe = ctx.universe
        rows: list[tuple[str, float, dict[str, float], dict[str, str]]] = []
        for ticker in universe:
            try:
                payload = await ctx.uw.spot_gex_by_strike(ticker)
            except Exception:
                continue
            data = payload if isinstance(payload, list) else []
            flip = self._flip_strike(data)
            if flip is None:
                continue
            flip_strike, spot = flip
            distance_pct = abs(spot - flip_strike) / spot if spot > 0 else 1.0
            score = 1.0 / (distance_pct + 1e-4)
            rows.append(
                (
                    ticker,
                    score,
                    {
                        "flip_strike": flip_strike,
                        "spot": spot,
                        "distance_pct": distance_pct,
                    },
                    {"gex_panel": f"/panels/m01?ticker={ticker}"},
                )
            )
        return rank_rows(rows, descending=True)
