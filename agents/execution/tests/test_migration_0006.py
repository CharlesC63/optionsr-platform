"""Migration 0006_execution_state — isolation tests.

Quant-F's migration 0005_risk_state is parallel work and may not yet exist
on this branch. To avoid coupling our test suite to that work, we exercise
0006 in three orthogonal ways:

1. Importlib smoke test — load the module, assert revision identifiers and
   the presence of upgrade()/downgrade() callables.
2. SQLite dry-run — call ``upgrade()`` against an in-memory SQLite
   connection (alembic op API) and verify the four tables + key columns
   appear. Then call ``downgrade()`` and verify they are dropped.
3. Round-trip — upgrade → downgrade → upgrade.
"""

from __future__ import annotations

import importlib.util
import pathlib

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect

# ---------------------------------------------------------------------------
# Locate the migration
# ---------------------------------------------------------------------------


def _migration_path() -> pathlib.Path:
    here = pathlib.Path(__file__).resolve()
    repo_root = here.parents[3]  # agents/execution/tests/ → repo root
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


def _load_migration() -> object:
    path = _migration_path()
    spec = importlib.util.spec_from_file_location("mig_0006", str(path))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ---------------------------------------------------------------------------
# Importlib smoke test
# ---------------------------------------------------------------------------


class TestImportSmoke:
    def test_migration_loads(self) -> None:
        mod = _load_migration()
        assert mod.revision == "0006"
        assert mod.down_revision == "0005"
        assert callable(mod.upgrade)
        assert callable(mod.downgrade)


# ---------------------------------------------------------------------------
# SQLite dry-run
# ---------------------------------------------------------------------------


@pytest.fixture()
def sqlite_engine(tmp_path: pathlib.Path) -> sa.Engine:
    return create_engine(f"sqlite:///{tmp_path}/exec_mig.db", echo=False)


def _run_with_op(engine: sa.Engine, fn_name: str) -> None:
    """Bind an Alembic Operations context and invoke upgrade/downgrade."""
    mod = _load_migration()
    fn = getattr(mod, fn_name)
    with engine.begin() as conn:
        ctx = MigrationContext.configure(conn)
        op = Operations(ctx)
        # The migration uses module-level ``op`` from ``alembic``. Patch it
        # to the bound Operations instance for the duration of the call.
        original_op = mod.op  # type: ignore[attr-defined]
        mod.op = op  # type: ignore[attr-defined]
        try:
            fn()
        finally:
            mod.op = original_op  # type: ignore[attr-defined]


class TestUpgrade:
    def test_upgrade_creates_four_tables(self, sqlite_engine: sa.Engine) -> None:
        _run_with_op(sqlite_engine, "upgrade")
        inspector = inspect(sqlite_engine)
        tables = set(inspector.get_table_names())
        for expected in (
            "execution_order_book",
            "execution_fills",
            "execution_slippage",
            "execution_rejections",
        ):
            assert expected in tables, f"missing table {expected!r}; got {tables}"

    def test_order_book_has_key_columns(self, sqlite_engine: sa.Engine) -> None:
        _run_with_op(sqlite_engine, "upgrade")
        inspector = inspect(sqlite_engine)
        cols = {c["name"] for c in inspector.get_columns("execution_order_book")}
        for c in (
            "trade_id",
            "order_id",
            "underlying",
            "action",
            "quantity",
            "limit_price",
            "status",
            "cumulative_filled",
            "submitted_at",
            "trace_id",
            "schema_version",
            "payload_json",
        ):
            assert c in cols, f"order_book missing column {c!r}"

    def test_fills_unique_on_order_id(self, sqlite_engine: sa.Engine) -> None:
        _run_with_op(sqlite_engine, "upgrade")
        inspector = inspect(sqlite_engine)
        constraints = inspector.get_unique_constraints("execution_fills")
        names = {c["name"] for c in constraints}
        assert "uq_execution_fills_order_id" in names

    def test_order_book_unique_on_trade_id(self, sqlite_engine: sa.Engine) -> None:
        _run_with_op(sqlite_engine, "upgrade")
        inspector = inspect(sqlite_engine)
        constraints = inspector.get_unique_constraints("execution_order_book")
        names = {c["name"] for c in constraints}
        assert "uq_execution_order_book_trade_id" in names


class TestDowngradeRoundTrip:
    def test_downgrade_drops_all(self, sqlite_engine: sa.Engine) -> None:
        _run_with_op(sqlite_engine, "upgrade")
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

    def test_round_trip_idempotent(self, sqlite_engine: sa.Engine) -> None:
        _run_with_op(sqlite_engine, "upgrade")
        _run_with_op(sqlite_engine, "downgrade")
        # Second upgrade must succeed on a clean schema
        _run_with_op(sqlite_engine, "upgrade")
        inspector = inspect(sqlite_engine)
        assert "execution_order_book" in inspector.get_table_names()
