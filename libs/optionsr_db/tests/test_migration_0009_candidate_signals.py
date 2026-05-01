"""Migration tests for ``0009_candidate_signals``.

Mirrors ``test_wave3_tester_migration_0005`` patterns:

1. Stepwise reversibility — upgrade exactly to 0009 then downgrade to
   0008 drops only the 0009 tables.
2. Three-cycle idempotency.
3. Real ON CONFLICT DO NOTHING semantics for ``candidate_signals``
   (UNIQUE trade_id).
4. Real ON CONFLICT DO NOTHING semantics for ``sleeve_research_requests``
   (UNIQUE request_id).
5. Strategy-type CHECK enforced.
6. Revision graph: 0009 descends from 0008.
"""

from __future__ import annotations

import pathlib
import sqlite3

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect

HYPO_TABLES = {"candidate_signals", "sleeve_research_requests"}


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture()
def alembic_cfg(tmp_path):
    migrations_dir = pathlib.Path(__file__).parent.parent / "src" / "optionsr_db" / "migrations"
    cfg = Config()
    cfg.set_main_option("script_location", str(migrations_dir))
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{tmp_path}/test_optionsr.db")
    cfg.set_main_option("file_template", "%%(rev)s_%%(slug)s")
    return cfg


@pytest.fixture()
def db_url(tmp_path):
    return f"sqlite:///{tmp_path}/test_optionsr.db"


@pytest.fixture()
def sqlite_path(tmp_path):
    return str(tmp_path / "test_optionsr.db")


# ---------------------------------------------------------------------------
# Reversibility / structural tests
# ---------------------------------------------------------------------------


def test_upgrade_to_exactly_0009_creates_two_tables(alembic_cfg, db_url):
    command.upgrade(alembic_cfg, "0009")
    engine = create_engine(db_url, echo=False)
    tables = set(inspect(engine).get_table_names())
    assert HYPO_TABLES.issubset(tables), (
        f"missing hypothesis tables at 0009: {HYPO_TABLES - tables}"
    )


def test_stepwise_downgrade_from_0009_drops_only_hypo_tables(alembic_cfg, db_url):
    command.upgrade(alembic_cfg, "0009")
    engine = create_engine(db_url, echo=False)
    at_0009 = set(inspect(engine).get_table_names())

    command.downgrade(alembic_cfg, "0008")
    engine = create_engine(db_url, echo=False)
    after = set(inspect(engine).get_table_names())

    assert HYPO_TABLES.isdisjoint(after), (
        f"hypothesis tables survived downgrade: {HYPO_TABLES & after}"
    )
    preserved = (at_0009 - HYPO_TABLES) - {"alembic_version"}
    missing = preserved - after
    assert not missing, f"non-hypothesis tables incorrectly dropped: {missing}"


def test_three_upgrade_downgrade_cycles_clean_up(alembic_cfg, db_url):
    for cycle in range(3):
        command.upgrade(alembic_cfg, "head")
        engine = create_engine(db_url, echo=False)
        present = set(inspect(engine).get_table_names())
        assert HYPO_TABLES.issubset(present), (
            f"cycle {cycle}: missing tables after upgrade: {HYPO_TABLES - present}"
        )
        command.downgrade(alembic_cfg, "base")
        engine = create_engine(db_url, echo=False)
        after = set(inspect(engine).get_table_names())
        leftover = after - {"alembic_version"}
        assert not leftover, f"cycle {cycle}: residual tables after downgrade: {leftover}"


def test_downgrade_to_base_clears_hypo_tables(alembic_cfg, db_url):
    command.upgrade(alembic_cfg, "head")
    command.downgrade(alembic_cfg, "base")
    engine = create_engine(db_url, echo=False)
    tables = set(inspect(engine).get_table_names())
    for t in HYPO_TABLES:
        assert t not in tables, f"{t} survived downgrade to base"


# ---------------------------------------------------------------------------
# UNIQUE constraints — DB-level enforcement
# ---------------------------------------------------------------------------


def test_candidate_signals_unique_trade_id_enforced(alembic_cfg, sqlite_path):
    """Two rows with identical trade_id must collide."""
    command.upgrade(alembic_cfg, "head")
    conn = sqlite3.connect(sqlite_path)
    try:
        # SQLite renders BigInteger PK as ``BIGINT NOT NULL`` (not auto-incrementing
        # like ``INTEGER PRIMARY KEY``), so we supply id explicitly. Postgres uses
        # the BigInteger sequence in production.
        sql = (
            "INSERT INTO candidate_signals "
            "(id, trade_id, scan_run_id, signal_id, sleeve_id, underlying, strategy_type, "
            " expected_ev_per_dollar, p_win_base, ensemble_score, rank, "
            " regime_snapshot_json, candidate_payload, trace_id, schema_version, "
            " scanned_at, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
        )
        row1 = (
            1,
            "tid-A",
            "scan-1",
            "sig-A",
            "A",
            "SPY",
            "debit_spread",
            "0.10",
            "0.60",
            "12.0",
            1,
            "{}",
            "{}",
            "trace-A",
            2,
            "2026-05-01T00:00:00Z",
            "2026-05-01T00:00:00Z",
        )
        row2 = (
            2,
            "tid-A",  # SAME trade_id
            "scan-2",
            "sig-B",
            "MR",
            "QQQ",
            "iron_condor",
            "0.05",
            "0.55",
            "10.0",
            1,
            "{}",
            "{}",
            "trace-B",
            2,
            "2026-05-01T00:01:00Z",
            "2026-05-01T00:01:00Z",
        )
        conn.execute(sql, row1)
        conn.commit()
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(sql, row2)
            conn.commit()
    finally:
        conn.close()


def test_candidate_signals_on_conflict_do_nothing_replay(alembic_cfg, sqlite_path):
    """Production replay path uses ON CONFLICT (trade_id) DO NOTHING — must
    leave exactly one row."""
    command.upgrade(alembic_cfg, "head")
    conn = sqlite3.connect(sqlite_path)
    try:
        sql = (
            "INSERT INTO candidate_signals "
            "(id, trade_id, scan_run_id, signal_id, sleeve_id, underlying, strategy_type, "
            " expected_ev_per_dollar, p_win_base, ensemble_score, rank, "
            " regime_snapshot_json, candidate_payload, trace_id, schema_version, "
            " scanned_at, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(trade_id) DO NOTHING"
        )
        row = (
            1,
            "tid-X",
            "scan-1",
            "sig-X",
            "A",
            "SPY",
            "debit_spread",
            "0.10",
            "0.60",
            "12.0",
            1,
            "{}",
            "{}",
            "trace-X",
            2,
            "2026-05-01T00:00:00Z",
            "2026-05-01T00:00:00Z",
        )
        conn.execute(sql, row)
        # Replay with different *every* other field.
        replay = (
            2,
            "tid-X",  # same trade_id
            "scan-99",
            "sig-DIFFERENT",
            "MR",
            "QQQ",
            "iron_condor",
            "0.20",
            "0.70",
            "15.0",
            5,
            "{}",
            "{}",
            "trace-OTHER",
            2,
            "2026-05-01T01:00:00Z",
            "2026-05-01T01:00:00Z",
        )
        conn.execute(sql, replay)
        conn.commit()

        n = conn.execute(
            "SELECT COUNT(*) FROM candidate_signals WHERE trade_id=?",
            ("tid-X",),
        ).fetchone()[0]
        assert n == 1, f"expected exactly 1 row after replay, got {n}"

        # Surviving row is the FIRST one.
        sig = conn.execute(
            "SELECT signal_id FROM candidate_signals WHERE trade_id=?",
            ("tid-X",),
        ).fetchone()[0]
        assert sig == "sig-X"
    finally:
        conn.close()


def test_sleeve_research_requests_unique_request_id_enforced(alembic_cfg, sqlite_path):
    command.upgrade(alembic_cfg, "head")
    conn = sqlite3.connect(sqlite_path)
    try:
        sql = (
            "INSERT INTO sleeve_research_requests "
            "(id, request_id, trace_id, sleeve_id, underlying, scanner_finding_type, "
            " priority, summary, evidence_json, schema_version, emitted_at, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)"
        )
        row1 = (
            1,
            "req-A",
            "trace-A",
            "A",
            "SPY",
            "unusual_ensemble_score",
            "normal",
            "first",
            "{}",
            1,
            "2026-05-01T00:00:00Z",
            "2026-05-01T00:00:00Z",
        )
        row2 = (
            2,
            "req-A",  # SAME request_id
            "trace-B",
            "MR",
            "QQQ",
            "skew_anomaly",
            "high",
            "second",
            "{}",
            1,
            "2026-05-01T00:01:00Z",
            "2026-05-01T00:01:00Z",
        )
        conn.execute(sql, row1)
        conn.commit()
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(sql, row2)
            conn.commit()
    finally:
        conn.close()


def test_sleeve_research_requests_on_conflict_do_nothing(alembic_cfg, sqlite_path):
    command.upgrade(alembic_cfg, "head")
    conn = sqlite3.connect(sqlite_path)
    try:
        sql = (
            "INSERT INTO sleeve_research_requests "
            "(id, request_id, trace_id, sleeve_id, underlying, scanner_finding_type, "
            " priority, summary, evidence_json, schema_version, emitted_at, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(request_id) DO NOTHING"
        )
        row = (
            1,
            "req-Z",
            "trace-1",
            "A",
            "SPY",
            "unusual_ensemble_score",
            "normal",
            "first",
            "{}",
            1,
            "2026-05-01T00:00:00Z",
            "2026-05-01T00:00:00Z",
        )
        conn.execute(sql, row)
        replay = (2, "req-Z", "trace-2", *row[3:])
        conn.execute(sql, replay)
        conn.commit()
        n = conn.execute(
            "SELECT COUNT(*) FROM sleeve_research_requests WHERE request_id=?",
            ("req-Z",),
        ).fetchone()[0]
        assert n == 1
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# CHECK constraints
# ---------------------------------------------------------------------------


def test_strategy_type_check_rejects_unknown(alembic_cfg, sqlite_path):
    command.upgrade(alembic_cfg, "head")
    conn = sqlite3.connect(sqlite_path)
    try:
        sql = (
            "INSERT INTO candidate_signals "
            "(trade_id, scan_run_id, signal_id, sleeve_id, underlying, strategy_type, "
            " expected_ev_per_dollar, p_win_base, ensemble_score, rank, "
            " regime_snapshot_json, candidate_payload, trace_id, schema_version, "
            " scanned_at, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
        )
        bad = (
            "tid-bad",
            "scan-1",
            "sig-1",
            "A",
            "SPY",
            "BUY_THE_MOON",  # not in CHECK
            "0.10",
            "0.60",
            "12.0",
            1,
            "{}",
            "{}",
            "trace-1",
            2,
            "2026-05-01T00:00:00Z",
            "2026-05-01T00:00:00Z",
        )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(sql, bad)
            conn.commit()
    finally:
        conn.close()


def test_rank_check_rejects_zero(alembic_cfg, sqlite_path):
    command.upgrade(alembic_cfg, "head")
    conn = sqlite3.connect(sqlite_path)
    try:
        sql = (
            "INSERT INTO candidate_signals "
            "(trade_id, scan_run_id, signal_id, sleeve_id, underlying, strategy_type, "
            " expected_ev_per_dollar, p_win_base, ensemble_score, rank, "
            " regime_snapshot_json, candidate_payload, trace_id, schema_version, "
            " scanned_at, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
        )
        bad = (
            "tid-rank0",
            "scan-1",
            "sig-1",
            "A",
            "SPY",
            "debit_spread",
            "0.10",
            "0.60",
            "12.0",
            0,  # rank must be >= 1
            "{}",
            "{}",
            "trace-1",
            2,
            "2026-05-01T00:00:00Z",
            "2026-05-01T00:00:00Z",
        )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(sql, bad)
            conn.commit()
    finally:
        conn.close()


def test_research_request_priority_check(alembic_cfg, sqlite_path):
    command.upgrade(alembic_cfg, "head")
    conn = sqlite3.connect(sqlite_path)
    try:
        sql = (
            "INSERT INTO sleeve_research_requests "
            "(request_id, trace_id, sleeve_id, underlying, scanner_finding_type, "
            " priority, summary, evidence_json, schema_version, emitted_at, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)"
        )
        bad = (
            "req-bad",
            "trace-A",
            "A",
            "SPY",
            "unusual_ensemble_score",
            "URGENT_AS_HELL",  # not in CHECK
            "x",
            "{}",
            1,
            "2026-05-01T00:00:00Z",
            "2026-05-01T00:00:00Z",
        )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(sql, bad)
            conn.commit()
    finally:
        conn.close()


def test_research_request_finding_type_check(alembic_cfg, sqlite_path):
    command.upgrade(alembic_cfg, "head")
    conn = sqlite3.connect(sqlite_path)
    try:
        sql = (
            "INSERT INTO sleeve_research_requests "
            "(request_id, trace_id, sleeve_id, underlying, scanner_finding_type, "
            " priority, summary, evidence_json, schema_version, emitted_at, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)"
        )
        bad = (
            "req-bad2",
            "trace-A",
            "A",
            "SPY",
            "totally_made_up",  # not in CHECK
            "normal",
            "x",
            "{}",
            1,
            "2026-05-01T00:00:00Z",
            "2026-05-01T00:00:00Z",
        )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(sql, bad)
            conn.commit()
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Revision graph
# ---------------------------------------------------------------------------


def test_0009_descends_from_0008(alembic_cfg):
    script = ScriptDirectory.from_config(alembic_cfg)
    rev = script.get_revision("0009")
    assert rev is not None
    assert rev.down_revision == "0008"


def test_revision_chain_includes_0009(alembic_cfg):
    script = ScriptDirectory.from_config(alembic_cfg)
    walk = [r.revision for r in script.walk_revisions(base="base", head="head")]
    assert "0009" in walk
    assert "0008" in walk


def test_alembic_head_is_at_least_0009(alembic_cfg, sqlite_path):
    command.upgrade(alembic_cfg, "head")
    conn = sqlite3.connect(sqlite_path)
    try:
        ver = conn.execute("SELECT version_num FROM alembic_version").fetchone()[0]
        assert ver >= "0009"
    finally:
        conn.close()
