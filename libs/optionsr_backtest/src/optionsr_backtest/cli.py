"""Command-line entry point for the Sleeve A backtest.

Usage:
    python -m optionsr_backtest run --symbol NVDA --start 2024-01-01 \
        --end 2024-12-31 --output replay_nvda_5m.parquet

When neither ``--source`` nor a ``--path`` is provided, the synthetic
fixture is used. The output parquet matches the cockpit
``ReplayBar`` schema exactly. A sibling ``.json`` file is also written
when ``--also-json`` is set, which the cockpit demo path uses.
"""

from __future__ import annotations

import argparse
from pathlib import Path

import pandas as pd
import structlog

from optionsr_backtest.backtest import Backtest, BacktestConfig
from optionsr_backtest.data_loader import LoadRequest
from optionsr_backtest.fixtures import FixtureConfig
from optionsr_backtest.replay_writer import write_replay_json, write_replay_parquet

logger = structlog.get_logger(__name__)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="optionsr_backtest")
    sub = parser.add_subparsers(dest="cmd", required=True)
    run = sub.add_parser("run", help="Run a backtest and emit cockpit replay output.")
    run.add_argument("--symbol", required=True, help="Symbol to run, e.g. NVDA.")
    run.add_argument("--start", default=None, help="Inclusive UTC start date (YYYY-MM-DD).")
    run.add_argument("--end", default=None, help="Inclusive UTC end date (YYYY-MM-DD).")
    run.add_argument(
        "--source",
        default="synthetic",
        choices=("synthetic", "parquet", "csv"),
        help="Where to load OHLCV from.",
    )
    run.add_argument("--path", default=None, help="Path to bars file (parquet or csv).")
    run.add_argument(
        "--output",
        required=True,
        help="Output parquet path; sibling .json is also written if --also-json is set.",
    )
    run.add_argument(
        "--also-json",
        action="store_true",
        help="Emit a sibling .json file with the cockpit ReplayDataset shape.",
    )
    run.add_argument("--trading-days", type=int, default=30, help="Synthetic-only.")
    run.add_argument("--seed", type=int, default=0xC0FFEE, help="Synthetic-only.")
    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI entry point."""
    parser = _build_parser()
    ns = parser.parse_args(argv)

    if ns.cmd == "run":
        return _run(ns)
    parser.error(f"unknown command {ns.cmd}")
    return 2


def _run(ns: argparse.Namespace) -> int:
    cfg = BacktestConfig(symbol=ns.symbol)
    fixture_cfg: FixtureConfig | None = None
    if ns.source == "synthetic":
        fixture_cfg = FixtureConfig(
            symbol=ns.symbol,
            trading_days=ns.trading_days,
            seed=ns.seed,
        )
    request = LoadRequest(
        symbol=ns.symbol,
        source=ns.source,
        path=Path(ns.path) if ns.path else None,
        start=pd.Timestamp(ns.start, tz="UTC") if ns.start else None,
        end=pd.Timestamp(ns.end, tz="UTC") if ns.end else None,
        fixture_config=fixture_cfg,
    )
    engine = Backtest(cfg)
    result = engine.run(request)

    out = Path(ns.output)
    write_replay_parquet(result.bars, out)
    if ns.also_json:
        json_path = out.with_suffix(".json")
        write_replay_json(
            result.bars,
            json_path,
            symbol=ns.symbol,
            source="REAL" if ns.source != "synthetic" else "MOCK",
        )

    print(
        f"backtest done: {result.n_trades} trades, "
        f"final P&L ${result.final_pnl_usd:.2f} on "
        f"${result.starting_capital_usd:.2f} starting capital → {out}"
    )
    return 0


if __name__ == "__main__":
    import sys

    sys.exit(main(sys.argv[1:]))
