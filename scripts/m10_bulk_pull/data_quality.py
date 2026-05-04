"""Post-pull data quality validator.

Walks ``chains_eod`` parquet files for every (ticker, year), runs row-count
plausibility + per-row sanity checks, and writes an HTML report. The report
is intentionally a single self-contained file (no JS deps) so it survives
being copied into Slack or rendered in a browser without the rest of the
repo.
"""

from __future__ import annotations

import html
import math
from dataclasses import dataclass, field
from datetime import date

import pandas as pd

from ._calendar import trading_days, year_bounds
from ._logging import get_logger
from .config import Paths
from .universe import FULL_UNIVERSE

log = get_logger(__name__)


@dataclass
class RowCheck:
    """Single bounds check on a numeric column."""

    column: str
    predicate: str
    fail_count: int = 0


@dataclass
class TickerYearReport:
    ticker: str
    year: int
    rows: int
    expected_min_rows: int
    missing_days: list[date]
    row_checks: list[RowCheck] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return (
            self.rows >= self.expected_min_rows
            and not self.missing_days
            and all(c.fail_count == 0 for c in self.row_checks)
        )


def _expected_rows(ticker: str, year: int) -> int:
    """Lower bound on row count for one (ticker, year).

    A ticker should have at least one row per trading day. The actual
    figure is much larger (hundreds of contracts per day) but we can't
    safely upper-bound — we just want to flag a complete miss.
    """
    days = trading_days(*year_bounds(year))
    # Conservative: at least 1 row per trading day if anything was pulled.
    return len(days)


def _sanity_checks(df: pd.DataFrame) -> list[RowCheck]:
    """Per-row invariants from Master Plan §3.2."""
    checks = [
        RowCheck("gamma", "gamma >= 0"),
        RowCheck("delta", "abs(delta) <= 1"),
        RowCheck("iv", "0 < iv < 5"),
        RowCheck("bid_ask", "bid <= ask"),
    ]
    if df.empty:
        return checks
    if "gamma" in df.columns:
        checks[0].fail_count = int((df["gamma"].dropna() < 0).sum())
    if "delta" in df.columns:
        checks[1].fail_count = int((df["delta"].dropna().abs() > 1).sum())
    if "iv" in df.columns:
        iv = df["iv"].dropna()
        checks[2].fail_count = int(((iv <= 0) | (iv >= 5)).sum())
    if "bid" in df.columns and "ask" in df.columns:
        both = df[["bid", "ask"]].dropna()
        checks[3].fail_count = int((both["bid"] > both["ask"]).sum())
    return checks


def _load_ticker_year(paths: Paths, ticker: str, year: int) -> pd.DataFrame:
    base = paths.theta_chains_eod / ticker / str(year)
    if not base.exists():
        return pd.DataFrame()
    frames = []
    for p in sorted(base.glob("*.parquet")):
        try:
            frames.append(pd.read_parquet(p))
        except Exception as e:  # noqa: BLE001
            log.warning("parquet read failed", extra={"ctx": {"path": str(p), "err": repr(e)}})
    if not frames:
        return pd.DataFrame()
    return pd.concat(frames, ignore_index=True)


def _missing_days(df: pd.DataFrame, year: int) -> list[date]:
    if df.empty or "date" not in df.columns:
        return trading_days(*year_bounds(year))
    days_present: set[date] = set()
    for v in pd.to_datetime(df["date"]).dt.date.unique().tolist():
        days_present.add(v)
    return [d for d in trading_days(*year_bounds(year)) if d not in days_present]


def validate(paths: Paths, years: list[int]) -> list[TickerYearReport]:
    """Run validation across the universe; return per-(ticker,year) reports."""
    reports: list[TickerYearReport] = []
    for ticker in FULL_UNIVERSE:
        for year in years:
            df = _load_ticker_year(paths, ticker, year)
            reports.append(
                TickerYearReport(
                    ticker=ticker,
                    year=year,
                    rows=len(df),
                    expected_min_rows=_expected_rows(ticker, year),
                    missing_days=_missing_days(df, year),
                    row_checks=_sanity_checks(df),
                )
            )
    return reports


def write_html_report(reports: list[TickerYearReport], out_path) -> None:
    """Serialize reports to a self-contained HTML file."""
    rows_html: list[str] = []
    for r in reports:
        glyph = "ok" if r.ok else "fail"
        checks_summary = "; ".join(f"{c.column}:{c.fail_count}" for c in r.row_checks)
        rows_html.append(
            "<tr class='%s'><td>%s</td><td>%d</td><td>%d</td><td>%d</td>"
            "<td>%d</td><td>%s</td></tr>"
            % (
                html.escape(glyph),
                html.escape(r.ticker),
                r.year,
                r.rows,
                r.expected_min_rows,
                len(r.missing_days),
                html.escape(checks_summary),
            )
        )

    style = (
        "body{font-family:-apple-system,Helvetica,Arial,sans-serif;font-size:13px;"
        "padding:24px;}table{border-collapse:collapse;}td,th{border:1px solid #ccc;"
        "padding:4px 8px;}.fail{background:#fee;}.ok{background:#efe;}"
    )
    body = (
        "<h1>OptionsR M10 — data quality report</h1>"
        "<p>generated %s</p>"
        "<table><thead><tr><th>status</th><th>ticker</th><th>year</th><th>rows</th>"
        "<th>min expected days</th><th>missing days</th><th>checks (col:fails)</th>"
        "</tr></thead><tbody>%s</tbody></table>"
        % (html.escape(pd.Timestamp.utcnow().isoformat()), "".join(rows_html))
    )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        f"<!doctype html><html><head><meta charset='utf-8'>"
        f"<title>OptionsR M10 DQ</title><style>{style}</style></head>"
        f"<body>{body}</body></html>",
        encoding="utf-8",
    )


def fraction_failed(reports: list[TickerYearReport]) -> float:
    if not reports:
        return 0.0
    failed = sum(1 for r in reports if not r.ok)
    return failed / len(reports)


__all__ = [
    "RowCheck",
    "TickerYearReport",
    "fraction_failed",
    "validate",
    "write_html_report",
]


# CLI entry: `python -m scripts.m10_bulk_pull.data_quality --years 2024 2025`
if __name__ == "__main__":  # pragma: no cover
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--years", nargs="+", type=int, required=True)
    args = parser.parse_args()
    paths = Paths.build()
    paths.ensure()
    reps = validate(paths, args.years)
    write_html_report(reps, paths.quality_report)
    bad = [r for r in reps if not r.ok]
    print(f"validated {len(reps)} (ticker, year) pairs; {len(bad)} failing")
    print(f"report: {paths.quality_report}")
    if bad:
        raise SystemExit(1)
