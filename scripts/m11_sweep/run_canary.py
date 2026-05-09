"""CLI entrypoint for M11.4 Sleeve A SPY canary sweep.

Examples:
  python -m scripts.m11_sweep.run_canary --smoke
  python -m scripts.m11_sweep.run_canary --full
"""
from __future__ import annotations
import argparse
import json
import logging
import sys
from pathlib import Path

from .config import CanaryConfig, smoke_config, intraday_5m_smoke_config, REPLAY_ROOT, FIXTURE_PATH, REPORT_PATH
from .orchestrator import run_canary_backtest
from .metrics import run_walk_forward, run_eight_gate, run_dsr, run_pbo, run_cpcv
from .fixture import write_fixture
from .report import write_report


def _setup_logging(verbose: bool):
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(name)s %(levelname)s %(message)s",
    )


def _run(cfg, write_fixture_flag, write_report_flag, fixture_path, report_path, timeframe="1d"):
    log = logging.getLogger("m11_sweep")
    log.info("Sleeve %s canary %s..%s universe=%s",
             cfg.sleeve.sleeve_id, cfg.sleeve.start, cfg.sleeve.end,
             cfg.sleeve.universe)

    bt_out = run_canary_backtest(cfg, timeframe=timeframe)
    summary = {"per_symbol": bt_out["per_symbol"]}
    log.info("backtest summary: %s", json.dumps(summary, indent=2, default=str))

    sym = cfg.sleeve.universe[0]
    result = bt_out[f"_result_{sym}"]
    trades = bt_out[f"_trades_{sym}"]
    equity = bt_out[f"_equity_{sym}"]
    bars_df = bt_out.get(f"_bars_{sym}")

    log.info("walk-forward...")
    wf = run_walk_forward(cfg, result, trades, bars_df)

    log.info("eight-gate...")
    eg = run_eight_gate(cfg, trades, equity)

    log.info("dsr...")
    dsr = run_dsr(cfg, equity)

    log.info("pbo...")
    pbo = run_pbo(cfg, equity)

    log.info("cpcv...")
    cpcv = run_cpcv(cfg, result, trades, bars_df)

    if write_fixture_flag:
        fp = write_fixture(cfg, summary, wf, eg, dsr, pbo, cpcv, out_path=fixture_path)
        log.info("fixture -> %s", fp)
    if write_report_flag:
        rp = write_report(cfg, summary, wf, eg, dsr, pbo, cpcv, fixture_path, out_path=report_path)
        log.info("report -> %s", rp)

    return {
        "summary": summary,
        "walk_forward": wf,
        "eight_gate": eg,
        "dsr": dsr,
        "pbo": pbo,
        "cpcv": cpcv,
    }


def main(argv=None):
    p = argparse.ArgumentParser(description="M11.4 Sleeve A SPY canary sweep")
    g = p.add_mutually_exclusive_group(required=False)
    g.add_argument("--smoke", action="store_true")
    g.add_argument("--full", action="store_true")
    p.add_argument("--no-fixture", action="store_true")
    p.add_argument("--no-report", action="store_true")
    p.add_argument("--intraday", action="store_true", help="M11.4-intraday: SPY 5-min Q1 2024 mini-canary on 5m timeframe.")
    p.add_argument("--fixture-path", type=Path, default=None)
    p.add_argument("--report-path", type=Path, default=None)
    p.add_argument("-v", "--verbose", action="store_true")
    args = p.parse_args(argv)
    if not (args.smoke or args.full or args.intraday):
        p.error("one of --smoke, --full, or --intraday is required")

    _setup_logging(args.verbose)

    timeframe = "5m" if args.intraday else "1d"
    if args.intraday:
        cfg = intraday_5m_smoke_config()
        fix = args.fixture_path or (FIXTURE_PATH.parent / "sleeve_a_intraday_5m_smoke_v1.json")
        rep = args.report_path or (REPORT_PATH.parent / "spy_canary_intraday_5m_smoke.md")
    elif args.smoke:
        cfg = smoke_config()
        fix = args.fixture_path or (FIXTURE_PATH.parent / "sleeve_a_smoke_v1.json")
        rep = args.report_path or (REPORT_PATH.parent / "spy_canary_smoke.md")
    else:
        cfg = CanaryConfig()
        fix = args.fixture_path or FIXTURE_PATH
        rep = args.report_path or REPORT_PATH

    out = _run(cfg, not args.no_fixture, not args.no_report, fix, rep, timeframe=timeframe)
    print(json.dumps({k: (v if isinstance(v, dict) else str(v)) for k, v in out.items()},
                     indent=2, default=str)[:4000])
    return 0


if __name__ == "__main__":
    sys.exit(main())
