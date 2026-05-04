"""SQLite-backed resume / progress state for the M10 pull.

A single ``pull_state`` table tracks every (ticker, data_type, year) unit
of work. The orchestrator queries ``pending_work`` to plan a run and the
worker functions call ``mark_started`` / ``mark_completed`` / ``mark_failed``
to advance state. The DB lives in ``_meta/pull_state.sqlite`` so it is
co-located with the data and synced to S3 alongside everything else.

Design notes:
  - Connections are opened per-call so the file plays nicely with
    multiprocessing — SQLite's default is to forbid sharing connections
    across processes.
  - WAL mode is enabled so concurrent writers don't serialize on a single
    journal lock.
  - ``data_type`` is a free-form string ("theta_eod", "theta_intraday",
    "massive_daily", etc.) so new pull kinds don't require a schema change.
"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

_SCHEMA = """
CREATE TABLE IF NOT EXISTS pull_state (
    ticker        TEXT    NOT NULL,
    data_type     TEXT    NOT NULL,
    year          INTEGER NOT NULL,
    status        TEXT    NOT NULL CHECK (status IN ('pending','running','completed','failed')),
    started_at    TEXT,
    completed_at  TEXT,
    row_count     INTEGER,
    error_msg     TEXT,
    attempts      INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (ticker, data_type, year)
);
CREATE INDEX IF NOT EXISTS idx_status   ON pull_state(status);
CREATE INDEX IF NOT EXISTS idx_pending  ON pull_state(status) WHERE status != 'completed';
"""


@dataclass(frozen=True)
class WorkUnit:
    ticker: str
    data_type: str
    year: int


def _utcnow() -> str:
    return datetime.now(tz=timezone.utc).isoformat()


class PullState:
    """SQLite handle for the pull state table.

    Cheap to construct — open a new instance per worker / per process.
    """

    def __init__(self, db_path: Path) -> None:
        self.path = Path(db_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._conn() as cx:
            cx.executescript(_SCHEMA)

    @contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        cx = sqlite3.connect(str(self.path), timeout=30.0, isolation_level=None)
        try:
            cx.execute("PRAGMA journal_mode=WAL")
            cx.execute("PRAGMA synchronous=NORMAL")
            cx.execute("PRAGMA foreign_keys=ON")
            yield cx
        finally:
            cx.close()

    # --- planning -------------------------------------------------------

    def seed(self, units: list[WorkUnit]) -> int:
        """Insert each unit as ``pending`` if it isn't already tracked.

        Returns the number of newly inserted rows. Idempotent.
        """
        if not units:
            return 0
        with self._conn() as cx:
            cur = cx.executemany(
                """
                INSERT OR IGNORE INTO pull_state(ticker, data_type, year, status)
                VALUES (?, ?, ?, 'pending')
                """,
                [(u.ticker, u.data_type, u.year) for u in units],
            )
            return cur.rowcount or 0

    def pending_work(self, data_type: str | None = None) -> list[WorkUnit]:
        """Return non-completed units, optionally filtered by ``data_type``."""
        sql = "SELECT ticker, data_type, year FROM pull_state WHERE status != 'completed'"
        params: tuple[object, ...] = ()
        if data_type:
            sql += " AND data_type = ?"
            params = (data_type,)
        sql += " ORDER BY ticker, data_type, year"
        with self._conn() as cx:
            return [WorkUnit(*row) for row in cx.execute(sql, params).fetchall()]

    # --- worker callbacks ----------------------------------------------

    def mark_started(self, u: WorkUnit) -> None:
        with self._conn() as cx:
            cx.execute(
                """
                INSERT INTO pull_state(ticker, data_type, year, status, started_at, attempts)
                VALUES (?, ?, ?, 'running', ?, 1)
                ON CONFLICT(ticker, data_type, year) DO UPDATE SET
                    status='running',
                    started_at=excluded.started_at,
                    attempts=pull_state.attempts + 1,
                    error_msg=NULL
                """,
                (u.ticker, u.data_type, u.year, _utcnow()),
            )

    def mark_completed(self, u: WorkUnit, row_count: int) -> None:
        with self._conn() as cx:
            cx.execute(
                """
                UPDATE pull_state
                SET status='completed', completed_at=?, row_count=?, error_msg=NULL
                WHERE ticker=? AND data_type=? AND year=?
                """,
                (_utcnow(), int(row_count), u.ticker, u.data_type, u.year),
            )

    def mark_failed(self, u: WorkUnit, error_msg: str) -> None:
        with self._conn() as cx:
            cx.execute(
                """
                UPDATE pull_state
                SET status='failed', error_msg=?, completed_at=?
                WHERE ticker=? AND data_type=? AND year=?
                """,
                (error_msg[:1000], _utcnow(), u.ticker, u.data_type, u.year),
            )

    # --- queries --------------------------------------------------------

    def is_completed(self, u: WorkUnit) -> bool:
        with self._conn() as cx:
            row = cx.execute(
                """
                SELECT status FROM pull_state
                WHERE ticker=? AND data_type=? AND year=?
                """,
                (u.ticker, u.data_type, u.year),
            ).fetchone()
        return bool(row and row[0] == "completed")

    def summary(self) -> dict[str, int]:
        with self._conn() as cx:
            rows = cx.execute(
                "SELECT status, COUNT(*) FROM pull_state GROUP BY status"
            ).fetchall()
        return {status: int(n) for status, n in rows}


__all__ = ["PullState", "WorkUnit"]
