"""Adversarial tests for migration ``0008_regime_snapshots``.

Mirrors ``test_wave3_tester_migration_0005`` style:

1. Module-level invariants (revision/down_revision strings, importable).
2. SQLite dry-run upgrade/downgrade isolated to 0008.
3. Round-trip across head three times — no residual tables.
4. UNIQUE(snapshot_ts, regime_label) is enforced (real INSERT collision).
5. Index presence + downgrade really drops the table.

These tests run on SQLite for portability; the JSONB / partial-index
specifics are exercised in CI's Postgres job.
"""

from __future__ import annotations

import importlib.util
import pathlib
import sqlite3

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture()
def alembic_cfg(tmp_path):
    """Return an Alembic Config pointing at a fresh SQLite file."""
    migrations_dir = pathlib.Path(__file__).parent.parent / "src" / "optionsr_db" / "migrations"
    cfg = Config()
    cfg.set_main_option("script_location", str(migrations_dir))
    cfg.set_main_option(
        "sqlalchemy.url",
        f"sqlite:///{tmp_path}/test_optionsr.db",
    )
    cfg.set_main_option("file_template", "%%(rev)s_%%(slug)s")
    return cfg


@pytest.fixture()
def db_url(tmp_path):
    return f"sqlite:///{tmp_path}/test_optionsr.db"


# ---------------------------------------------------------------------------
# Module-level invariants
# ---------------------------------------------------------------------------


def _load_0008_module():
    """Load the migration module as a standalone Python module."""
    path = (
        pathlib.Path(__file__).parent.parent
        / "src"
        / "optionsr_db"
        / "migrations"
        / "versions"
        / "0008_regime_snapshots.py"
    )
    spec = importlib.util.spec_from_file_location("mig_0008", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_0008_module_importable():
    mod = _load_0008_module()
    assert hasattr(mod, "upgrade")
    assert hasattr(mod, "downgrade")


def test_0008_revision_strings():
    mod = _load_0008_module()
    assert mod.revision == "0008"
    assert mod.down_revision == "0007"


def test_0008_present_in_alembic_chain(alembic_cfg):
    """The Alembic script directory has 0008 wired into the chain."""
    script = ScriptDirectory.from_config(alembic_cfg)
    revs = {r.revision for r in script.walk_revisions()}
    assert "0008" in revs
    rev = script.get_revision("0008")
    # ``down_revision`` may be a string or tuple depending on Alembic version.
    down = rev.down_revision
    if isinstance(down, tuple):
        assert "0007" in down
    else:
        assert down == "0007"


# ---------------------------------------------------------------------------
# Stepwise upgrade / downgrade
# ---------------------------------------------------------------------------


def test_upgrade_to_0008_creates_regime_snapshots(alembic_cfg, db_url):
    command.upgrade(alembic_cfg, "0008")
    engine = create_engine(db_url, echo=False)
    tables = set(inspect(engine).get_table_names())
    assert "regime_snapshots" in tables


def test_downgrade_from_0008_drops_only_regime_snapshots(alembic_cfg, db_url):
    """Down from 0008 → 0007 drops the table and nothing else."""
    command.upgrade(alembic_cfg, "0008")
    engine = create_engine(db_url, echo=False)
    at_0008 = set(inspect(engine).get_table_names())
    assert "regime_snapshots" in at_0008

    command.downgrade(alembic_cfg, "0007")
    engine = create_engine(db_url, echo=False)
    after = set(inspect(engine).get_table_names())
    assert "regime_snapshots" not in after
    # Everything at 0008 except regime_snapshots must persist.
    preserved = (at_0008 - {"regime_snapshots"}) - {"alembic_version"}
    missing = preserved - after
    assert not missing, f"Unexpected non-regime tables dropped: {missing}"


def test_three_upgrade_downgrade_cycles_idempotent(alembic_cfg, db_url):
    """Three full head→base→head cycles do not leak tables."""
    for cycle in range(3):
        command.upgrade(alembic_cfg, "head")
        engine = create_engine(db_url, echo=False)
        names = set(inspect(engine).get_table_names())
        assert "regime_snapshots" in names, f"cycle {cycle}: regime_snapshots missing"

        command.downgrade(alembic_cfg, "base")
        engine = create_engine(db_url, echo=False)
        leftover = set(inspect(engine).get_table_names()) - {"alembic_version"}
        assert not leftover, f"cycle {cycle}: residual tables: {leftover}"


def test_indexes_created_on_regime_snapshots(alembic_cfg, db_url):
    """All four indexes from the migration are present."""
    command.upgrade(alembic_cfg, "0008")
    engine = create_engine(db_url, echo=False)
    indexes = {ix["name"] for ix in inspect(engine).get_indexes("regime_snapshots")}
    expected = {
        "idx_regime_snapshots_ts",
        "idx_regime_snapshots_label_ts",
        "idx_regime_snapshots_trace",
        "idx_regime_snapshots_transitioned",
    }
    missing = expected - indexes
    assert not missing, f"missing indexes: {missing}"


# ---------------------------------------------------------------------------
# UNIQUE(snapshot_ts, regime_label) enforcement
# ---------------------------------------------------------------------------


def test_unique_snapshot_ts_and_label_enforced(alembic_cfg, db_url, tmp_path):
    """Two rows with the same (snapshot_ts, regime_label) must collide.

    This is the contract the Regime Agent's INSERT...ON CONFLICT DO NOTHING
    relies on for replay idempotency.
    """
    command.upgrade(alembic_cfg, "0008")
    sqlite_path = str(tmp_path / "test_optionsr.db")
    conn = sqlite3.connect(sqlite_path)
    try:
        sql = (
            "INSERT INTO regime_snapshots ("
            "id, snapshot_ts, snapshot_kind, regime_label, prior_regime_label, "
            "transitioned, vol_level, term_structure, breadth_band, "
            "is_stressed_intraday, effective_sizing_scalar, halt_zero_dte, "
            "allocation_overrides, trace_id, payload_json, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
        )
        row1 = (
            1,
            "2026-05-01T12:00:00+00:00",
            "rth_minute",
            "risk_on_high_vol",
            None,
            0,
            "normal",
            "contango",
            "expanding",
            0,
            "1.00",
            0,
            "{}",
            "11111111-2222-3333-4444-555555555555",
            "{}",
            "2026-05-01T12:00:00+00:00",
        )
        conn.execute(sql, row1)
        conn.commit()

        # Same (snapshot_ts, regime_label) but different id — must collide.
        row2 = (2, *row1[1:])
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(sql, row2)
            conn.commit()
    finally:
        conn.close()


def test_unique_allows_different_label_at_same_ts(alembic_cfg, db_url, tmp_path):
    """Same snapshot_ts + different regime_label must succeed (flip case)."""
    command.upgrade(alembic_cfg, "0008")
    sqlite_path = str(tmp_path / "test_optionsr.db")
    conn = sqlite3.connect(sqlite_path)
    try:
        sql = (
            "INSERT INTO regime_snapshots ("
            "id, snapshot_ts, snapshot_kind, regime_label, prior_regime_label, "
            "transitioned, vol_level, term_structure, breadth_band, "
            "is_stressed_intraday, effective_sizing_scalar, halt_zero_dte, "
            "allocation_overrides, trace_id, payload_json, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
        )
        ts = "2026-05-01T12:00:00+00:00"
        conn.execute(
            sql,
            (
                1,
                ts,
                "rth_minute",
                "risk_on_high_vol",
                None,
                0,
                "normal",
                "contango",
                "expanding",
                0,
                "1.00",
                0,
                "{}",
                "trace-A",
                "{}",
                ts,
            ),
        )
        conn.execute(
            sql,
            (
                2,
                ts,
                "rth_minute",
                "risk_off",
                "risk_on_high_vol",
                1,
                "elevated",
                "backwardation",
                "neutral",
                1,
                "0.50",
                0,
                "{}",
                "trace-B",
                "{}",
                ts,
            ),
        )
        conn.commit()
        rows = conn.execute(
            "SELECT regime_label FROM regime_snapshots WHERE snapshot_ts = ?",
            (ts,),
        ).fetchall()
        labels = {r[0] for r in rows}
        assert labels == {"risk_on_high_vol", "risk_off"}
    finally:
        conn.close()
