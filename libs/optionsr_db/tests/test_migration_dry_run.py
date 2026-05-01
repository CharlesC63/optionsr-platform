"""Migration dry-run test — verifies migration 0001 syntax on in-memory SQLite.

SQLite is used for syntax checking only. Real validation happens in CI
with a Postgres container (see .github/workflows/ci.yml integration job).

Why SQLite is sufficient for this test:
- Alembic renders the migration against SQLAlchemy's dialect abstraction.
- SQLite accepts CREATE TABLE / CREATE INDEX / DROP TABLE syntax used here.
- Postgres-specific DDL (partial indexes with WHERE clauses) is wrapped in
  `postgresql_where=` kwargs that Alembic emits only for Postgres — SQLite
  silently drops them, which is fine for a syntax check.
- The test confirms the Python migration code is importable, the upgrade()
  and downgrade() functions run without exception, and the schema round-trips.

For Postgres-specific validation (JSONB, UUID, CHECK constraints, partial
indexes), see the integration test job in CI that spins up postgres:16-alpine.
"""

from __future__ import annotations

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture()
def alembic_cfg(tmp_path):
    """Return an Alembic Config pointing at in-memory SQLite."""
    import pathlib

    # Use absolute path so tests work regardless of cwd
    migrations_dir = pathlib.Path(__file__).parent.parent / "src" / "optionsr_db" / "migrations"
    cfg = Config()
    cfg.set_main_option("script_location", str(migrations_dir))
    cfg.set_main_option(
        "sqlalchemy.url",
        f"sqlite:///{tmp_path}/test_optionsr.db",
    )
    # Use a simple file_template to avoid timestamp issues in SQLite filenames
    cfg.set_main_option("file_template", "%%(rev)s_%%(slug)s")
    return cfg


@pytest.fixture()
def sqlite_engine(tmp_path):
    """Return a SQLAlchemy engine connected to in-memory SQLite."""
    return create_engine(f"sqlite:///{tmp_path}/test_optionsr.db", echo=False)


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


def test_migration_0001_upgrade_runs(alembic_cfg):
    """upgrade() on migration 0001 completes without exception."""
    command.upgrade(alembic_cfg, "head")


def test_migration_0001_downgrade_runs(alembic_cfg):
    """downgrade() on migration 0001 completes without exception."""
    command.upgrade(alembic_cfg, "head")
    command.downgrade(alembic_cfg, "base")


def test_migration_round_trip(alembic_cfg):
    """upgrade → downgrade → upgrade is idempotent."""
    command.upgrade(alembic_cfg, "head")
    command.downgrade(alembic_cfg, "base")
    command.upgrade(alembic_cfg, "head")  # must not raise


def test_mvp_tables_exist_after_upgrade(alembic_cfg, tmp_path):
    """All 7 MVP tables are present after upgrading to head."""
    command.upgrade(alembic_cfg, "head")

    engine = create_engine(f"sqlite:///{tmp_path}/test_optionsr.db", echo=False)
    inspector = inspect(engine)
    tables = set(inspector.get_table_names())

    expected_tables = {
        "agent_outbox",
        "agent_dead_letter",
        "regime_history",
        "signal_library",
        "trade_ledger",
        "no_trade_ledger",
        "circuit_breaker_state",
    }
    assert expected_tables.issubset(tables), (
        f"Missing tables after migration: {expected_tables - tables}"
    )


def test_agent_outbox_columns(alembic_cfg, tmp_path):
    """agent_outbox has all required columns from Lock 15 spec."""
    command.upgrade(alembic_cfg, "head")

    engine = create_engine(f"sqlite:///{tmp_path}/test_optionsr.db", echo=False)
    inspector = inspect(engine)
    col_names = {col["name"] for col in inspector.get_columns("agent_outbox")}

    required_columns = {
        "id",
        "agent_from",
        "agent_to",
        "message_type",
        "schema_version",
        "payload",
        "trace_id",
        "dedup_key",
        "created_at",
        "processed_at",
        "failed_at",
        "failure_reason",
        "retry_count",
    }
    assert required_columns.issubset(col_names), (
        f"Missing columns in agent_outbox: {required_columns - col_names}"
    )


def test_trade_ledger_columns(alembic_cfg, tmp_path):
    """trade_ledger has trade lifecycle columns from agent_message_contracts §2."""
    command.upgrade(alembic_cfg, "head")

    engine = create_engine(f"sqlite:///{tmp_path}/test_optionsr.db", echo=False)
    inspector = inspect(engine)
    col_names = {col["name"] for col in inspector.get_columns("trade_ledger")}

    required = {
        "trade_id",
        "signal_id",
        "sleeve_id",
        "trace_id",
        "underlying",
        "strategy_type",
        "legs",
        "action",
        "quantity",
        "limit_price",
        "status",
        "approved_at",
        "filled_at",
        "fill_price",
        "broker_order_id",
    }
    assert required.issubset(col_names), f"Missing columns in trade_ledger: {required - col_names}"


def test_circuit_breaker_state_columns(alembic_cfg, tmp_path):
    """circuit_breaker_state has scope (unique) + status + action columns."""
    command.upgrade(alembic_cfg, "head")

    engine = create_engine(f"sqlite:///{tmp_path}/test_optionsr.db", echo=False)
    inspector = inspect(engine)
    col_names = {col["name"] for col in inspector.get_columns("circuit_breaker_state")}

    required = {"scope", "status", "action", "triggered_by", "triggered_at"}
    assert required.issubset(col_names), (
        f"Missing columns in circuit_breaker_state: {required - col_names}"
    )


def test_no_trade_ledger_has_gate_failed_column(alembic_cfg, tmp_path):
    """no_trade_ledger.gate_failed column exists — required for quarterly review."""
    command.upgrade(alembic_cfg, "head")

    engine = create_engine(f"sqlite:///{tmp_path}/test_optionsr.db", echo=False)
    inspector = inspect(engine)
    col_names = {col["name"] for col in inspector.get_columns("no_trade_ledger")}

    assert "gate_failed" in col_names
    assert "rejection_reason" in col_names
    assert "candidate_data" in col_names


def test_alembic_version_table_created(alembic_cfg, tmp_path):
    """Alembic creates its version tracking table."""
    command.upgrade(alembic_cfg, "head")

    engine = create_engine(f"sqlite:///{tmp_path}/test_optionsr.db", echo=False)
    inspector = inspect(engine)
    tables = set(inspector.get_table_names())
    assert "alembic_version" in tables


def test_migration_module_importable():
    """Migration file is importable as a Python module (via importlib for digit-prefixed name)."""
    import importlib.util
    import pathlib

    versions_dir = (
        pathlib.Path(__file__).parent.parent / "src" / "optionsr_db" / "migrations" / "versions"
    )
    migration_file = versions_dir / "0001_initial.py"
    spec = importlib.util.spec_from_file_location("migration_0001", migration_file)
    assert spec is not None, "Could not load migration spec"
    mod = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    assert hasattr(mod, "upgrade")
    assert hasattr(mod, "downgrade")
    assert mod.revision == "0001"
    assert mod.down_revision is None


# ---------------------------------------------------------------------------
# Wave-2 / Quant-D: migration 0003_orchestrator_state tests
# ---------------------------------------------------------------------------


def test_migration_0003_upgrade_runs(alembic_cfg):
    """upgrade() through migration 0003 completes without exception."""
    command.upgrade(alembic_cfg, "head")


def test_migration_0003_downgrade_runs(alembic_cfg):
    """downgrade() from migration 0003 completes without exception."""
    command.upgrade(alembic_cfg, "head")
    command.downgrade(alembic_cfg, "base")


def test_migration_0003_round_trip(alembic_cfg):
    """upgrade → downgrade → upgrade is idempotent through 0003."""
    command.upgrade(alembic_cfg, "head")
    command.downgrade(alembic_cfg, "base")
    command.upgrade(alembic_cfg, "head")


def test_orchestrator_tables_exist_after_0003(alembic_cfg, tmp_path):
    """Both orchestrator state tables are created by migration 0003."""
    command.upgrade(alembic_cfg, "head")

    engine = create_engine(f"sqlite:///{tmp_path}/test_optionsr.db", echo=False)
    inspector = inspect(engine)
    tables = set(inspector.get_table_names())

    assert "orchestrator_allocation_history" in tables
    assert "orchestrator_circuit_breaker_history" in tables


def test_orchestrator_allocation_history_columns(alembic_cfg, tmp_path):
    """orchestrator_allocation_history has required columns."""
    command.upgrade(alembic_cfg, "head")

    engine = create_engine(f"sqlite:///{tmp_path}/test_optionsr.db", echo=False)
    inspector = inspect(engine)
    col_names = {col["name"] for col in inspector.get_columns("orchestrator_allocation_history")}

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


def test_orchestrator_circuit_breaker_history_columns(alembic_cfg, tmp_path):
    """orchestrator_circuit_breaker_history has required columns."""
    command.upgrade(alembic_cfg, "head")

    engine = create_engine(f"sqlite:///{tmp_path}/test_optionsr.db", echo=False)
    inspector = inspect(engine)
    col_names = {
        col["name"] for col in inspector.get_columns("orchestrator_circuit_breaker_history")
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


def test_migration_0003_module_importable():
    """Migration 0003 is importable as a Python module."""
    import importlib.util
    import pathlib

    versions_dir = (
        pathlib.Path(__file__).parent.parent / "src" / "optionsr_db" / "migrations" / "versions"
    )
    migration_file = versions_dir / "0003_orchestrator_state.py"
    spec = importlib.util.spec_from_file_location("migration_0003", migration_file)
    assert spec is not None
    mod = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    assert hasattr(mod, "upgrade")
    assert hasattr(mod, "downgrade")
    assert mod.revision == "0003"
    assert mod.down_revision == "0002"


# ---------------------------------------------------------------------------
# Wave-2 / Quant-E: migration 0004_monitor_state tests
# ---------------------------------------------------------------------------


def test_migration_0004_upgrade_runs(alembic_cfg):
    """upgrade() through migration 0004 completes without exception."""
    command.upgrade(alembic_cfg, "head")


def test_migration_0004_downgrade_runs(alembic_cfg):
    """downgrade() from migration 0004 completes without exception."""
    command.upgrade(alembic_cfg, "head")
    command.downgrade(alembic_cfg, "base")


def test_migration_0004_round_trip(alembic_cfg):
    """upgrade → downgrade → upgrade is idempotent through 0004."""
    command.upgrade(alembic_cfg, "head")
    command.downgrade(alembic_cfg, "base")
    command.upgrade(alembic_cfg, "head")


def test_monitor_tables_exist_after_0004(alembic_cfg, tmp_path):
    """All four Monitor Agent state tables exist after upgrade to head."""
    command.upgrade(alembic_cfg, "head")

    engine = create_engine(f"sqlite:///{tmp_path}/test_optionsr.db", echo=False)
    inspector = inspect(engine)
    tables = set(inspector.get_table_names())

    expected = {
        "monitor_agent_health",
        "monitor_reconciliation_reports",
        "monitor_decay_history",
        "signal_cemetery",
    }
    assert expected.issubset(tables), f"Missing tables: {expected - tables}"


def test_monitor_agent_health_columns(alembic_cfg, tmp_path):
    """monitor_agent_health has required columns."""
    command.upgrade(alembic_cfg, "head")

    engine = create_engine(f"sqlite:///{tmp_path}/test_optionsr.db", echo=False)
    inspector = inspect(engine)
    col_names = {col["name"] for col in inspector.get_columns("monitor_agent_health")}

    required = {
        "id",
        "report_date",
        "report_hour_utc",
        "observed_agent_id",
        "overall_status",
        "trace_id",
        "created_at",
    }
    assert required.issubset(col_names), f"Missing: {required - col_names}"


def test_monitor_reconciliation_reports_columns(alembic_cfg, tmp_path):
    """monitor_reconciliation_reports has required columns."""
    command.upgrade(alembic_cfg, "head")

    engine = create_engine(f"sqlite:///{tmp_path}/test_optionsr.db", echo=False)
    inspector = inspect(engine)
    col_names = {col["name"] for col in inspector.get_columns("monitor_reconciliation_reports")}

    required = {
        "id",
        "report_date",
        "report_ts",
        "reconciliation_status",
        "positions_matched",
        "positions_divergent",
        "total_positions",
        "total_pnl_internal",
        "total_pnl_broker",
        "trace_id",
    }
    assert required.issubset(col_names), f"Missing: {required - col_names}"


def test_monitor_decay_history_columns(alembic_cfg, tmp_path):
    """monitor_decay_history has required columns."""
    command.upgrade(alembic_cfg, "head")

    engine = create_engine(f"sqlite:///{tmp_path}/test_optionsr.db", echo=False)
    inspector = inspect(engine)
    col_names = {col["name"] for col in inspector.get_columns("monitor_decay_history")}

    required = {
        "id",
        "signal_id",
        "sleeve_id",
        "alert_date",
        "detector",
        "severity",
        "description",
        "trace_id",
        "created_at",
    }
    assert required.issubset(col_names), f"Missing: {required - col_names}"


def test_signal_cemetery_columns(alembic_cfg, tmp_path):
    """signal_cemetery has all required columns."""
    command.upgrade(alembic_cfg, "head")

    engine = create_engine(f"sqlite:///{tmp_path}/test_optionsr.db", echo=False)
    inspector = inspect(engine)
    col_names = {col["name"] for col in inspector.get_columns("signal_cemetery")}

    required = {
        "id",
        "signal_id",
        "sleeve_id",
        "retirement_date",
        "moratorium_until_date",
        "retirement_reason",
        "triggering_detector",
        "s3_certificate_path",
        "trace_id",
        "created_at",
    }
    assert required.issubset(col_names), f"Missing: {required - col_names}"


def test_migration_0004_module_importable():
    """Migration 0004 is importable as a Python module."""
    import importlib.util
    import pathlib

    versions_dir = (
        pathlib.Path(__file__).parent.parent / "src" / "optionsr_db" / "migrations" / "versions"
    )
    migration_file = versions_dir / "0004_monitor_state.py"
    spec = importlib.util.spec_from_file_location("migration_0004", migration_file)
    assert spec is not None
    mod = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    assert hasattr(mod, "upgrade")
    assert hasattr(mod, "downgrade")
    assert mod.revision == "0004"
    assert mod.down_revision == "0003"


# ---------------------------------------------------------------------------
# Wave-3 / Quant-F: migration 0005_risk_state tests
# ---------------------------------------------------------------------------


def test_migration_0005_upgrade_runs(alembic_cfg):
    """upgrade() through migration 0005 completes without exception."""
    command.upgrade(alembic_cfg, "head")


def test_migration_0005_downgrade_runs(alembic_cfg):
    """downgrade() from migration 0005 completes without exception."""
    command.upgrade(alembic_cfg, "head")
    command.downgrade(alembic_cfg, "base")


def test_migration_0005_round_trip(alembic_cfg):
    """upgrade → downgrade → upgrade is idempotent through 0005."""
    command.upgrade(alembic_cfg, "head")
    command.downgrade(alembic_cfg, "base")
    command.upgrade(alembic_cfg, "head")


def test_risk_tables_exist_after_0005(alembic_cfg, tmp_path):
    """All three Risk Agent state tables exist after upgrade to head."""
    command.upgrade(alembic_cfg, "head")

    engine = create_engine(f"sqlite:///{tmp_path}/test_optionsr.db", echo=False)
    inspector = inspect(engine)
    tables = set(inspector.get_table_names())

    expected = {
        "risk_portfolio_state",
        "risk_no_trade_ledger",
        "risk_decisions",
    }
    assert expected.issubset(tables), f"Missing tables: {expected - tables}"


def test_risk_portfolio_state_columns(alembic_cfg, tmp_path):
    """risk_portfolio_state has required columns."""
    command.upgrade(alembic_cfg, "head")

    engine = create_engine(f"sqlite:///{tmp_path}/test_optionsr.db", echo=False)
    inspector = inspect(engine)
    col_names = {col["name"] for col in inspector.get_columns("risk_portfolio_state")}

    required = {
        "trade_id",
        "signal_id",
        "sleeve_id",
        "underlying",
        "contracts",
        "cost_basis",
        "delta",
        "vega",
        "status",
        "opened_at",
        "last_event_at",
    }
    assert required.issubset(col_names), f"Missing: {required - col_names}"


def test_risk_no_trade_ledger_columns(alembic_cfg, tmp_path):
    """risk_no_trade_ledger has required columns including UNIQUE (trace_id,signal_id)."""
    command.upgrade(alembic_cfg, "head")

    engine = create_engine(f"sqlite:///{tmp_path}/test_optionsr.db", echo=False)
    inspector = inspect(engine)
    col_names = {col["name"] for col in inspector.get_columns("risk_no_trade_ledger")}

    required = {
        "no_trade_id",
        "trace_id",
        "signal_id",
        "sleeve_id",
        "underlying",
        "gate_failed",
        "internal_reason",
        "rejection_reason",
        "candidate_data",
        "rejected_at",
        "created_at",
    }
    assert required.issubset(col_names), f"Missing: {required - col_names}"

    # UNIQUE constraint on (trace_id, signal_id) — required for ON CONFLICT replay
    uniques = inspector.get_unique_constraints("risk_no_trade_ledger")
    constrained_pairs = {tuple(sorted(u["column_names"])) for u in uniques}
    assert (
        "signal_id",
        "trace_id",
    ) in constrained_pairs, f"Missing UNIQUE on (trace_id, signal_id); got {constrained_pairs}"


def test_risk_decisions_columns(alembic_cfg, tmp_path):
    """risk_decisions has required columns including UNIQUE (trace_id,decision_id)."""
    command.upgrade(alembic_cfg, "head")

    engine = create_engine(f"sqlite:///{tmp_path}/test_optionsr.db", echo=False)
    inspector = inspect(engine)
    col_names = {col["name"] for col in inspector.get_columns("risk_decisions")}

    required = {
        "decision_id",
        "trace_id",
        "signal_id",
        "sleeve_id",
        "underlying",
        "decision",
        "payload",
        "decided_at",
        "created_at",
    }
    assert required.issubset(col_names), f"Missing: {required - col_names}"

    uniques = inspector.get_unique_constraints("risk_decisions")
    constrained_pairs = {tuple(sorted(u["column_names"])) for u in uniques}
    assert (
        "decision_id",
        "trace_id",
    ) in constrained_pairs, f"Missing UNIQUE on (trace_id, decision_id); got {constrained_pairs}"


def test_migration_0005_module_importable():
    """Migration 0005 is importable as a Python module."""
    import importlib.util
    import pathlib

    versions_dir = (
        pathlib.Path(__file__).parent.parent / "src" / "optionsr_db" / "migrations" / "versions"
    )
    migration_file = versions_dir / "0005_risk_state.py"
    spec = importlib.util.spec_from_file_location("migration_0005", migration_file)
    assert spec is not None
    mod = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    assert hasattr(mod, "upgrade")
    assert hasattr(mod, "downgrade")
    assert mod.revision == "0005"
    assert mod.down_revision == "0004"
