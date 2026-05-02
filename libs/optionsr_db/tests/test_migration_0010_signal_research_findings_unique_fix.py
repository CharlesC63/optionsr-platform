"""Tests for migration 0010 \u2014 signal_research_findings UNIQUE-fix.

Wave-4 F-H-01: the original 0007 UNIQUE on
``(sleeve_id, strategy_id, lookback_days, regime_filter, emitted_at)``
is replaced with a UNIQUE on a deterministic ``dedup_key`` column.

This test file mirrors the SQLite-dry-run pattern used by
``test_migration_0007.py`` and friends.
"""

from __future__ import annotations

import pathlib

import pytest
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


def _engine(alembic_cfg) -> object:
    return create_engine(alembic_cfg.get_main_option("sqlalchemy.url"))


# ---------------------------------------------------------------------------
# Forward / reverse / round trip
# ---------------------------------------------------------------------------


def test_migration_0010_upgrade_runs(alembic_cfg) -> None:
    command.upgrade(alembic_cfg, "0010")


def test_migration_0010_downgrade_runs(alembic_cfg) -> None:
    command.upgrade(alembic_cfg, "0010")
    command.downgrade(alembic_cfg, "0009")


def test_migration_0010_round_trip(alembic_cfg) -> None:
    command.upgrade(alembic_cfg, "0010")
    command.downgrade(alembic_cfg, "0009")
    command.upgrade(alembic_cfg, "0010")


# ---------------------------------------------------------------------------
# Schema shape after upgrade
# ---------------------------------------------------------------------------


def test_dedup_key_column_present_after_upgrade(alembic_cfg) -> None:
    command.upgrade(alembic_cfg, "0010")
    engine = _engine(alembic_cfg)
    insp = inspect(engine)
    cols = {c["name"] for c in insp.get_columns("signal_research_findings")}
    assert "dedup_key" in cols


def test_dedup_key_unique_constraint_present_after_upgrade(alembic_cfg) -> None:
    command.upgrade(alembic_cfg, "0010")
    engine = _engine(alembic_cfg)
    insp = inspect(engine)
    uniques = insp.get_unique_constraints("signal_research_findings")
    names = {u["name"] for u in uniques}
    assert "uq_signal_research_findings_dedup" in names
    # And the old UNIQUE has been dropped.
    assert "uq_signal_research_findings_replay" not in names


def test_dedup_key_column_absent_after_downgrade(alembic_cfg) -> None:
    command.upgrade(alembic_cfg, "0010")
    command.downgrade(alembic_cfg, "0009")
    engine = _engine(alembic_cfg)
    insp = inspect(engine)
    cols = {c["name"] for c in insp.get_columns("signal_research_findings")}
    assert "dedup_key" not in cols
    # And the original UNIQUE is restored.
    uniques = insp.get_unique_constraints("signal_research_findings")
    names = {u["name"] for u in uniques}
    assert "uq_signal_research_findings_replay" in names


# ---------------------------------------------------------------------------
# Replay-idempotency property
# ---------------------------------------------------------------------------


def _insert_minimal_finding(engine, **fields) -> None:
    """Insert a row directly into signal_research_findings.

    Defaults are filled for every NOT NULL column so the test can vary
    only the discriminator(s) it cares about.
    """
    # Generate a stable, unique id per call (SQLite BigInteger PK does not
    # autoincrement). Use a module-level counter via the function's __dict__.
    _insert_minimal_finding._counter = (
        getattr(  # type: ignore[attr-defined]
            _insert_minimal_finding, "_counter", 0
        )
        + 1
    )
    base = {
        "id": _insert_minimal_finding._counter,  # type: ignore[attr-defined]
        "finding_id": fields.pop("finding_id", "fid-1"),
        "trace_id": "tid-1",
        "schema_version": 1,
        "emitted_at": fields.pop("emitted_at", "2026-05-01T12:00:00+00:00"),
        "sleeve_id": "A",
        "strategy_id": "A.ema_stack.v3",
        "regime_filter": "risk_on_low_vol",
        "lookback_days": 252,
        "n_trades": 100,
        "win_rate": "0.55",
        "avg_r": "0.42",
        "sharpe": "1.20",
        "max_dd": "0.18",
        "kelly_fraction": "0.30",
        "kelly_tier": "validated",
        "confidence_tier": "TIER_2",
        "recommended_status": "research",
        "harness_id": "walk_forward.v1",
        "request_id": None,
        "hypothesis_id": None,
        "notes": None,
        "deflated_sharpe": None,
        "pbo": None,
        "payload_json": "{}",
        "dedup_key": fields.pop("dedup_key", "finding|A|A.ema_stack.v3|252|risk_on_low_vol|abc"),
        "created_at": "2026-05-01T12:00:00+00:00",
    }
    base.update(fields)
    cols = ", ".join(base.keys())
    placeholders = ", ".join(f":{k}" for k in base)
    sql = text(f"INSERT INTO signal_research_findings ({cols}) VALUES ({placeholders})")
    with engine.begin() as conn:
        conn.execute(sql, base)


def test_replay_is_idempotent_unique_on_dedup_key(alembic_cfg) -> None:
    """Wave-4 F-H-01: two rows with the same dedup_key must collide.

    The whole point of the migration: even if ``emitted_at`` and
    ``finding_id`` differ on a retry, the UNIQUE on ``dedup_key``
    forces ON CONFLICT DO NOTHING to collapse the second insert.
    """
    command.upgrade(alembic_cfg, "0010")
    engine = _engine(alembic_cfg)
    # First insert succeeds.
    _insert_minimal_finding(
        engine,
        finding_id="fid-1",
        emitted_at="2026-05-01T12:00:00+00:00",
        dedup_key="finding|A|A.ema_stack.v3|252|risk_on_low_vol|req-001",
    )
    # Second insert with same dedup_key but everything else different
    # MUST violate the UNIQUE constraint.
    import sqlalchemy.exc

    with pytest.raises(sqlalchemy.exc.IntegrityError):
        _insert_minimal_finding(
            engine,
            finding_id="fid-2",
            emitted_at="2026-05-01T12:05:00+00:00",  # later wallclock
            dedup_key="finding|A|A.ema_stack.v3|252|risk_on_low_vol|req-001",
        )


def test_distinct_dedup_keys_coexist_after_upgrade(alembic_cfg) -> None:
    """Two rows with different dedup_keys may coexist."""
    command.upgrade(alembic_cfg, "0010")
    engine = _engine(alembic_cfg)
    _insert_minimal_finding(
        engine,
        finding_id="fid-a",
        dedup_key="finding|A|A.ema_stack.v3|252|risk_on_low_vol|req-A",
    )
    _insert_minimal_finding(
        engine,
        finding_id="fid-b",
        dedup_key="finding|A|A.ema_stack.v3|252|risk_on_low_vol|req-B",
    )
    with engine.connect() as conn:
        n = conn.execute(text("SELECT COUNT(*) FROM signal_research_findings")).scalar_one()
    assert n == 2
