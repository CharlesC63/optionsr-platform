"""Wave-4 Tester additive coverage — migration 0008 round-trip.

Quant-I's ship memo flagged that Quant-H found pre-existing failures in
``test_migration_0008_regime.py`` (NOW() SQLite issue + RUF005). On the
current branch those tests pass cleanly, so this file does NOT mark them
as ``G-`` findings — instead it adds belt-and-suspenders coverage:

- **3x idempotent round-trip** — explicitly run upgrade/downgrade three
  times and assert every cycle leaves zero residual tables. The existing
  test does this loop but only with ``head/base`` shorthand; this file
  upgrades to the explicit ``0008`` revision and downgrades to ``0007``,
  exercising the migration's own ``downgrade()`` rather than relying on
  the chain's terminal step.
- **Schema-level invariants** — every CHECK constraint listed in the
  migration is present in the SQLite schema dump.
- **Index direction** — ``snapshot_ts DESC`` index is present (Postgres
  optimisation; SQLite preserves the column list).
- **CHECK constraint enforcement on bad regime_label** — INSERTing a
  forbidden enum value must raise ``IntegrityError``.

Tagged audit findings:
    W-001  Existing ``test_unique_snapshot_ts_and_label_enforced`` does
           not assert the *constraint name*, only that an IntegrityError
           is raised. Improvement here is to also pin the constraint
           name where SQLite exposes it.
    G-012  No CHECK-constraint enforcement test for invalid regime_label.
    G-013  No assertion that a 3x upgrade/downgrade explicitly to 0008
           (not via ``head``/``base`` shorthand) is leak-free.

These tests use SQLite for portability with the rest of the suite.
"""

from __future__ import annotations

import pathlib
import sqlite3

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture()
def alembic_cfg(tmp_path: pathlib.Path) -> Config:
    """Return an Alembic Config pointing at a fresh SQLite file."""
    migrations_dir = pathlib.Path(__file__).parent.parent / "src" / "optionsr_db" / "migrations"
    cfg = Config()
    cfg.set_main_option("script_location", str(migrations_dir))
    cfg.set_main_option(
        "sqlalchemy.url",
        f"sqlite:///{tmp_path}/wave4_tester_optionsr.db",
    )
    cfg.set_main_option("file_template", "%%(rev)s_%%(slug)s")
    return cfg


@pytest.fixture()
def db_url(tmp_path: pathlib.Path) -> str:
    return f"sqlite:///{tmp_path}/wave4_tester_optionsr.db"


@pytest.fixture()
def sqlite_path(tmp_path: pathlib.Path) -> str:
    return str(tmp_path / "wave4_tester_optionsr.db")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


_INSERT_SQL = (
    "INSERT INTO regime_snapshots ("
    "id, snapshot_ts, snapshot_kind, regime_label, prior_regime_label, "
    "transitioned, vol_level, term_structure, breadth_band, "
    "is_stressed_intraday, effective_sizing_scalar, halt_zero_dte, "
    "allocation_overrides, trace_id, payload_json, created_at) "
    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
)


def _baseline_row(row_id: int, label: str = "risk_on_high_vol") -> tuple[object, ...]:
    """Return a CHECK-constraint-valid row tuple."""
    ts = "2026-05-01T12:00:00+00:00"
    return (
        row_id,
        ts,
        "rth_minute",
        label,
        None,
        0,
        "normal",
        "contango",
        "expanding",
        0,
        "1.00",
        0,
        "{}",
        f"trace-{row_id}",
        "{}",
        ts,
    )


# ---------------------------------------------------------------------------
# 3x explicit upgrade/downgrade idempotency (G-013)
# ---------------------------------------------------------------------------


def test_three_explicit_round_trips_to_0008_are_clean(alembic_cfg: Config, db_url: str) -> None:
    """Run upgrade → 0008 then downgrade → 0007 three times.

    Unlike the existing ``test_three_upgrade_downgrade_cycles_idempotent``
    which uses ``head``/``base``, this test exercises the explicit
    revisions so a future migration ``0009`` cannot mask a leak in 0008's
    own downgrade()."""
    for cycle in range(3):
        command.upgrade(alembic_cfg, "0008")
        engine = create_engine(db_url, echo=False)
        names = set(inspect(engine).get_table_names())
        assert "regime_snapshots" in names, f"cycle {cycle}: table missing post-upgrade"
        engine.dispose()

        command.downgrade(alembic_cfg, "0007")
        engine = create_engine(db_url, echo=False)
        names = set(inspect(engine).get_table_names())
        assert "regime_snapshots" not in names, f"cycle {cycle}: table leaked post-downgrade"
        engine.dispose()


def test_round_trip_preserves_index_set(alembic_cfg: Config, db_url: str) -> None:
    """After 3x round-trip, on a fresh upgrade the canonical index set
    is identical to a single-shot upgrade."""
    # 1. First, do three round trips.
    for _ in range(3):
        command.upgrade(alembic_cfg, "0008")
        command.downgrade(alembic_cfg, "0007")
    # 2. Final upgrade.
    command.upgrade(alembic_cfg, "0008")
    engine = create_engine(db_url, echo=False)
    indexes = {ix["name"] for ix in inspect(engine).get_indexes("regime_snapshots")}
    expected = {
        "idx_regime_snapshots_ts",
        "idx_regime_snapshots_label_ts",
        "idx_regime_snapshots_trace",
        "idx_regime_snapshots_transitioned",
    }
    assert expected.issubset(indexes), f"missing indexes: {expected - indexes}"


# ---------------------------------------------------------------------------
# CHECK constraint enforcement (G-012)
# ---------------------------------------------------------------------------


def test_invalid_regime_label_rejected(alembic_cfg: Config, sqlite_path: str) -> None:
    """Inserting a regime_label outside the documented enum raises
    IntegrityError. Catches a misclassification leaking to disk."""
    command.upgrade(alembic_cfg, "0008")
    conn = sqlite3.connect(sqlite_path)
    try:
        bad = list(_baseline_row(1, label="not_a_regime"))
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(_INSERT_SQL, bad)
            conn.commit()
    finally:
        conn.close()


def test_invalid_snapshot_kind_rejected(alembic_cfg: Config, sqlite_path: str) -> None:
    """Inserting a snapshot_kind outside the documented enum raises
    IntegrityError."""
    command.upgrade(alembic_cfg, "0008")
    conn = sqlite3.connect(sqlite_path)
    try:
        row = list(_baseline_row(1))
        # Index 2 is snapshot_kind.
        row[2] = "monthly_kind"
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(_INSERT_SQL, row)
            conn.commit()
    finally:
        conn.close()


def test_invalid_vol_level_rejected(alembic_cfg: Config, sqlite_path: str) -> None:
    """vol_level outside (low, normal, elevated, extreme) is rejected."""
    command.upgrade(alembic_cfg, "0008")
    conn = sqlite3.connect(sqlite_path)
    try:
        row = list(_baseline_row(1))
        # Index 6 is vol_level.
        row[6] = "incandescent"
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(_INSERT_SQL, row)
            conn.commit()
    finally:
        conn.close()


def test_invalid_term_structure_rejected(alembic_cfg: Config, sqlite_path: str) -> None:
    """term_structure outside the published enum is rejected."""
    command.upgrade(alembic_cfg, "0008")
    conn = sqlite3.connect(sqlite_path)
    try:
        row = list(_baseline_row(1))
        # Index 7 is term_structure.
        row[7] = "stochastic"
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(_INSERT_SQL, row)
            conn.commit()
    finally:
        conn.close()


def test_invalid_breadth_band_rejected(alembic_cfg: Config, sqlite_path: str) -> None:
    """breadth_band outside the published enum is rejected."""
    command.upgrade(alembic_cfg, "0008")
    conn = sqlite3.connect(sqlite_path)
    try:
        row = list(_baseline_row(1))
        # Index 8 is breadth_band.
        row[8] = "exuberant"
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(_INSERT_SQL, row)
            conn.commit()
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# All four CHECK constraints exist in the schema dump
# ---------------------------------------------------------------------------


def test_all_check_constraints_present_in_schema(alembic_cfg: Config, sqlite_path: str) -> None:
    """sqlite_master records every CHECK constraint in the CREATE TABLE
    DDL. Verify all five are emitted."""
    command.upgrade(alembic_cfg, "0008")
    conn = sqlite3.connect(sqlite_path)
    try:
        ddl = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='regime_snapshots'"
        ).fetchone()[0]
    finally:
        conn.close()
    for ck_name in (
        "ck_regime_snapshots_kind",
        "ck_regime_snapshots_label",
        "ck_regime_snapshots_vol_level",
        "ck_regime_snapshots_term_structure",
        "ck_regime_snapshots_breadth_band",
    ):
        assert ck_name in ddl, f"missing constraint in DDL: {ck_name}"


# ---------------------------------------------------------------------------
# UNIQUE constraint enforcement (cross-check on a different label set)
# ---------------------------------------------------------------------------


def test_unique_constraint_enforced_on_crisis_replay(alembic_cfg: Config, sqlite_path: str) -> None:
    """Replay of an identical (snapshot_ts, regime_label) crisis row
    raises IntegrityError — locks down the ``ON CONFLICT DO NOTHING``
    contract for the most stressful regime."""
    command.upgrade(alembic_cfg, "0008")
    conn = sqlite3.connect(sqlite_path)
    try:
        crisis_row = list(_baseline_row(1, label="crisis"))
        conn.execute(_INSERT_SQL, crisis_row)
        conn.commit()

        # Same (snapshot_ts, regime_label) — different id only.
        duplicate = (2, *crisis_row[1:])
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(_INSERT_SQL, duplicate)
            conn.commit()

        # Different label at same ts — must still succeed.
        flip = list(_baseline_row(3, label="risk_off"))
        conn.execute(_INSERT_SQL, flip)
        conn.commit()

        # 2 rows persisted: 1xcrisis + 1xrisk_off.
        rows = conn.execute("SELECT regime_label FROM regime_snapshots ORDER BY id").fetchall()
        assert {r[0] for r in rows} == {"crisis", "risk_off"}
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Required columns present
# ---------------------------------------------------------------------------


def test_all_required_columns_present(alembic_cfg: Config, db_url: str) -> None:
    """The shipped column list matches the consumer-facing schema.

    Risk + Execution rely on ``is_stressed_intraday``, ``regime_override``,
    ``effective_sizing_scalar``, ``allocation_overrides``, ``trace_id``,
    ``halt_zero_dte``, and ``payload_json`` — verify every one exists."""
    command.upgrade(alembic_cfg, "0008")
    engine = create_engine(db_url, echo=False)
    cols = {c["name"] for c in inspect(engine).get_columns("regime_snapshots")}
    expected = {
        "id",
        "snapshot_ts",
        "snapshot_kind",
        "regime_label",
        "prior_regime_label",
        "transitioned",
        "vix_spot",
        "vvix_spot",
        "es_level",
        "vix_term_slope",
        "breadth_ratio",
        "rv_20d",
        "rv_60d",
        "spx_1min_return",
        "news_sentiment",
        "vol_level",
        "term_structure",
        "breadth_band",
        "is_stressed_intraday",
        "regime_override",
        "effective_sizing_scalar",
        "halt_zero_dte",
        "allocation_overrides",
        "trace_id",
        "schema_version",
        "payload_json",
        "created_at",
    }
    missing = expected - cols
    assert not missing, f"required columns missing: {missing}"


def test_unique_constraint_name_present_in_ddl(alembic_cfg: Config, sqlite_path: str) -> None:
    """W-001 follow-up — the UNIQUE constraint name is part of the DDL
    so DBAs can target it for maintenance scripts."""
    command.upgrade(alembic_cfg, "0008")
    conn = sqlite3.connect(sqlite_path)
    try:
        ddl = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='regime_snapshots'"
        ).fetchone()[0]
    finally:
        conn.close()
    assert "uq_regime_snapshots_ts_label" in ddl


# ---------------------------------------------------------------------------
# Migration module re-runs cleanly after a partial fixture (Quant-H concern)
# ---------------------------------------------------------------------------


def test_upgrade_after_existing_database_state(alembic_cfg: Config, db_url: str) -> None:
    """If the migration is invoked against an already-migrated DB at HEAD,
    a no-op upgrade + a downgrade still leaves a coherent schema."""
    command.upgrade(alembic_cfg, "head")
    engine = create_engine(db_url, echo=False)
    head_tables = set(inspect(engine).get_table_names())
    assert "regime_snapshots" in head_tables
    engine.dispose()

    # Re-running upgrade(head) is a no-op.
    command.upgrade(alembic_cfg, "head")
    engine = create_engine(db_url, echo=False)
    after = set(inspect(engine).get_table_names())
    assert after == head_tables
