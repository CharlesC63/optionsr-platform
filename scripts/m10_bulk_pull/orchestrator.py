"""M10 bulk pull orchestrator.

Single CLI entry point. Plans the unit-of-work matrix, seeds pull_state,
and dispatches workers. Concurrency is asyncio + a bounded semaphore
because Theta Terminal is a local single-process server — multiprocessing
buys us nothing and complicates SQLite + httpx clients.

  python -m scripts.m10_bulk_pull.orchestrator \
      --start-year 2016 --end-year 2026 --workers 4 [--dry-run] [--resume]

Exit code 0 means every queued unit completed; non-zero means at least one
unit failed (it is recorded in pull_state and can be retried with --resume).
"""

from __future__ import annotations

import asyncio
import sys
import time
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Iterator

import click
from tqdm import tqdm

from . import (
    massive_pull,
    thetadata_intraday,
    thetadata_pull,
)
from ._calendar import trading_days
from ._logging import get_logger
from .config import DEFAULT_WORKERS, Paths, PULL_END, PULL_START
from .massive_client import MassiveClient
from .pull_state import PullState, WorkUnit
from .thetadata_client import ThetaDataClient
from .universe import FULL_UNIVERSE, TOP_5_INTRADAY

log = get_logger(__name__)


_STATUS_GLYPH = {"pending": "○", "running": "◐", "completed": "✓", "failed": "x"}


@dataclass(frozen=True)
class Plan:
    """Concrete unit-of-work matrix."""

    theta_eod: list[WorkUnit]
    theta_intraday_days: list[tuple[str, date]]
    massive_units: list[WorkUnit]


def build_plan(start_year: int, end_year: int) -> Plan:
    """Enumerate every unit of work for ``[start_year, end_year]`` inclusive."""
    if start_year > end_year:
        raise click.UsageError("--start-year must be <= --end-year")

    theta_eod = [
        WorkUnit(ticker=t, data_type="theta_eod", year=y)
        for t in FULL_UNIVERSE
        for y in range(start_year, end_year + 1)
    ]

    intraday_start = max(date(start_year, 1, 1), PULL_START)
    intraday_end = min(date(end_year, 12, 31), PULL_END)
    intraday_days = [
        (t, d) for t in TOP_5_INTRADAY for d in trading_days(intraday_start, intraday_end)
    ]

    massive_units: list[WorkUnit] = []
    for t in FULL_UNIVERSE:
        massive_units.append(WorkUnit(t, "massive_daily", 0))
        massive_units.append(WorkUnit(t, "massive_corp_actions", 0))
        massive_units.append(WorkUnit(t, "massive_fundamentals", 0))
        if t in TOP_5_INTRADAY:
            for y in range(start_year, end_year + 1):
                massive_units.append(WorkUnit(t, "massive_5min", y))

    return Plan(
        theta_eod=theta_eod,
        theta_intraday_days=intraday_days,
        massive_units=massive_units,
    )


@contextmanager
def _theta_client() -> Iterator[ThetaDataClient]:
    c = ThetaDataClient()
    try:
        yield c
    finally:
        c.close()


@contextmanager
def _massive_client() -> Iterator[MassiveClient]:
    c = MassiveClient()
    try:
        yield c
    finally:
        c.close()


async def _run_theta_eod(
    plan: Plan,
    state: PullState,
    paths: Paths,
    workers: int,
    bar: tqdm,
) -> int:
    """Run ThetaData EOD pulls under a bounded semaphore."""
    sem = asyncio.Semaphore(workers)
    failed = 0

    async def one(unit: WorkUnit) -> None:
        nonlocal failed
        async with sem:
            try:
                with _theta_client() as client:
                    await asyncio.to_thread(
                        thetadata_pull.pull_ticker_year,
                        unit.ticker,
                        unit.year,
                        client=client,
                        state=state,
                        paths=paths,
                    )
            except Exception as e:  # noqa: BLE001
                log.error(
                    "theta_eod failed",
                    extra={"ctx": {"ticker": unit.ticker, "year": unit.year, "err": repr(e)}},
                )
                failed += 1
            finally:
                bar.update(1)

    pending = [u for u in plan.theta_eod if not state.is_completed(u)]
    state.seed(pending)
    bar.total = len(pending)
    bar.refresh()
    await asyncio.gather(*(one(u) for u in pending))
    return failed


async def _run_theta_intraday(
    plan: Plan,
    paths: Paths,
    workers: int,
    bar: tqdm,
) -> int:
    """Intraday pull is large and only enabled when --include-intraday is set."""
    sem = asyncio.Semaphore(workers)
    failed = 0

    async def one(ticker: str, d: date) -> None:
        nonlocal failed
        async with sem:
            try:
                with _theta_client() as client:
                    await asyncio.to_thread(
                        thetadata_intraday.pull_ticker_day,
                        ticker,
                        d,
                        client=client,
                        paths=paths,
                    )
            except Exception as e:  # noqa: BLE001
                log.error(
                    "theta_intraday failed",
                    extra={"ctx": {"ticker": ticker, "date": d.isoformat(), "err": repr(e)}},
                )
                failed += 1
            finally:
                bar.update(1)

    bar.total = len(plan.theta_intraday_days)
    bar.refresh()
    await asyncio.gather(*(one(t, d) for t, d in plan.theta_intraday_days))
    return failed


async def _run_massive(
    plan: Plan,
    state: PullState,
    paths: Paths,
    workers: int,
    bar: tqdm,
) -> int:
    sem = asyncio.Semaphore(workers)
    failed = 0

    async def one(unit: WorkUnit) -> None:
        nonlocal failed
        async with sem:
            try:
                with _massive_client() as client:
                    if unit.data_type == "massive_daily":
                        await asyncio.to_thread(
                            massive_pull.pull_daily_bars,
                            unit.ticker, client=client, state=state, paths=paths,
                        )
                    elif unit.data_type == "massive_5min":
                        await asyncio.to_thread(
                            massive_pull.pull_intraday_bars,
                            unit.ticker, unit.year, client=client, state=state, paths=paths,
                        )
                    elif unit.data_type == "massive_corp_actions":
                        await asyncio.to_thread(
                            massive_pull.pull_corp_actions,
                            unit.ticker, client=client, state=state, paths=paths,
                        )
                    elif unit.data_type == "massive_fundamentals":
                        await asyncio.to_thread(
                            massive_pull.pull_fundamentals,
                            unit.ticker, client=client, state=state, paths=paths,
                        )
            except Exception as e:  # noqa: BLE001
                log.error(
                    "massive failed",
                    extra={"ctx": {"unit": unit.__dict__, "err": repr(e)}},
                )
                failed += 1
            finally:
                bar.update(1)

    pending = [u for u in plan.massive_units if not state.is_completed(u)]
    state.seed(pending)
    bar.total = len(pending)
    bar.refresh()
    await asyncio.gather(*(one(u) for u in pending))
    return failed


def _print_status(state: PullState) -> None:
    s = state.summary()
    parts = [f"{_STATUS_GLYPH.get(k, '?')} {k}={v}" for k, v in sorted(s.items())]
    click.echo("  ".join(parts) if parts else "(no rows yet)")


@click.command()
@click.option("--start-year", type=int, default=PULL_START.year, show_default=True)
@click.option("--end-year", type=int, default=PULL_END.year, show_default=True)
@click.option("--workers", type=int, default=DEFAULT_WORKERS, show_default=True)
@click.option("--dry-run", is_flag=True, help="Plan and print, do not pull")
@click.option("--resume", is_flag=True, help="Skip units already marked completed")
@click.option(
    "--include-intraday",
    is_flag=True,
    help="Also pull ThetaData 1-min option quotes for the top-5 (slow, large)",
)
@click.option(
    "--skip-theta", is_flag=True, help="Skip ThetaData EOD chains (debug only)"
)
@click.option(
    "--skip-massive", is_flag=True, help="Skip Massive equity / fundamentals (debug only)"
)
def main(
    start_year: int,
    end_year: int,
    workers: int,
    dry_run: bool,
    resume: bool,
    include_intraday: bool,
    skip_theta: bool,
    skip_massive: bool,
) -> None:
    """Run the M10 bulk pull. Idempotent — re-run safely after a crash."""
    paths = Paths.build()
    paths.ensure()
    state = PullState(paths.state_db)

    plan = build_plan(start_year, end_year)
    click.echo(f"Plan: theta_eod={len(plan.theta_eod)}  "
               f"intraday_days={len(plan.theta_intraday_days)}  "
               f"massive={len(plan.massive_units)}")
    _print_status(state)

    if dry_run:
        click.echo("--dry-run set; exiting.")
        return

    if not resume:
        # Seed every unit so a fresh run sees them as pending.
        state.seed(plan.theta_eod)
        state.seed(plan.massive_units)

    t0 = time.monotonic()
    failed = 0

    async def _all() -> int:
        nonlocal failed
        if not skip_theta:
            with tqdm(desc="theta_eod", unit="unit") as bar:
                failed += await _run_theta_eod(plan, state, paths, workers, bar)
        if include_intraday:
            with tqdm(desc="theta_intraday", unit="day") as bar:
                failed += await _run_theta_intraday(plan, paths, workers, bar)
        if not skip_massive:
            with tqdm(desc="massive", unit="unit") as bar:
                failed += await _run_massive(plan, state, paths, workers, bar)
        return failed

    failed = asyncio.run(_all())

    elapsed = timedelta(seconds=int(time.monotonic() - t0))
    click.echo(f"Done in {elapsed}. Failures: {failed}.")
    _print_status(state)
    if failed:
        sys.exit(1)


if __name__ == "__main__":  # pragma: no cover
    main()
