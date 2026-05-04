"""Scanner: ``earnings_drift`` — pre/post-earnings drift candidates.

Master Plan v2 §5.8 thesis: post-earnings announcement drift (PEAD) is
the most-replicated cross-sectional anomaly. We pull the Benzinga
earnings calendar (via Massive partner endpoint) for the lookahead and
recent windows, rank pre-earnings names by *days-to-event* (closer is
hotter for straddle/strangle sleeves) and post-earnings names by EPS
surprise magnitude (drift candidates).

Two modes via ``params['mode']``:

* ``"pre"``  — upcoming events; score = ``1 / (days_to_event + 0.5)``.
* ``"post"`` — recent events;    score = abs(eps_surprise) * (1 + max(eps_surprise, 0)).

Data dependency: Massive Benzinga ``/benzinga/v1/earnings``.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any, ClassVar

from optionsr_service_scanner_optionsr.scanners._helpers import (
    now_utc,
    rank_rows,
    to_float,
)
from optionsr_service_scanner_optionsr.scanners.base import (
    ScanContext,
    register,
)
from optionsr_service_scanner_optionsr.schemas import ParamSpec, ScanResult


def _parse_date(value: Any) -> date | None:
    if value is None or value == "":
        return None
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if isinstance(value, datetime):
        return value.date()
    text = str(value)[:10]
    try:
        return datetime.strptime(text, "%Y-%m-%d").replace(tzinfo=UTC).date()
    except ValueError:
        return None


def _eps_surprise(row: dict[str, Any]) -> float | None:
    """Compute (actual - estimate) / |estimate|; returns None if unusable."""
    actual = row.get("eps_actual")
    estimate = row.get("eps_estimate")
    if actual is None or estimate is None or actual == "" or estimate == "":
        return None
    a = to_float(actual)
    e = to_float(estimate)
    if abs(e) < 1e-9:
        return None
    return (a - e) / abs(e)


@register
class EarningsDriftScanner:
    id: ClassVar[str] = "earnings_drift"
    title: ClassVar[str] = "Earnings Drift Candidates"
    thesis: ClassVar[str] = (
        "Pre- and post-earnings drift candidates from the Benzinga calendar — "
        "straddle / strangle setups pre-print, PEAD sleeves post-print per §5.8."
    )
    data_dependencies: ClassVar[tuple[str, ...]] = (
        "Massive (Benzinga partner) /benzinga/v1/earnings",
    )
    param_spec: ClassVar[tuple[ParamSpec, ...]] = (
        ParamSpec(
            name="mode",
            type="str",
            default="pre",
            description="'pre' (upcoming) or 'post' (recent surprises).",
        ),
        ParamSpec(
            name="window_days",
            type="int",
            default=7,
            description="Lookahead (pre) or lookback (post) window in days.",
        ),
        ParamSpec(
            name="reference_date",
            type="str",
            default=None,
            description="ISO date used as 'today' for deterministic tests.",
        ),
    )

    async def run(self, ctx: ScanContext) -> list[ScanResult]:
        mode = str(ctx.params.get("mode") or "pre").lower()
        window = int(ctx.params.get("window_days") or 7)
        ref_param = ctx.params.get("reference_date")
        reference: date
        if isinstance(ref_param, str) and ref_param:
            parsed = _parse_date(ref_param)
            reference = parsed or now_utc().date()
        else:
            reference = now_utc().date()

        if mode == "post":
            date_gte = reference.toordinal() - window
            date_lte = reference.toordinal()
        else:
            date_gte = reference.toordinal()
            date_lte = reference.toordinal() + window

        gte_str = date.fromordinal(date_gte).isoformat()
        lte_str = date.fromordinal(date_lte).isoformat()

        try:
            entries = await ctx.benzinga.earnings_calendar(
                date_gte=gte_str, date_lte=lte_str, limit=500
            )
        except Exception:
            return []

        rows: list[tuple[str, float, dict[str, float], dict[str, str]]] = []
        for entry in entries:
            ticker = str(entry.get("ticker") or entry.get("symbol") or "").upper()
            if not ticker:
                continue
            event_date = _parse_date(entry.get("date") or entry.get("report_date"))
            if event_date is None:
                continue
            if mode == "pre":
                days_to_event = (event_date - reference).days
                if days_to_event < 0 or days_to_event > window:
                    continue
                score = 1.0 / (days_to_event + 0.5)
                breakdown = {
                    "days_to_event": float(days_to_event),
                    "event_date_ord": float(event_date.toordinal()),
                }
            else:
                surprise = _eps_surprise(entry)
                if surprise is None:
                    continue
                days_since = (reference - event_date).days
                if days_since < 0 or days_since > window:
                    continue
                score = abs(surprise) * (1.0 + max(surprise, 0.0))
                breakdown = {
                    "eps_surprise": surprise,
                    "days_since_event": float(days_since),
                }
            rows.append((ticker, score, breakdown, {}))
        return rank_rows(rows, descending=True)
