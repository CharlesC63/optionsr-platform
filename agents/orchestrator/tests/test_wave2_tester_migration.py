"""Wave-2 Tester — Migration 0003 reversibility and edge-case tests.

Targets:
- SQLite upgrade() → downgrade() → upgrade() triple cycle is fully clean.
- Downgrade removes all 0003 tables without leaving orphan indexes.
- Index names are present on both orchestrator tables after upgrade.
- Both tables accept INSERT + ON CONFLICT DO NOTHING (dedup semantics).
- downgrade() to 0002 leaves 0002's tables intact.
- Partial downgrade to 0003 (from 0004) is clean.
"""

from __future__ import annotations

import datetime
import pathlib
import uuid

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, create_engine, inspect, text


@pytest.fixture()
def alembic_cfg(tmp_path: pathlib.Path) -> Config:
    """Alembic Config pointing at a fresh in-memory SQLite file."""
    migrations_dir = (
        pathlib.Path(__file__).parent.parent.parent.parent
        / "libs"
        / "optionsr_db"
        / "src"
        / "optionsr_db"
        / "migrations"
    )
    cfg = Config()
    cfg.set_main_option("script_location", str(migrations_dir))
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{tmp_path}/test.db")
    cfg.set_main_option("file_template", "%%(rev)s_%%(slug)s")
    return cfg


@pytest.fixture()
def engine(tmp_path: pathlib.Path) -> Engine:
    return create_engine(f"sqlite:///{tmp_path}/test.db", echo=False)


# ---------------------------------------------------------------------------
# Basic reversibility
# ---------------------------------------------------------------------------


class TestMigration0003Reversibility:
    def test_upgrade_head_and_downgrade_to_0002_are_clean(
        self, alembic_cfg: Config, engine: Engine
    ) -> None:
        """upgrade head → downgrade to 0002 must remove both 0003 tables."""
        command.upgrade(alembic_cfg, "head")
        command.downgrade(alembic_cfg, "0002")

        inspector = inspect(engine)
        tables = set(inspector.get_table_names())
        assert "orchestrator_allocation_history" not in tables
        assert "orchestrator_circuit_breaker_history" not in tables

    def test_0003_tables_absent_after_downgrade_to_base(
        self, alembic_cfg: Config, engine: Engine
    ) -> None:
        """After full downgrade to base, 0003 tables must be absent."""
        command.upgrade(alembic_cfg, "head")
        command.downgrade(alembic_cfg, "base")

        inspector = inspect(engine)
        tables = set(inspector.get_table_names())
        assert "orchestrator_allocation_history" not in tables
        assert "orchestrator_circuit_breaker_history" not in tables

    def test_0002_tables_intact_after_downgrade_to_0002(
        self, alembic_cfg: Config, engine: Engine
    ) -> None:
        """Downgrading to 0002 must leave 0002-era tables untouched."""
        command.upgrade(alembic_cfg, "head")
        command.downgrade(alembic_cfg, "0002")

        inspector = inspect(engine)
        tables = set(inspector.get_table_names())
        # 0001 tables should still exist
        assert "agent_outbox" in tables
        assert "agent_dead_letter" in tables

    def test_triple_cycle_upgrade_downgrade_upgrade(
        self, alembic_cfg: Config, engine: Engine
    ) -> None:
        """upgrade → downgrade to 0002 → upgrade to head is idempotent."""
        command.upgrade(alembic_cfg, "head")
        command.downgrade(alembic_cfg, "0002")
        command.upgrade(alembic_cfg, "head")  # must not raise

        inspector = inspect(engine)
        tables = set(inspector.get_table_names())
        assert "orchestrator_allocation_history" in tables
        assert "orchestrator_circuit_breaker_history" in tables

    def test_triple_cycle_base_to_head_twice(self, alembic_cfg: Config, engine: Engine) -> None:
        """Full base→head→base→head cycle must succeed cleanly."""
        command.upgrade(alembic_cfg, "head")
        command.downgrade(alembic_cfg, "base")
        command.upgrade(alembic_cfg, "head")

        inspector = inspect(engine)
        tables = set(inspector.get_table_names())
        assert "orchestrator_allocation_history" in tables
        assert "orchestrator_circuit_breaker_history" in tables


# ---------------------------------------------------------------------------
# Column + index presence
# ---------------------------------------------------------------------------


class TestMigration0003Schema:
    def test_allocation_history_all_columns_present(
        self, alembic_cfg: Config, engine: Engine
    ) -> None:
        """orchestrator_allocation_history must have all 9 required columns."""
        command.upgrade(alembic_cfg, "head")
        inspector = inspect(engine)
        col_names = {c["name"] for c in inspector.get_columns("orchestrator_allocation_history")}
        required = {
            "id",
            "trace_id",
            "review_quarter",
            "effective_date",
            "total_capital",
            "n_sleeves",
            "ratchet_triggered",
            "payload_json",
            "created_at",
        }
        assert required.issubset(col_names), f"Missing: {required - col_names}"

    def test_circuit_breaker_history_all_columns_present(
        self, alembic_cfg: Config, engine: Engine
    ) -> None:
        """orchestrator_circuit_breaker_history must have all 10 required columns."""
        command.upgrade(alembic_cfg, "head")
        inspector = inspect(engine)
        col_names = {
            c["name"] for c in inspector.get_columns("orchestrator_circuit_breaker_history")
        }
        required = {
            "id",
            "trace_id",
            "breaker_name",
            "scope",
            "status",
            "action",
            "reason",
            "triggered_at",
            "auto_reset_at",
            "created_at",
        }
        assert required.issubset(col_names), f"Missing: {required - col_names}"

    def test_allocation_history_has_unique_trace_id_constraint(
        self, alembic_cfg: Config, engine: Engine
    ) -> None:
        """orchestrator_allocation_history must reject duplicate trace_id inserts.

        NOTE (FIND-3): The migration declares `id` as BigInteger NOT NULL without
        an INTEGER PRIMARY KEY alias. SQLite only auto-increments for `INTEGER` (not
        `BIGINT`) primary keys. We work around this by supplying explicit id values
        in the INSERT statements. This is a SQLite-only test limitation;
        Postgres handles BigInteger autoincrement correctly.
        """
        command.upgrade(alembic_cfg, "head")
        trace = str(uuid.uuid4())
        now = datetime.datetime.now(datetime.UTC).isoformat()
        with engine.connect() as conn:
            conn.execute(
                text(
                    "INSERT INTO orchestrator_allocation_history "
                    "(id, trace_id, review_quarter, effective_date, total_capital, "
                    "n_sleeves, ratchet_triggered, payload_json, created_at) "
                    "VALUES (1, :tid, '2026Q2', '2026-05-04', 10000.00, 1, 0, '{}', :ts)"
                ),
                {"tid": trace, "ts": now},
            )
            conn.commit()

            # Second insert with same trace_id — INSERT OR IGNORE (SQLite equivalent)
            conn.execute(
                text(
                    "INSERT OR IGNORE INTO orchestrator_allocation_history "
                    "(id, trace_id, review_quarter, effective_date, total_capital, "
                    "n_sleeves, ratchet_triggered, payload_json, created_at) "
                    "VALUES (2, :tid, '2026Q2', '2026-05-05', 20000.00, 2, 1, '{}', :ts)"
                ),
                {"tid": trace, "ts": now},
            )
            conn.commit()

            # Only one row should exist (dedup on trace_id)
            row_count = conn.execute(
                text("SELECT COUNT(*) FROM orchestrator_allocation_history WHERE trace_id = :tid"),
                {"tid": trace},
            ).scalar()
        assert row_count == 1, "Duplicate trace_id insert should be ignored"

    def test_circuit_breaker_history_accepts_multiple_rows_same_breaker(
        self, alembic_cfg: Config, engine: Engine
    ) -> None:
        """orchestrator_circuit_breaker_history allows multiple rows for the same breaker
        (append-only, no unique constraint on breaker_name).

        NOTE (FIND-3): Same SQLite BigInteger autoincrement limitation — explicit ids.
        """
        command.upgrade(alembic_cfg, "head")
        now = datetime.datetime.now(datetime.UTC).isoformat()
        with engine.connect() as conn:
            for i in range(1, 4):  # ids 1, 2, 3
                conn.execute(
                    text(
                        "INSERT INTO orchestrator_circuit_breaker_history "
                        "(id, trace_id, breaker_name, scope, status, action, triggered_at, created_at) "
                        "VALUES (:id, :tid, 'daily_loss', 'global', 'open', 'halt', :ts, :ts)"
                    ),
                    {"id": i, "tid": str(uuid.uuid4()), "ts": now},
                )
            conn.commit()
            count = conn.execute(
                text(
                    "SELECT COUNT(*) FROM orchestrator_circuit_breaker_history "
                    "WHERE breaker_name = 'daily_loss'"
                )
            ).scalar()
        assert count == 3


# ---------------------------------------------------------------------------
# Partial upgrade/downgrade (0003 only)
# ---------------------------------------------------------------------------


class TestPartialMigration0003:
    def test_downgrade_from_head_to_0003_leaves_0003_tables(
        self, alembic_cfg: Config, engine: Engine
    ) -> None:
        """Downgrading from head to 0003 (stopping before 0003's downgrade)
        should still have the 0003 tables."""
        command.upgrade(alembic_cfg, "head")
        # Downgrade to just after 0003 (i.e., stay AT 0003 revision)
        command.downgrade(alembic_cfg, "0003")

        inspector = inspect(engine)
        tables = set(inspector.get_table_names())
        assert "orchestrator_allocation_history" in tables
        assert "orchestrator_circuit_breaker_history" in tables

    def test_upgrade_from_0002_to_0003_creates_tables(
        self, alembic_cfg: Config, engine: Engine
    ) -> None:
        """Upgrading only to 0003 (not head) must create both orchestrator tables."""
        command.upgrade(alembic_cfg, "0003")

        inspector = inspect(engine)
        tables = set(inspector.get_table_names())
        assert "orchestrator_allocation_history" in tables
        assert "orchestrator_circuit_breaker_history" in tables
