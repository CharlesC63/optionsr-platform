"""Wave-3 adversarial tests for migration ``0005_risk_state``.

Existing :mod:`test_migration_dry_run` covers basic upgrade / downgrade /
round-trip of head. These tests add the *adversarial* guarantees the
Risk-Agent ledger relies on:

1. **Stepwise reversibility** — downgrading exactly one revision (head →
   0004) drops only the 0005 tables and leaves all earlier tables intact.
2. **Multi-cycle idempotency** — three full upgrade/downgrade cycles
   succeed without leaving residual tables behind.
3. **Real ON CONFLICT DO NOTHING** — inserting two rows with the same
   ``(trace_id, signal_id)`` into ``risk_no_trade_ledger`` succeeds and
   results in exactly one row (matching the
   :func:`risk.no_trade_ledger.persist` ON CONFLICT contract).
4. **Decisions UNIQUE** — same property for ``risk_decisions`` on
   ``(trace_id, decision_id)``.
5. **Downgrade really drops** — after downgrade to ``0004`` none of the
   three Risk tables remain (regression guard against an accidental
   ``op.drop_table(..., if_exists=True)`` becoming a no-op).
6. **Branch ordering** — head exists, includes 0005, and 0005 is
   reachable from base via the linear chain we expect.

These complement, not replace, the existing tests; this file is
read-only with respect to the rest of the codebase.
"""

from __future__ import annotations

import pathlib
import sqlite3

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect, text

# ---------------------------------------------------------------------------
# Fixtures (local copy — independent of the existing module's fixtures)
# ---------------------------------------------------------------------------


@pytest.fixture()
def alembic_cfg(tmp_path):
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
# Reversibility
# ---------------------------------------------------------------------------


def test_stepwise_downgrade_0005_to_0004_drops_only_risk_tables(alembic_cfg, db_url):
    """Upgrade exactly to 0005 then downgrade to 0004 — proves 0005's
    *own* downgrade() handler drops the 3 Risk tables and nothing more.

    Stopping at 0005 (instead of head) isolates this from later
    revisions like 0006.
    """
    command.upgrade(alembic_cfg, "0005")

    engine = create_engine(db_url, echo=False)
    at_0005 = set(inspect(engine).get_table_names())
    risk_tables = {"risk_portfolio_state", "risk_no_trade_ledger", "risk_decisions"}
    assert risk_tables.issubset(at_0005), (
        f"Sanity: missing risk tables at 0005: {risk_tables - at_0005}"
    )

    command.downgrade(alembic_cfg, "0004")

    engine = create_engine(db_url, echo=False)
    after = set(inspect(engine).get_table_names())

    # Risk tables gone
    assert risk_tables.isdisjoint(after), (
        f"Risk tables still present after downgrade: {risk_tables & after}"
    )
    # Everything that existed at 0005 minus the Risk tables must still be
    # present at 0004 (alembic_version excluded — it tracks the rev).
    preserved = (at_0005 - risk_tables) - {"alembic_version"}
    missing = preserved - after
    assert not missing, f"Non-risk tables incorrectly dropped: {missing}"
    # Conversely, no NEW non-risk tables should have appeared.
    extras = (after - at_0005) - {"alembic_version"}
    assert not extras, f"Unexpected tables appeared during downgrade: {extras}"


def test_three_upgrade_downgrade_cycles_idempotent(alembic_cfg, db_url):
    """Three full cycles must not leak tables nor fail."""
    risk_tables = {"risk_portfolio_state", "risk_no_trade_ledger", "risk_decisions"}

    for cycle in range(3):
        command.upgrade(alembic_cfg, "head")
        engine = create_engine(db_url, echo=False)
        present = set(inspect(engine).get_table_names())
        assert risk_tables.issubset(present), (
            f"cycle {cycle}: missing risk tables after upgrade: {risk_tables - present}"
        )

        command.downgrade(alembic_cfg, "base")
        engine = create_engine(db_url, echo=False)
        after = set(inspect(engine).get_table_names())
        # Only alembic_version may remain after base.
        leftover = after - {"alembic_version"}
        assert not leftover, f"cycle {cycle}: residual tables after downgrade: {leftover}"


def test_downgrade_to_base_clears_all_risk_tables(alembic_cfg, db_url):
    """Hard guard: downgrade to base really drops every Risk table."""
    command.upgrade(alembic_cfg, "head")
    command.downgrade(alembic_cfg, "base")

    engine = create_engine(db_url, echo=False)
    tables = set(inspect(engine).get_table_names())
    for t in ("risk_portfolio_state", "risk_no_trade_ledger", "risk_decisions"):
        assert t not in tables, f"table {t} survived downgrade to base"


# ---------------------------------------------------------------------------
# Real INSERT / ON CONFLICT semantics on SQLite
# ---------------------------------------------------------------------------


def test_no_trade_ledger_unique_trace_signal_enforced(alembic_cfg, db_url, tmp_path):
    """Two inserts with the same (trace_id, signal_id) must collide.

    This proves the UNIQUE constraint Risk Agent relies on for replay
    idempotency is actually enforced at the DB level, not just declared.
    """
    command.upgrade(alembic_cfg, "head")

    sqlite_path = str(tmp_path / "test_optionsr.db")
    conn = sqlite3.connect(sqlite_path)
    try:
        # Minimal-fields insert; SQLite is permissive about types and
        # unspecified-but-nullable columns. Use concrete strings.
        sql = (
            "INSERT INTO risk_no_trade_ledger "
            "(no_trade_id, trace_id, signal_id, sleeve_id, underlying, "
            " gate_failed, internal_reason, rejection_reason, candidate_data, "
            " rejected_at, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)"
        )
        row1 = (
            "nt-1",
            "trace-A",
            "sig-A",
            "sleeve-A",
            "AAPL",
            "circuit_breaker",
            "internal",
            "rejection",
            "{}",
            "2026-05-01T00:00:00Z",
            "2026-05-01T00:00:00Z",
        )
        row2 = (
            "nt-2",
            "trace-A",
            "sig-A",  # SAME (trace_id, signal_id)
            "sleeve-A",
            "AAPL",
            "circuit_breaker",
            "internal",
            "rejection",
            "{}",
            "2026-05-01T00:00:00Z",
            "2026-05-01T00:00:00Z",
        )
        conn.execute(sql, row1)
        conn.commit()

        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(sql, row2)
            conn.commit()
    finally:
        conn.close()


def test_no_trade_ledger_on_conflict_do_nothing_replay(alembic_cfg, db_url, tmp_path):
    """ON CONFLICT DO NOTHING (the production replay path) leaves a
    single row, matching the Risk Agent persist contract."""
    command.upgrade(alembic_cfg, "head")

    sqlite_path = str(tmp_path / "test_optionsr.db")
    conn = sqlite3.connect(sqlite_path)
    try:
        sql = (
            "INSERT INTO risk_no_trade_ledger "
            "(no_trade_id, trace_id, signal_id, sleeve_id, underlying, "
            " gate_failed, internal_reason, rejection_reason, candidate_data, "
            " rejected_at, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(trace_id, signal_id) DO NOTHING"
        )
        row = (
            "nt-1",
            "trace-B",
            "sig-B",
            "sleeve-A",
            "AAPL",
            "gate_4_ev",  # valid value per ck_rntl_gate_failed
            "ev too low",
            "below_threshold",
            "{}",
            "2026-05-01T00:00:00Z",
            "2026-05-01T00:00:00Z",
        )
        conn.execute(sql, row)
        # Replay with different no_trade_id but identical (trace_id, signal_id).
        replay = ("nt-2", *row[1:])
        conn.execute(sql, replay)
        conn.commit()

        n = conn.execute(
            "SELECT COUNT(*) FROM risk_no_trade_ledger WHERE trace_id=? AND signal_id=?",
            ("trace-B", "sig-B"),
        ).fetchone()[0]
        assert n == 1, f"expected exactly 1 row after replay, got {n}"

        # And the surviving row is the *first* one (no_trade_id = nt-1).
        nt = conn.execute(
            "SELECT no_trade_id FROM risk_no_trade_ledger WHERE trace_id=? AND signal_id=?",
            ("trace-B", "sig-B"),
        ).fetchone()[0]
        assert nt == "nt-1"
    finally:
        conn.close()


def test_risk_decisions_unique_trace_decision_enforced(alembic_cfg, db_url, tmp_path):
    """Same UNIQUE-constraint guarantee for risk_decisions on
    (trace_id, decision_id)."""
    command.upgrade(alembic_cfg, "head")

    sqlite_path = str(tmp_path / "test_optionsr.db")
    conn = sqlite3.connect(sqlite_path)
    try:
        sql = (
            "INSERT INTO risk_decisions "
            "(decision_id, trace_id, signal_id, sleeve_id, underlying, "
            " decision, payload, decided_at, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?)"
        )
        row1 = (
            "dec-1",
            "trace-X",
            "sig-X",
            "sleeve-A",
            "AAPL",
            "approved",
            "{}",
            "2026-05-01T00:00:00Z",
            "2026-05-01T00:00:00Z",
        )
        row2 = (
            "dec-1",  # SAME decision_id
            "trace-X",  # SAME trace_id
            "sig-X",
            "sleeve-A",
            "AAPL",
            "rejected",
            "{}",
            "2026-05-01T00:00:00Z",
            "2026-05-01T00:00:00Z",
        )
        conn.execute(sql, row1)
        conn.commit()
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(sql, row2)
            conn.commit()
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Revision graph
# ---------------------------------------------------------------------------


def test_0005_in_revision_chain_with_correct_parents(alembic_cfg):
    """Alembic's script directory exposes 0005 with parent 0004 and a
    descendant for 0006 — guards against accidental rebases."""
    script = ScriptDirectory.from_config(alembic_cfg)
    rev_0005 = script.get_revision("0005")
    assert rev_0005 is not None
    assert rev_0005.down_revision == "0004"
    # 0006 should descend from 0005 (Quant-G execution state).
    rev_0006 = script.get_revision("0006")
    assert rev_0006 is not None
    assert rev_0006.down_revision == "0005"

    # Walk base→head: 0005 must appear in the chain.
    walk = [r.revision for r in script.walk_revisions(base="base", head="head")]
    assert "0005" in walk
    assert "0004" in walk
    assert "0006" in walk


def test_alembic_version_advances_through_0005(alembic_cfg, db_url, tmp_path):
    """After upgrade, alembic_version row exists and a stepwise
    upgrade (base → 0005 → head) reaches head exactly."""
    command.upgrade(alembic_cfg, "0005")

    sqlite_path = str(tmp_path / "test_optionsr.db")
    conn = sqlite3.connect(sqlite_path)
    try:
        ver = conn.execute("SELECT version_num FROM alembic_version").fetchone()[0]
        assert ver == "0005"
    finally:
        conn.close()

    command.upgrade(alembic_cfg, "head")
    conn = sqlite3.connect(sqlite_path)
    try:
        ver = conn.execute("SELECT version_num FROM alembic_version").fetchone()[0]
        # head currently is 0006 — but we only assert ≥ 0005 to remain
        # robust if a 0007 lands later.
        assert ver >= "0005"
    finally:
        conn.close()


def test_upgrade_to_0005_creates_all_three_tables(alembic_cfg, db_url):
    """Stop *exactly* at 0005 (not head) and verify the three tables are
    in place — this isolates 0005's effect from later migrations."""
    command.upgrade(alembic_cfg, "0005")

    engine = create_engine(db_url, echo=False)
    tables = set(inspect(engine).get_table_names())
    for t in ("risk_portfolio_state", "risk_no_trade_ledger", "risk_decisions"):
        assert t in tables, f"missing {t} after upgrade to exactly 0005"

    # Probe SELECT on each — confirms the table is queryable, not just
    # listed in sqlite_master.
    with engine.connect() as conn:
        for t in ("risk_portfolio_state", "risk_no_trade_ledger", "risk_decisions"):
            n = conn.execute(text(f"SELECT COUNT(*) FROM {t}")).scalar()
            assert n == 0
