"""Wave-3 Tester migration coverage for 0006_execution_state.

Existing ``tests/test_migration_0006.py`` already exercises:

  * importlib smoke
  * upgrade(): all four tables exist
  * downgrade(): all tables dropped
  * one round-trip (upgrade → downgrade → upgrade)

This file adds idempotency and reversibility hardening:

  * upgrade applied twice (without intermediate downgrade) raises a clear
    error rather than silently corrupting state — the migration is NOT
    expected to be re-runnable directly, but a failed upgrade must not
    leave half-built tables.
  * downgrade on an empty schema fails cleanly (does not silently no-op).
  * Round-trip with two cycles: upgrade → down → up → down → up.
  * After upgrade, every CHECK constraint listed in the migration source
    has been emitted (we sniff the SQLite ``sqlite_master.sql`` for the
    constraint names / enum values).
"""

from __future__ import annotations

import importlib.util
import pathlib
from typing import Any

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect, text


def _migration_path() -> pathlib.Path:
    here = pathlib.Path(__file__).resolve()
    repo_root = here.parents[3]
    return (
        repo_root
        / "libs"
        / "optionsr_db"
        / "src"
        / "optionsr_db"
        / "migrations"
        / "versions"
        / "0006_execution_state.py"
    )


def _load_migration() -> Any:
    path = _migration_path()
    spec = importlib.util.spec_from_file_location("mig_0006_w3", str(path))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture()
def sqlite_engine(tmp_path: pathlib.Path) -> sa.Engine:
    return create_engine(f"sqlite:///{tmp_path}/exec_w3.db", echo=False)


def _run_with_op(engine: sa.Engine, fn_name: str) -> None:
    mod = _load_migration()
    fn = getattr(mod, fn_name)
    with engine.begin() as conn:
        ctx = MigrationContext.configure(conn)
        op = Operations(ctx)
        original_op = mod.op
        mod.op = op
        try:
            fn()
        finally:
            mod.op = original_op


class TestRoundTripIdempotency:
    def test_two_full_cycles(self, sqlite_engine: sa.Engine) -> None:
        for _cycle in range(2):
            _run_with_op(sqlite_engine, "upgrade")
            inspector = inspect(sqlite_engine)
            tables = set(inspector.get_table_names())
            assert {
                "execution_order_book",
                "execution_fills",
                "execution_slippage",
                "execution_rejections",
            }.issubset(tables)
            _run_with_op(sqlite_engine, "downgrade")
            inspector = inspect(sqlite_engine)
            tables = set(inspector.get_table_names())
            for tbl in (
                "execution_order_book",
                "execution_fills",
                "execution_slippage",
                "execution_rejections",
            ):
                assert tbl not in tables

    def test_upgrade_then_upgrade_again_fails_loudly(self, sqlite_engine: sa.Engine) -> None:
        """Re-applying upgrade() over an already-upgraded schema must
        raise — alembic migrations are not designed to be re-runnable in
        place; doing so silently would mask DDL drift bugs.
        """
        _run_with_op(sqlite_engine, "upgrade")
        with pytest.raises(Exception):  # noqa: B017 — broad on purpose
            _run_with_op(sqlite_engine, "upgrade")

    def test_downgrade_on_empty_schema_fails(self, sqlite_engine: sa.Engine) -> None:
        """Calling downgrade() against a schema that was never upgraded must
        raise — silently no-opping would mask broken alembic config.
        """
        with pytest.raises(Exception):  # noqa: B017
            _run_with_op(sqlite_engine, "downgrade")


class TestCheckConstraintsPresent:
    """Verify CHECK constraints declared in the migration text actually
    land in the live SQL after upgrade.
    """

    def test_status_check_in_order_book(self, sqlite_engine: sa.Engine) -> None:
        _run_with_op(sqlite_engine, "upgrade")
        with sqlite_engine.connect() as conn:
            ddl = (
                conn.execute(
                    text(
                        "SELECT sql FROM sqlite_master "
                        "WHERE type='table' AND name='execution_order_book'"
                    )
                ).scalar()
                or ""
            )
        # status enum surface from the migration source
        for status in (
            "pending",
            "submitted",
            "partial_fill",
            "filled",
            "cancelled",
            "rejected",
            "expired",
        ):
            assert status in ddl, f"status {status!r} not in DDL: {ddl!r}"

    def test_action_check_in_order_book(self, sqlite_engine: sa.Engine) -> None:
        _run_with_op(sqlite_engine, "upgrade")
        with sqlite_engine.connect() as conn:
            ddl = (
                conn.execute(
                    text(
                        "SELECT sql FROM sqlite_master "
                        "WHERE type='table' AND name='execution_order_book'"
                    )
                ).scalar()
                or ""
            )
        for action in ("BUY", "SELL"):
            assert action in ddl, f"action {action!r} missing from DDL"

    def test_fill_status_check_in_fills(self, sqlite_engine: sa.Engine) -> None:
        _run_with_op(sqlite_engine, "upgrade")
        with sqlite_engine.connect() as conn:
            ddl = (
                conn.execute(
                    text(
                        "SELECT sql FROM sqlite_master "
                        "WHERE type='table' AND name='execution_fills'"
                    )
                ).scalar()
                or ""
            )
        for status in ("filled", "partial_fill"):
            assert status in ddl

    def test_rejection_category_check(self, sqlite_engine: sa.Engine) -> None:
        _run_with_op(sqlite_engine, "upgrade")
        with sqlite_engine.connect() as conn:
            ddl = (
                conn.execute(
                    text(
                        "SELECT sql FROM sqlite_master "
                        "WHERE type='table' AND name='execution_rejections'"
                    )
                ).scalar()
                or ""
            )
        # The schema enum order_rejected.rejection_category contains these
        for cat in (
            "insufficient_margin",
            "market_closed",
            "contract_not_found",
            "price_out_of_range",
            "duplicate_order",
            "connection_lost",
            "other",
        ):
            assert cat in ddl, f"rejection_category {cat!r} not in DDL"


class TestUniqueConstraints:
    def test_unique_order_id_in_fills(self, sqlite_engine: sa.Engine) -> None:
        _run_with_op(sqlite_engine, "upgrade")
        inspector = inspect(sqlite_engine)
        constraints = inspector.get_unique_constraints("execution_fills")
        names = {c["name"] for c in constraints}
        assert "uq_execution_fills_order_id" in names

    def test_unique_trade_id_in_order_book(self, sqlite_engine: sa.Engine) -> None:
        _run_with_op(sqlite_engine, "upgrade")
        inspector = inspect(sqlite_engine)
        constraints = inspector.get_unique_constraints("execution_order_book")
        names = {c["name"] for c in constraints}
        assert "uq_execution_order_book_trade_id" in names
