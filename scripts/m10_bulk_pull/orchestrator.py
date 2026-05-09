"""M10 bulk pull orchestrator.

Single CLI entry point. Plans the unit-of-work matrix, seeds pull_state,
and dispatches workers. Concurrency is asyncio + a bounded semaphore
because Theta Terminal is a local single-process server — multiprocessing
buys us nothing and complicates SQLite + httpx clients.

Two operating modes share this entry point:

  - **Full backfill** (default):

        python -m scripts.m10_bulk_pull.orchestrator \\
            --start-year 2016 --end-year 2026 --workers 4 [--dry-run] [--resume]

    Plans every (ticker, year) cross-product across the full 41-symbol
    universe plus the top-5 intraday days, plus all Massive units.

  - **Narrow window** (validation runs, gap-fills, per-symbol re-pulls):

        python -m scripts.m10_bulk_pull.orchestrator \\
            --symbols SPY --start 2024-11-04 --end 2024-11-08

    Restricts the plan to the symbols and calendar window given. Each
    symbol becomes a single unit covering the exact [start, end] range
    (not a full year), Massive equity / fundamentals are skipped (they
    are not date-windowed in any meaningful way for a 5-day probe), and
    a post-pull data-quality validator is run automatically over just
    that scope.

Either of ``--symbols``, ``--start`` or ``--end`` triggers the override
machinery; passing none keeps the existing year-range path untouched
(backward-compat is non-negotiable — the cron path lives there).

Exit code 0 means every queued unit completed; non-zero means at least
one unit failed (it is recorded in pull_state and can be retried with
``--resume``).
"""

from __future__ import annotations

import asyncio
import sys
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Iterator

import click
from tqdm import tqdm

from . import (
    data_quality,
    massive_pull,
    thetadata_intraday,
    thetadata_pull,
)
from ._calendar import trading_days
from ._logging import get_logger
from .config import DEFAULT_WORKERS, Paths, PULL_END, PULL_START
from .massive_client import MassiveClient
from .pull_state import PullState, WorkUnit
from .secrets import get_thetadata_credentials
from .thetadata_client import ThetaDataClient
from .thetadata_intraday import INTRADAY_SYMBOLS
from .universe import FULL_UNIVERSE, TOP_5_INTRADAY

log = get_logger(__name__)


_STATUS_GLYPH = {"pending": "○", "running": "◐", "completed": "✓", "failed": "x"}


@dataclass(frozen=True)
class NarrowUnit:
    """A single (ticker, start, end) narrow-window pull request.

    Used in narrow-window mode (``--symbols`` + ``--start`` + ``--end``)
    instead of the year-keyed :class:`WorkUnit` because the work unit is
    a precise calendar window, not a calendar year.
    """

    ticker: str
    start: date
    end: date


@dataclass(frozen=True)
class Plan:
    """Concrete unit-of-work matrix.

    In year-range mode, ``narrow_units`` is empty and the runners walk
    ``theta_eod`` / ``theta_intraday_days`` / ``massive_units`` as
    before. In narrow-window mode, ``theta_eod`` and ``massive_units``
    are empty, ``narrow_units`` carries one entry per symbol, and
    ``theta_intraday_days`` is sized off the narrow calendar window
    (and intersected with :data:`INTRADAY_SYMBOLS`).
    """

    theta_eod: list[WorkUnit]
    theta_intraday_days: list[tuple[str, date]]
    massive_units: list[WorkUnit]
    narrow_units: list[NarrowUnit] = field(default_factory=list)


def build_plan(
    start_year: int,
    end_year: int,
    symbols: list[str] | tuple[str, ...] | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
) -> Plan:
    """Enumerate every unit of work for the requested scope.

    Parameters
    ----------
    start_year, end_year:
        Inclusive year range. Used both as the year-range plan window
        when no narrow override is set, and as the bounding window for
        the intraday calendar when ``symbols`` overrides the universe
        without a date override.
    symbols:
        Optional override for :data:`FULL_UNIVERSE`. When given, only
        these tickers are planned (and intraday is intersected with
        :data:`INTRADAY_SYMBOLS`).
    start_date, end_date:
        Optional narrow calendar window. When **both** are given, the
        plan switches to narrow mode: one :class:`NarrowUnit` per symbol
        covering exactly ``[start_date, end_date]``, intraday days drawn
        from that window, and Massive units skipped (gap-fills don't
        exercise the Massive equity path — the operator can run that
        separately when needed).
    """
    if start_year > end_year:
        raise click.UsageError("--start-year must be <= --end-year")

    universe: tuple[str, ...] = (
        tuple(symbols) if symbols is not None else FULL_UNIVERSE
    )

    narrow_mode = start_date is not None and end_date is not None
    if narrow_mode:
        if start_date > end_date:  # type: ignore[operator]
            raise click.UsageError("--start must be <= --end")

    if narrow_mode:
        # Narrow-window: one unit per symbol covering exactly [start, end].
        narrow_units = [
            NarrowUnit(ticker=t, start=start_date, end=end_date)  # type: ignore[arg-type]
            for t in universe
        ]
        # Intraday days are drawn from the narrow window (intersection
        # with PULL_START/PULL_END preserved so we never plan outside
        # the configured backfill range).
        intraday_start = max(start_date, PULL_START)  # type: ignore[arg-type]
        intraday_end = min(end_date, PULL_END)  # type: ignore[arg-type]
        intraday_universe = [t for t in universe if t in INTRADAY_SYMBOLS]
        intraday_days = [
            (t, d)
            for t in intraday_universe
            for d in trading_days(intraday_start, intraday_end)
        ]
        return Plan(
            theta_eod=[],
            theta_intraday_days=intraday_days,
            massive_units=[],
            narrow_units=narrow_units,
        )

    # Year-range mode (existing behavior, preserved verbatim when
    # ``symbols`` is None — backward compat is non-negotiable).
    theta_eod = [
        WorkUnit(ticker=t, data_type="theta_eod", year=y)
        for t in universe
        for y in range(start_year, end_year + 1)
    ]

    intraday_start = max(date(start_year, 1, 1), PULL_START)
    intraday_end = min(date(end_year, 12, 31), PULL_END)
    if symbols is None:
        intraday_universe = list(TOP_5_INTRADAY)
    else:
        # When the operator overrides the universe but stays in
        # year-range mode, intersect with INTRADAY_SYMBOLS so a typo
        # doesn't accidentally fan out the slow intraday path.
        intraday_universe = [t for t in universe if t in INTRADAY_SYMBOLS]
    intraday_days = [
        (t, d) for t in intraday_universe for d in trading_days(intraday_start, intraday_end)
    ]

    massive_units: list[WorkUnit] = []
    for t in universe:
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
        narrow_units=[],
    )


@contextmanager
def _theta_client() -> Iterator[ThetaDataClient]:
    c = ThetaDataClient(creds=get_thetadata_credentials())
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
                with _theta_client() as client, _massive_client() as massive:
                    await asyncio.to_thread(
                        thetadata_pull.pull_ticker_year,
                        unit.ticker,
                        unit.year,
                        client=client,
                        state=state,
                        paths=paths,
                        underlying_fetcher=massive.daily_bars,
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


async def _run_theta_window(
    plan: Plan,
    paths: Paths,
    workers: int,
    bar: tqdm,
) -> int:
    """Run narrow-window ThetaData EOD pulls.

    Bypasses :class:`PullState` because narrow-window runs are explicit
    operator-driven probes — gap-fill, validation, per-symbol re-pull —
    and we want every unit to actually fire even if a prior run already
    marked the same (ticker, year) completed. State tracking would just
    confuse the resume semantics here.
    """
    sem = asyncio.Semaphore(workers)
    failed = 0

    async def one(unit: NarrowUnit) -> None:
        nonlocal failed
        async with sem:
            try:
                with _theta_client() as client, _massive_client() as massive:
                    await asyncio.to_thread(
                        thetadata_pull.pull_ticker_window,
                        unit.ticker,
                        unit.start,
                        unit.end,
                        client=client,
                        paths=paths,
                        underlying_fetcher=massive.daily_bars,
                    )
            except Exception as e:  # noqa: BLE001
                log.error(
                    "theta_window failed",
                    extra={
                        "ctx": {
                            "ticker": unit.ticker,
                            "start": unit.start.isoformat(),
                            "end": unit.end.isoformat(),
                            "err": repr(e),
                        }
                    },
                )
                failed += 1
            finally:
                bar.update(1)

    bar.total = len(plan.narrow_units)
    bar.refresh()
    await asyncio.gather(*(one(u) for u in plan.narrow_units))
    return failed


async def _run_theta_intraday(
    plan: Plan,
    paths: Paths,
    workers: int,
    bar: tqdm,
    include_intraday: bool = False,
) -> int:
    """Intraday pull is large and only enabled when --include-intraday is set.

    ``include_intraday`` is forwarded to
    :func:`thetadata_intraday.pull_ticker_day` only in narrow-window
    mode; the year-range path preserves the v4 behavior verbatim
    (passes no flag, so the cheap greeks/eod daily panel is what
    actually fires for the planned days). Backward compat on the cron
    path is non-negotiable.
    """
    sem = asyncio.Semaphore(workers)
    failed = 0

    async def one(ticker: str, d: date) -> None:
        nonlocal failed
        async with sem:
            try:
                with _theta_client() as client:
                    kwargs: dict = {"client": client, "paths": paths}
                    if include_intraday:
                        kwargs["include_intraday"] = True
                    await asyncio.to_thread(
                        thetadata_intraday.pull_ticker_day,
                        ticker,
                        d,
                        **kwargs,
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


def _validate_narrow_window(
    paths: Paths,
    plan: Plan,
) -> int:
    """Run the data-quality validator over the narrow-window scope.

    Returns 0 on PASS (every produced report is ``ok``), 1 on FAIL. The
    validator's per-(ticker, year) reports are still written to the
    standard quality-report HTML so the operator can inspect details
    after a failure.
    """
    if not plan.narrow_units:
        return 0
    years = sorted({u.start.year for u in plan.narrow_units} |
                   {u.end.year for u in plan.narrow_units})
    symbols = [u.ticker for u in plan.narrow_units]
    reports = [
        r for r in data_quality.validate(paths, years)
        if r.ticker in symbols
    ]
    if not reports:
        click.echo("DQ: no reports generated (no parquet output for narrow scope)")
        return 1
    failed = [r for r in reports if not r.ok]
    if failed:
        click.echo(
            f"DQ: FAIL — {len(failed)}/{len(reports)} (ticker, year) pairs failed"
        )
        for r in failed[:10]:
            click.echo(
                f"  {r.ticker} {r.year}: rows={r.rows} "
                f"missing_days={len(r.missing_days)} "
                f"checks={[(c.column, c.fail_count) for c in r.row_checks if c.fail_count]}"
            )
        return 1
    click.echo(f"DQ: PASS — {len(reports)} (ticker, year) pairs validated")
    return 0


def _parse_iso_date(s: str | None) -> date | None:
    if s is None:
        return None
    try:
        return datetime.strptime(s, "%Y-%m-%d").date()
    except ValueError as e:
        raise click.UsageError(f"date must be YYYY-MM-DD: {s!r} ({e})")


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
@click.option(
    "--symbols",
    multiple=True,
    default=None,
    help="Override FULL_UNIVERSE for this run. Repeat or pass space-separated "
         "(e.g. --symbols SPY --symbols QQQ). When unset, the full 41-symbol "
         "universe is used.",
)
@click.option(
    "--start",
    "start_str",
    type=str,
    default=None,
    help="Narrow-window start date (YYYY-MM-DD). Pair with --end to switch the "
         "plan into narrow-window mode (one unit per symbol covering exactly "
         "[start, end] instead of full years).",
)
@click.option(
    "--end",
    "end_str",
    type=str,
    default=None,
    help="Narrow-window end date (YYYY-MM-DD). Pair with --start.",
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
    symbols: tuple[str, ...],
    start_str: str | None,
    end_str: str | None,
) -> None:
    """Run the M10 bulk pull. Idempotent — re-run safely after a crash."""
    paths = Paths.build()
    paths.ensure()
    state = PullState(paths.state_db)

    # Normalize the override flags. ``--symbols`` is a click ``multiple``
    # tuple — empty tuple means "not set", any non-empty value means
    # override. We uppercase to match the universe convention so
    # ``--symbols spy`` is treated identically to ``--symbols SPY``.
    sym_override: list[str] | None = (
        [s.upper() for s in symbols] if symbols else None
    )
    start_date = _parse_iso_date(start_str)
    end_date = _parse_iso_date(end_str)

    narrow_mode = start_date is not None and end_date is not None
    if (start_date is None) ^ (end_date is None):
        raise click.UsageError("--start and --end must be passed together")

    plan = build_plan(
        start_year,
        end_year,
        symbols=sym_override,
        start_date=start_date,
        end_date=end_date,
    )

    if narrow_mode:
        click.echo(
            f"Plan (narrow): symbols={len(plan.narrow_units)}  "
            f"window={start_date.isoformat()}..{end_date.isoformat()}  "  # type: ignore[union-attr]
            f"intraday_days={len(plan.theta_intraday_days)}"
        )
    else:
        click.echo(
            f"Plan: theta_eod={len(plan.theta_eod)}  "
            f"intraday_days={len(plan.theta_intraday_days)}  "
            f"massive={len(plan.massive_units)}"
        )
    _print_status(state)

    if dry_run:
        click.echo("--dry-run set; exiting.")
        return

    if not resume and not narrow_mode:
        # Seed every unit so a fresh run sees them as pending.
        state.seed(plan.theta_eod)
        state.seed(plan.massive_units)

    t0 = time.monotonic()
    failed = 0

    async def _all() -> int:
        nonlocal failed
        if narrow_mode:
            if not skip_theta:
                with tqdm(desc="theta_window", unit="sym") as bar:
                    failed += await _run_theta_window(plan, paths, workers, bar)
            if include_intraday and plan.theta_intraday_days:
                with tqdm(desc="theta_intraday", unit="day") as bar:
                    failed += await _run_theta_intraday(
                        plan, paths, workers, bar, include_intraday=True
                    )
            return failed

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

    # Auto-DQ on narrow-window runs. Small enough scope to fail fast,
    # and this is the right place to land the previously-pending DQ
    # wiring (see Master Plan §3.2).
    dq_failed = 0
    if narrow_mode and failed == 0 and not skip_theta:
        dq_failed = _validate_narrow_window(paths, plan)

    if failed or dq_failed:
        sys.exit(1)


if __name__ == "__main__":  # pragma: no cover
    main()
