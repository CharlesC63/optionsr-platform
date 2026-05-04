"""Tests for migration 0011 — experiments ledger.

Phase 4 DoD per Master Plan v2 §8: every backtest result lands in the
``experiments`` table; ``decision`` and ``rationale`` are NOT NULL.

This test mirrors the SQLite-dry-run pattern used by
``test_migration_0010_signal_research_findings_unique_fix.py`` and the
0007 migration tests.
"""

from __future__ import annotations

import pathlib
import uuid

import pytest
import sqlalchemy.exc
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text


@pytest.fixture()
def alembic_cfg(tmp_path):
    migrations_dir = (
        pathlib.Path(__file__).resolve().parents[1] / "src" / "optionsr_db" / "migrations"
    )
    cfg = Config()
    cfg.set_main_option("script_location", str(migrations_dir))
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{tmp_path}/test_optionsr.db")
    cfg.set_main_option("file_template", "%%(rev)s_%%(slug)s")
    return cfg


def _engine(alembic_cfg):
    return create_engine(alembic_cfg.get_main_option("sqlalchemy.url"))


# ---------------------------------------------------------------------------
# Forward / reverse / round trip
# ---------------------------------------------------------------------------


def test_migration_0011_upgrade_runs(alembic_cfg) -> None:
    command.upgrade(alembic_cfg, "0011")


def test_migration_0011_downgrade_runs(alembic_cfg) -> None:
    command.upgrade(alembic_cfg, "0011")
    command.downgrade(alembic_cfg, "0010")


def test_migration_0011_round_trip(alembic_cfg) -> None:
    command.upgrade(alembic_cfg, "0011")
    command.downgrade(alembic_cfg, "0010")
    command.upgrade(alembic_cfg, "0011")


# ---------------------------------------------------------------------------
# Schema shape after upgrade
# ---------------------------------------------------------------------------


def test_upgrade_creates_experiments_table(alembic_cfg) -> None:
    command.upgrade(alembic_cfg, "0011")
    engine = _engine(alembic_cfg)
    insp = inspect(engine)
    assert "experiments" in insp.get_table_names()
    cols = {c["name"] for c in insp.get_columns("experiments")}
    expected = {
        "id",
        "parent_experiment_id",
        "sleeve_id",
        "signal_id",
        "hypothesis_doc_path",
        "run_started_at",
        "run_completed_at",
        "kernel_version",
        "param_keys",
        "metrics",
        "gates_passed",
        "decision",
        "rationale",
        "decided_by",
        "decided_at",
        "artifact_s3_uri",
    }
    assert expected.issubset(cols), f"missing: {expected - cols}"


def test_upgrade_creates_indexes(alembic_cfg) -> None:
    command.upgrade(alembic_cfg, "0011")
    engine = _engine(alembic_cfg)
    insp = inspect(engine)
    idx_names = {ix["name"] for ix in insp.get_indexes("experiments")}
    assert "idx_experiments_sleeve_decided_at" in idx_names
    assert "idx_experiments_parent_experiment_id" in idx_names
    assert "idx_experiments_decision" in idx_names


def test_decision_required(alembic_cfg) -> None:
    """decision is NOT NULL — INSERT without it must fail."""
    command.upgrade(alembic_cfg, "0011")
    engine = _engine(alembic_cfg)
    row = _minimal_row()
    row.pop("decision")
    with pytest.raises(sqlalchemy.exc.IntegrityError):
        _insert(engine, row)


def test_rationale_required(alembic_cfg) -> None:
    """rationale is NOT NULL — INSERT without it must fail."""
    command.upgrade(alembic_cfg, "0011")
    engine = _engine(alembic_cfg)
    row = _minimal_row()
    row.pop("rationale")
    with pytest.raises(sqlalchemy.exc.IntegrityError):
        _insert(engine, row)


def test_parent_fk_self_referential(alembic_cfg) -> None:
    """parent_experiment_id is a self-FK and accepts a valid parent id."""
    command.upgrade(alembic_cfg, "0011")
    engine = _engine(alembic_cfg)

    # Enable FK enforcement on SQLite (off by default).
    with engine.begin() as conn:
        conn.execute(text("PRAGMA foreign_keys = ON"))

    # Confirm via the inspector that an FK exists pointing at experiments.id.
    insp = inspect(engine)
    fks = insp.get_foreign_keys("experiments")
    self_fks = [
        fk
        for fk in fks
        if fk["referred_table"] == "experiments" and fk["referred_columns"] == ["id"]
    ]
    assert self_fks, f"expected self-FK on experiments.parent_experiment_id, got {fks}"
    assert self_fks[0]["constrained_columns"] == ["parent_experiment_id"]

    # And that a child row can reference an existing parent.
    parent = _minimal_row(experiment_id=str(uuid.uuid4()))
    _insert(engine, parent)
    child = _minimal_row(
        experiment_id=str(uuid.uuid4()),
        parent_experiment_id=parent["id"],
    )
    _insert(engine, child)
    with engine.connect() as conn:
        n = conn.execute(text("SELECT COUNT(*) FROM experiments")).scalar_one()
    assert n == 2


def test_decision_check_constraint_rejects_unknown_value(alembic_cfg) -> None:
    """decision must be one of promote/reject/iterate/cemetery."""
    command.upgrade(alembic_cfg, "0011")
    engine = _engine(alembic_cfg)
    row = _minimal_row()
    row["decision"] = "ship_it"  # not in the enum
    with pytest.raises(sqlalchemy.exc.IntegrityError):
        _insert(engine, row)


def test_downgrade_drops_table(alembic_cfg) -> None:
    command.upgrade(alembic_cfg, "0011")
    command.downgrade(alembic_cfg, "0010")
    engine = _engine(alembic_cfg)
    insp = inspect(engine)
    assert "experiments" not in insp.get_table_names()


# ---------------------------------------------------------------------------
# Insert helpers
# ---------------------------------------------------------------------------


def _minimal_row(
    *,
    experiment_id: str | None = None,
    parent_experiment_id: str | None = None,
) -> dict:
    """Build a minimal valid row for the experiments table.

    All NOT NULL columns are present.  JSONB columns are written as JSON
    strings via SQLite's TEXT-backed sa.JSON type.
    """
    return {
        "id": experiment_id or str(uuid.uuid4()),
        "parent_experiment_id": parent_experiment_id,
        "sleeve_id": "B3",
        "signal_id": "b3_capitulation_long",
        "hypothesis_doc_path": "hypotheses/b3_capitulation_long_v1.md",
        "run_started_at": "2026-05-04T12:00:00+00:00",
        "run_completed_at": "2026-05-04T12:30:00+00:00",
        "kernel_version": "kernel.v0.4.0",
        "param_keys": '{"lookback_days":252,"holding_days":5}',
        "metrics": '{"sharpe":1.2,"dsr":0.8,"pbo":0.15}',
        "gates_passed": '{"gate_1":true,"gate_2":true,"gate_3":true,"gate_4":true,"gate_5":true}',
        "decision": "promote",
        "rationale": (
            "DSR positive on 4/4 walk-forward folds, PBO < 0.20, "
            "ablation shows every feature contributes positively."
        ),
        "decided_by": "signal_research_agent",
        "decided_at": "2026-05-04T12:31:00+00:00",
        "artifact_s3_uri": "s3://optionsr-experiments/2026/05/04/abc.tar.gz",
    }


def _insert(engine, row: dict) -> None:
    cols = ", ".join(row.keys())
    placeholders = ", ".join(f":{k}" for k in row)
    sql = text(f"INSERT INTO experiments ({cols}) VALUES ({placeholders})")
    with engine.begin() as conn:
        conn.execute(sql, row)
