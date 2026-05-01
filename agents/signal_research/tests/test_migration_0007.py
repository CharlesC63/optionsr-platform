"""Tests for migration 0007 — signal_research_findings table.

SQLite dry-run pattern mirrors :file:`libs/optionsr_db/tests/test_migration_dry_run.py`.
Postgres-specific validation (JSONB, partial indexes) lives in CI.
"""

from __future__ import annotations

import importlib.util
import pathlib

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect


@pytest.fixture()
def alembic_cfg(tmp_path):
    """Alembic config pointing at a tmp_path-backed SQLite database."""
    migrations_dir = (
        pathlib.Path(__file__).resolve().parents[3]
        / "libs"
        / "optionsr_db"
        / "src"
        / "optionsr_db"
        / "migrations"
    )
    cfg = Config()
    cfg.set_main_option("script_location", str(migrations_dir))
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{tmp_path}/test_optionsr.db")
    cfg.set_main_option("file_template", "%%(rev)s_%%(slug)s")
    return cfg


# ---------------------------------------------------------------------------
# Forward / reverse / round trip
# ---------------------------------------------------------------------------


def test_migration_0007_upgrade_runs(alembic_cfg) -> None:
    command.upgrade(alembic_cfg, "0007")


def test_migration_0007_downgrade_runs(alembic_cfg) -> None:
    command.upgrade(alembic_cfg, "0007")
    command.downgrade(alembic_cfg, "base")


def test_migration_0007_round_trip(alembic_cfg) -> None:
    command.upgrade(alembic_cfg, "0007")
    command.downgrade(alembic_cfg, "base")
    command.upgrade(alembic_cfg, "0007")


# ---------------------------------------------------------------------------
# Table presence
# ---------------------------------------------------------------------------


def test_signal_research_findings_table_exists_after_0007(alembic_cfg, tmp_path) -> None:
    command.upgrade(alembic_cfg, "0007")
    engine = create_engine(f"sqlite:///{tmp_path}/test_optionsr.db", echo=False)
    inspector = inspect(engine)
    tables = set(inspector.get_table_names())
    assert "signal_research_findings" in tables


def test_signal_research_findings_dropped_on_downgrade(alembic_cfg, tmp_path) -> None:
    command.upgrade(alembic_cfg, "0007")
    command.downgrade(alembic_cfg, "0006")
    engine = create_engine(f"sqlite:///{tmp_path}/test_optionsr.db", echo=False)
    inspector = inspect(engine)
    tables = set(inspector.get_table_names())
    assert "signal_research_findings" not in tables


# ---------------------------------------------------------------------------
# Column presence
# ---------------------------------------------------------------------------


def test_signal_research_findings_has_required_columns(alembic_cfg, tmp_path) -> None:
    command.upgrade(alembic_cfg, "0007")
    engine = create_engine(f"sqlite:///{tmp_path}/test_optionsr.db", echo=False)
    inspector = inspect(engine)
    col_names = {col["name"] for col in inspector.get_columns("signal_research_findings")}
    required = {
        "finding_id",
        "trace_id",
        "schema_version",
        "emitted_at",
        "sleeve_id",
        "strategy_id",
        "regime_filter",
        "lookback_days",
        "n_trades",
        "win_rate",
        "avg_r",
        "sharpe",
        "max_dd",
        "kelly_fraction",
        "kelly_tier",
        "confidence_tier",
        "recommended_status",
        "harness_id",
        "request_id",
        "hypothesis_id",
        "notes",
        "deflated_sharpe",
        "pbo",
        "payload_json",
        "created_at",
    }
    missing = required - col_names
    assert not missing, f"Missing columns: {missing}"


# ---------------------------------------------------------------------------
# UNIQUE constraint matches the dedup-key tuple
# ---------------------------------------------------------------------------


def test_signal_research_findings_replay_unique_constraint(alembic_cfg, tmp_path) -> None:
    """UNIQUE (sleeve_id, strategy_id, lookback_days, regime_filter, emitted_at)
    is required for ON CONFLICT DO NOTHING replay safety."""
    command.upgrade(alembic_cfg, "0007")
    engine = create_engine(f"sqlite:///{tmp_path}/test_optionsr.db", echo=False)
    inspector = inspect(engine)
    uniques = inspector.get_unique_constraints("signal_research_findings")
    pairs = {tuple(sorted(u["column_names"])) for u in uniques}
    expected = tuple(
        sorted(
            [
                "sleeve_id",
                "strategy_id",
                "lookback_days",
                "regime_filter",
                "emitted_at",
            ]
        )
    )
    assert expected in pairs, f"Missing replay-tuple UNIQUE; got {pairs}"


# ---------------------------------------------------------------------------
# Module importability
# ---------------------------------------------------------------------------


def test_migration_0007_module_importable() -> None:
    versions_dir = (
        pathlib.Path(__file__).resolve().parents[3]
        / "libs"
        / "optionsr_db"
        / "src"
        / "optionsr_db"
        / "migrations"
        / "versions"
    )
    migration_file = versions_dir / "0007_signal_research_findings.py"
    spec = importlib.util.spec_from_file_location("migration_0007", migration_file)
    assert spec is not None
    mod = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    assert hasattr(mod, "upgrade")
    assert hasattr(mod, "downgrade")
    assert mod.revision == "0007"
    assert mod.down_revision == "0006"


def test_migration_0007_chain_to_0008_intact() -> None:
    """0008's down_revision must remain '0007' so the chain stays contiguous."""
    versions_dir = (
        pathlib.Path(__file__).resolve().parents[3]
        / "libs"
        / "optionsr_db"
        / "src"
        / "optionsr_db"
        / "migrations"
        / "versions"
    )
    migration_file = versions_dir / "0008_regime_snapshots.py"
    if not migration_file.exists():
        pytest.skip("0008 not present in this checkout")
    spec = importlib.util.spec_from_file_location("migration_0008", migration_file)
    assert spec is not None
    mod = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    assert mod.down_revision == "0007"
