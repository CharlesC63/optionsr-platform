"""MarketScheduler — NYSE market-clock scheduler for the Orchestrator.

Responsibilities:
- Tracks what cadence events are due on each 60-second tick.
- Emits ``schedule_tick`` messages via ``OutboxClient`` to each downstream agent
  at the correct time.
- All time arithmetic is done in America/New_York (ET) and stored as UTC.
- Does NOT spin its own asyncio task — ``OrchestratorAgent.run_forever`` drives
  the loop via ``BaseAgent._tick(interval_s=60)``.

Cadence definitions (Master Plan v2 §2.1):
    daily_close       → Regime Agent, 16:20 ET on trading days
    premarket_scan    → Signal Research Agent, 09:25 ET on trading days
    rth_continuous    → Execution Agent, every minute during RTH (09:30-16:00 ET)
    intraday_1min     → Risk Agent, every minute during RTH
    eod_reconcile     → Monitor Agent, 17:00 ET on trading days
    quarterly_review  → (Orchestrator-internal; not a tick to a downstream agent)

Design notes:
- We detect trading days by checking NYSE holidays naïvely (weekday + no
  hard-coded holiday list beyond the rules below). A proper exchange calendar
  library (``exchange_calendars``) is a future improvement; for now the
  ``_is_trading_day`` guard is easily patchable.
- ``_last_fired`` prevents double-firing within the same minute window.
- All UTC timestamps are returned as ``datetime.datetime`` with ``tzinfo=UTC``.
"""

from __future__ import annotations

import datetime
import logging
import uuid
from zoneinfo import ZoneInfo

from orchestrator.policies import OrchestratorSettings

logger = logging.getLogger(__name__)

UTC = datetime.UTC

# ---------------------------------------------------------------------------
# Cadence → downstream agent mapping
# ---------------------------------------------------------------------------

#: Maps cadence label → list of target agents that receive the tick.
CADENCE_TARGETS: dict[str, list[str]] = {
    "daily_close": ["regime"],
    "premarket_scan": ["signal_research"],
    "rth_continuous": ["execution"],
    "intraday_1min": ["risk"],
    "eod_reconcile": ["monitor"],
}

# RTH window boundaries (ET wall clock)
_RTH_START = datetime.time(9, 30)
_RTH_END = datetime.time(16, 0)


def _is_trading_day(dt_et: datetime.datetime) -> bool:
    """Return True if *dt_et* is a NYSE trading day.

    Naïve guard: weekdays only.  US holidays are not modelled — they represent
    < 1% of ticks and will be addressed when ``exchange_calendars`` is added.

    Args:
        dt_et: Datetime in ET timezone.

    Returns:
        True for Mon-Fri; False for Sat-Sun.
    """
    return dt_et.weekday() < 5  # Mon=0 … Fri=4


def _in_rth(dt_et: datetime.datetime) -> bool:
    """Return True if *dt_et* falls within RTH (09:30-16:00 ET inclusive).

    Args:
        dt_et: Datetime in ET timezone.

    Returns:
        True if the time component is in [09:30, 16:00).
    """
    t = dt_et.time()
    return _RTH_START <= t < _RTH_END


class MarketScheduler:
    """Determines which cadence events are due on a given tick timestamp.

    Maintains a ``_last_fired`` mapping so each cadence fires at most once per
    minute window, regardless of how many times ``due_cadences`` is called.

    Attributes:
        _policies: Policy bag with ET hour/minute settings.
        _tz: ET ZoneInfo object.
        _last_fired: Maps cadence label → last UTC datetime it was fired.
    """

    def __init__(self, policies: OrchestratorSettings) -> None:
        """Initialise the scheduler.

        Args:
            policies: Orchestrator policy settings (schedule_tz, hour/minute
                knobs from ``OrchestratorSettings``).
        """
        self._policies = policies
        self._tz = ZoneInfo(policies.schedule_tz)
        self._last_fired: dict[str, datetime.datetime] = {}

    def due_cadences(self, now_utc: datetime.datetime) -> list[tuple[str, list[str]]]:
        """Return a list of ``(cadence, [target_agents])`` that are due now.

        A cadence is due when:
        1. The current UTC time converts to the correct ET wall-clock minute.
        2. The cadence has not already fired in this same clock-minute window.
        3. For trading-day cadences: the current day is a trading day.
        4. For RTH cadences: the current ET time is within RTH.

        Args:
            now_utc: Current UTC time (timezone-aware).

        Returns:
            List of ``(cadence_label, [target_agent, ...])`` pairs due.
        """
        now_et = now_utc.astimezone(self._tz)
        due: list[tuple[str, list[str]]] = []

        if not _is_trading_day(now_et):
            return due

        p = self._policies

        # ----- daily_close -----
        if self._check_window(
            "daily_close", now_et, now_utc, p.daily_close_et_hour, p.daily_close_et_minute
        ):
            due.append(("daily_close", CADENCE_TARGETS["daily_close"]))

        # ----- premarket_scan -----
        if self._check_window(
            "premarket_scan", now_et, now_utc, p.premarket_et_hour, p.premarket_et_minute
        ):
            due.append(("premarket_scan", CADENCE_TARGETS["premarket_scan"]))

        # ----- eod_reconcile -----
        if self._check_window(
            "eod_reconcile", now_et, now_utc, p.eod_reconcile_et_hour, p.eod_reconcile_et_minute
        ):
            due.append(("eod_reconcile", CADENCE_TARGETS["eod_reconcile"]))

        # ----- rth_continuous (every minute in RTH) -----
        if _in_rth(now_et) and self._check_minute_changed("rth_continuous", now_utc):
            due.append(("rth_continuous", CADENCE_TARGETS["rth_continuous"]))

        # ----- intraday_1min (every minute in RTH) -----
        if _in_rth(now_et) and self._check_minute_changed("intraday_1min", now_utc):
            due.append(("intraday_1min", CADENCE_TARGETS["intraday_1min"]))

        return due

    def _check_window(
        self,
        cadence: str,
        now_et: datetime.datetime,
        now_utc: datetime.datetime,
        target_hour: int,
        target_minute: int,
    ) -> bool:
        """Return True if the current ET time is in the target minute window.

        Prevents double-firing by comparing the floor-minute of the last fire
        against the current floor-minute.

        Args:
            cadence: Cadence identifier for de-dup tracking.
            now_et: Current ET datetime.
            now_utc: Current UTC datetime (stored in ``_last_fired``).
            target_hour: Target ET hour.
            target_minute: Target ET minute.

        Returns:
            True if due and not already fired this minute.
        """
        if now_et.hour != target_hour or now_et.minute != target_minute:
            return False
        return self._check_minute_changed(cadence, now_utc)

    def _check_minute_changed(self, cadence: str, now_utc: datetime.datetime) -> bool:
        """Return True if *now_utc* is in a different clock-minute than last fire.

        Args:
            cadence: Cadence identifier.
            now_utc: Current UTC datetime.

        Returns:
            True if this is a new minute (or cadence has never fired).
        """
        current_minute_floor = now_utc.replace(second=0, microsecond=0)
        last = self._last_fired.get(cadence)
        if last is not None and last >= current_minute_floor:
            return False
        self._last_fired[cadence] = current_minute_floor
        return True

    def reset(self) -> None:
        """Clear the last-fired state (useful for testing / restarts)."""
        self._last_fired.clear()


def build_schedule_tick_payload(
    target_agent: str,
    cadence: str,
    now_utc: datetime.datetime,
    trace_id: uuid.UUID,
    override_reason: str | None = None,
) -> dict[str, object]:
    """Build a ``schedule_tick.v1`` compliant payload dict.

    Args:
        target_agent: The agent that should wake up and run.
        cadence: Cadence label (e.g. ``"daily_close"``).
        now_utc: UTC timestamp for ``emitted_at`` and ``tick_ts``.
        trace_id: UUID4 trace identifier.
        override_reason: Optional reason for out-of-cadence manual fire.

    Returns:
        Dict conforming to ``schedule_tick.v1.json`` schema.
    """
    payload: dict[str, object] = {
        "trace_id": str(trace_id),
        "schema_version": 1,
        "emitted_at": now_utc.isoformat(),
        "target_agent": target_agent,
        "cadence": cadence,
        "tick_date": now_utc.date().isoformat(),
        "tick_ts": now_utc.isoformat(),
    }
    if override_reason is not None:
        payload["override_reason"] = override_reason
    return payload
