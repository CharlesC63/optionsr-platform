"""Wave-4 Tester additive coverage — migration ``0009_candidate_signals``.

Additive only: this file does NOT modify any existing test or source.

Audit findings driving these tests
----------------------------------
- **G-201** Existing ``test_three_upgrade_downgrade_cycles_clean_up`` uses
  ``head`` / ``base`` shorthand — it does NOT exercise ``downgrade()``
  in 0009 directly. This file adds 3x cycles **stepping explicitly to
  ``0009``/``0008``**, hitting the migration's own ``downgrade()``.
- **G-202** No existing test asserts that the four declared indexes on
  ``candidate_signals`` (sleeve_date, run, trace, underlying_date) are
  actually created by the migration.
- **G-203** No existing test asserts that the two declared indexes on
  ``sleeve_research_requests`` (sleeve_date, trace) are created.
- **G-204** No existing test pins the ``schema_version`` server defaults
  (2 for candidates, 1 for research requests).
- **G-205** No existing test asserts that the ``alembic_version`` table
  is populated correctly after a 3x explicit cycle (no orphaned rows).
- **G-206** No existing test verifies the JSONB postgres-only guard
  doesn't leak any unsupported syntax into the SQLite CREATE TABLE — we
  document this by inspecting the ``sql`` of the table CREATE on SQLite.
- **G-207** No existing test asserts ``rank`` accepts ``rank >= 1`` (the
  positive-boundary check). Existing test only asserts ``rank = 0`` is
  rejected; this file asserts ``rank = 1`` is accepted.
- **G-208** No existing test verifies UNIQUE constraint NAMES survive
  the migration (constraint introspection).

These tests use SQLite for portability, matching the rest of the suite.
"""

from __future__ import annotations

import pathlib
import sqlite3

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect

HYPO_TABLES = {"candidate_signals", "sleeve_research_requests"}

CANDIDATE_INDEXES = {
    "idx_candidate_signals_sleeve_date",
    "idx_candidate_signals_run",
    "idx_candidate_signals_trace",
    "idx_candidate_signals_underlying_date",
}
RESEARCH_INDEXES = {
    "idx_sleeve_research_requests_sleeve_date",
    "idx_sleeve_research_requests_trace",
}


# ---------------------------------------------------------------------------
# Fixtures (mirroring the existing test_migration_0009 conventions)
# ---------------------------------------------------------------------------


@pytest.fixture()
def alembic_cfg(tmp_path: pathlib.Path) -> Config:
    migrations_dir = pathlib.Path(__file__).parent.parent / "src" / "optionsr_db" / "migrations"
    cfg = Config()
    cfg.set_main_option("script_location", str(migrations_dir))
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{tmp_path}/test_optionsr.db")
    cfg.set_main_option("file_template", "%%(rev)s_%%(slug)s")
    return cfg


@pytest.fixture()
def db_url(tmp_path: pathlib.Path) -> str:
    return f"sqlite:///{tmp_path}/test_optionsr.db"


@pytest.fixture()
def sqlite_path(tmp_path: pathlib.Path) -> str:
    return str(tmp_path / "test_optionsr.db")


# ---------------------------------------------------------------------------
# 1. Three explicit 0009<->0008 round trips (G-201)
# ---------------------------------------------------------------------------


def test_three_explicit_0009_to_0008_cycles_are_clean(alembic_cfg: Config, db_url: str) -> None:
    """Run upgrade('0009') / downgrade('0008') three times in a row.

    This exercises the migration's own ``downgrade()`` directly — not via
    the ``base`` shorthand which calls every preceding migration's
    downgrade in chain. After every cycle:

      * Both hypothesis tables must be present at 0009.
      * Both hypothesis tables must be absent at 0008.
      * Tables owned by earlier migrations (any non-hypothesis table) must
        survive every cycle without loss.
    """
    # Get to revision 0008 once so the table inventory is stable.
    command.upgrade(alembic_cfg, "0008")
    engine = create_engine(db_url, echo=False)
    baseline_at_0008 = set(inspect(engine).get_table_names())
    # Sanity: hypothesis tables must NOT yet exist at 0008.
    assert HYPO_TABLES.isdisjoint(baseline_at_0008), (
        f"hypothesis tables present at 0008 baseline: {HYPO_TABLES & baseline_at_0008}"
    )

    for cycle in range(3):
        command.upgrade(alembic_cfg, "0009")
        engine = create_engine(db_url, echo=False)
        at_0009 = set(inspect(engine).get_table_names())
        assert HYPO_TABLES.issubset(at_0009), (
            f"cycle {cycle}: missing tables after upgrade to 0009: {HYPO_TABLES - at_0009}"
        )

        command.downgrade(alembic_cfg, "0008")
        engine = create_engine(db_url, echo=False)
        at_0008 = set(inspect(engine).get_table_names())
        assert HYPO_TABLES.isdisjoint(at_0008), (
            f"cycle {cycle}: hypothesis tables survived downgrade to 0008: {HYPO_TABLES & at_0008}"
        )
        # Earlier-migration tables must not have been collateral damage.
        missing = baseline_at_0008 - at_0008
        assert not missing, f"cycle {cycle}: earlier-migration tables disappeared: {missing}"


def test_three_explicit_cycles_leave_alembic_version_at_0008(
    alembic_cfg: Config, sqlite_path: str
) -> None:
    """After the final ``downgrade('0008')`` the alembic_version row must
    point at exactly ``0008`` — no orphans, no NULL, no leftover ``0009``.
    Tags G-205.
    """
    command.upgrade(alembic_cfg, "0008")
    for _ in range(3):
        command.upgrade(alembic_cfg, "0009")
        command.downgrade(alembic_cfg, "0008")

    conn = sqlite3.connect(sqlite_path)
    try:
        rows = conn.execute("SELECT version_num FROM alembic_version").fetchall()
        assert len(rows) == 1, f"alembic_version has {len(rows)} rows; expected 1"
        assert rows[0][0] == "0008", (
            f"alembic_version = {rows[0][0]!r} after 3x cycles, expected '0008'"
        )
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 2. Index inventory (G-202, G-203)
# ---------------------------------------------------------------------------


def test_candidate_signals_indexes_present(alembic_cfg: Config, db_url: str) -> None:
    """All four declared indexes on ``candidate_signals`` must exist."""
    command.upgrade(alembic_cfg, "0009")
    engine = create_engine(db_url, echo=False)
    inspector = inspect(engine)
    idx_names = {ix["name"] for ix in inspector.get_indexes("candidate_signals")}
    # ``unique=True`` UNIQUE constraints often appear in get_indexes() too;
    # we only care that the explicitly-named indexes are present.
    assert CANDIDATE_INDEXES.issubset(idx_names), (
        f"missing indexes on candidate_signals: {CANDIDATE_INDEXES - idx_names}"
    )


def test_sleeve_research_requests_indexes_present(alembic_cfg: Config, db_url: str) -> None:
    """Both declared indexes on ``sleeve_research_requests`` must exist."""
    command.upgrade(alembic_cfg, "0009")
    engine = create_engine(db_url, echo=False)
    inspector = inspect(engine)
    idx_names = {ix["name"] for ix in inspector.get_indexes("sleeve_research_requests")}
    assert RESEARCH_INDEXES.issubset(idx_names), (
        f"missing indexes on sleeve_research_requests: {RESEARCH_INDEXES - idx_names}"
    )


def test_indexes_dropped_on_downgrade(alembic_cfg: Config, db_url: str) -> None:
    """All 0009 indexes must vanish when the migration is reversed."""
    command.upgrade(alembic_cfg, "0009")
    command.downgrade(alembic_cfg, "0008")
    engine = create_engine(db_url, echo=False)
    inspector = inspect(engine)
    # Tables themselves are gone, so we walk the entire master schema for
    # any leftover index names. SQLite stores indexes in sqlite_master.
    with engine.connect() as conn:
        names = {
            r[0]
            for r in conn.exec_driver_sql(
                "SELECT name FROM sqlite_master WHERE type='index'"
            ).fetchall()
        }
    leftover = (CANDIDATE_INDEXES | RESEARCH_INDEXES) & names
    assert not leftover, f"indexes survived downgrade: {leftover}"
    # Inspector also confirms the tables themselves are gone.
    tables = set(inspector.get_table_names())
    assert HYPO_TABLES.isdisjoint(tables)


# ---------------------------------------------------------------------------
# 3. Schema version server defaults (G-204)
# ---------------------------------------------------------------------------


def test_schema_version_default_is_2_on_candidate_signals(
    alembic_cfg: Config, sqlite_path: str
) -> None:
    """Inserting a candidate without ``schema_version`` must yield 2."""
    command.upgrade(alembic_cfg, "0009")
    conn = sqlite3.connect(sqlite_path)
    try:
        # Omit schema_version from the INSERT column list.
        conn.execute(
            "INSERT INTO candidate_signals "
            "(id, trade_id, scan_run_id, signal_id, sleeve_id, underlying, "
            " strategy_type, expected_ev_per_dollar, p_win_base, "
            " ensemble_score, rank, regime_snapshot_json, candidate_payload, "
            " trace_id, scanned_at, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                1,
                "tid-default",
                "scan-1",
                "sig-1",
                "A",
                "SPY",
                "debit_spread",
                "0.10",
                "0.60",
                "12.0",
                1,
                "{}",
                "{}",
                "trace-1",
                "2026-05-01T00:00:00Z",
                "2026-05-01T00:00:00Z",
            ),
        )
        conn.commit()
        sv = conn.execute(
            "SELECT schema_version FROM candidate_signals WHERE trade_id=?",
            ("tid-default",),
        ).fetchone()[0]
        assert sv == 2, f"schema_version default = {sv!r}, expected 2"
    finally:
        conn.close()


def test_schema_version_default_is_1_on_research_requests(
    alembic_cfg: Config, sqlite_path: str
) -> None:
    """Research requests default to schema_version = 1."""
    command.upgrade(alembic_cfg, "0009")
    conn = sqlite3.connect(sqlite_path)
    try:
        conn.execute(
            "INSERT INTO sleeve_research_requests "
            "(id, request_id, trace_id, sleeve_id, underlying, "
            " scanner_finding_type, priority, summary, evidence_json, "
            " emitted_at, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (
                1,
                "req-default",
                "trace-1",
                "A",
                "SPY",
                "unusual_ensemble_score",
                "normal",
                "summary",
                "{}",
                "2026-05-01T00:00:00Z",
                "2026-05-01T00:00:00Z",
            ),
        )
        conn.commit()
        sv = conn.execute(
            "SELECT schema_version FROM sleeve_research_requests WHERE request_id=?",
            ("req-default",),
        ).fetchone()[0]
        assert sv == 1, f"schema_version default = {sv!r}, expected 1"
    finally:
        conn.close()


def test_priority_default_is_normal_on_research_requests(
    alembic_cfg: Config, sqlite_path: str
) -> None:
    """Research requests default to priority = 'normal'."""
    command.upgrade(alembic_cfg, "0009")
    conn = sqlite3.connect(sqlite_path)
    try:
        # Omit priority from the column list to rely on the server default.
        conn.execute(
            "INSERT INTO sleeve_research_requests "
            "(id, request_id, trace_id, sleeve_id, underlying, "
            " scanner_finding_type, summary, evidence_json, schema_version, "
            " emitted_at, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (
                1,
                "req-priority-default",
                "trace-1",
                "A",
                "SPY",
                "unusual_ensemble_score",
                "summary",
                "{}",
                1,
                "2026-05-01T00:00:00Z",
                "2026-05-01T00:00:00Z",
            ),
        )
        conn.commit()
        priority = conn.execute(
            "SELECT priority FROM sleeve_research_requests WHERE request_id=?",
            ("req-priority-default",),
        ).fetchone()[0]
        assert priority == "normal", f"priority default = {priority!r}, expected 'normal'"
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 4. JSONB guard portability (G-206)
# ---------------------------------------------------------------------------


def test_sqlite_create_does_not_contain_jsonb_keyword(
    alembic_cfg: Config, sqlite_path: str
) -> None:
    """The Postgres-only ``ALTER TABLE ... SET DATA TYPE JSONB`` block in
    the migration is guarded by ``_is_postgres()``. Verify the SQLite
    ``CREATE TABLE`` SQL stored in ``sqlite_master`` does NOT contain the
    JSONB keyword (which would indicate the guard was bypassed).
    """
    command.upgrade(alembic_cfg, "0009")
    conn = sqlite3.connect(sqlite_path)
    try:
        rows = conn.execute(
            "SELECT name, sql FROM sqlite_master WHERE type='table' AND name IN (?, ?)",
            tuple(HYPO_TABLES),
        ).fetchall()
        assert len(rows) == 2, f"expected 2 hypothesis tables, found {[r[0] for r in rows]}"
        for name, ddl in rows:
            assert ddl is not None, f"table {name} has no DDL stored"
            # JSONB is a Postgres-only type. Ensure it didn't leak.
            assert "JSONB" not in ddl.upper().replace("JSON_BUILD_OBJECT", ""), (
                f"table {name} DDL contains JSONB keyword (guard bypassed): {ddl!r}"
            )
            # On SQLite the JSON columns must end up as TEXT.
            assert "TEXT" in ddl.upper(), f"table {name} DDL has no TEXT columns: {ddl!r}"
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 5. Boundary CHECK semantics (G-207)
# ---------------------------------------------------------------------------


def test_rank_check_accepts_rank_one(alembic_cfg: Config, sqlite_path: str) -> None:
    """Existing test asserts rank=0 is rejected. This test asserts the
    boundary case rank=1 is ACCEPTED (the CHECK is ``rank >= 1``).
    """
    command.upgrade(alembic_cfg, "0009")
    conn = sqlite3.connect(sqlite_path)
    try:
        conn.execute(
            "INSERT INTO candidate_signals "
            "(id, trade_id, scan_run_id, signal_id, sleeve_id, underlying, "
            " strategy_type, expected_ev_per_dollar, p_win_base, "
            " ensemble_score, rank, regime_snapshot_json, candidate_payload, "
            " trace_id, schema_version, scanned_at, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                1,
                "tid-rank1",
                "scan-1",
                "sig-1",
                "A",
                "SPY",
                "debit_spread",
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
            ),
        )
        conn.commit()
        n = conn.execute("SELECT COUNT(*) FROM candidate_signals WHERE rank=1").fetchone()[0]
        assert n == 1, "rank=1 was rejected; CHECK constraint too tight"
    finally:
        conn.close()


def test_rank_check_rejects_negative_rank(alembic_cfg: Config, sqlite_path: str) -> None:
    """rank = -5 must be rejected by the CHECK constraint."""
    command.upgrade(alembic_cfg, "0009")
    conn = sqlite3.connect(sqlite_path)
    try:
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO candidate_signals "
                "(id, trade_id, scan_run_id, signal_id, sleeve_id, underlying, "
                " strategy_type, expected_ev_per_dollar, p_win_base, "
                " ensemble_score, rank, regime_snapshot_json, candidate_payload, "
                " trace_id, schema_version, scanned_at, created_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    1,
                    "tid-rankneg",
                    "scan-1",
                    "sig-1",
                    "A",
                    "SPY",
                    "debit_spread",
                    "0.10",
                    "0.60",
                    "12.0",
                    -5,
                    "{}",
                    "{}",
                    "trace-1",
                    2,
                    "2026-05-01T00:00:00Z",
                    "2026-05-01T00:00:00Z",
                ),
            )
            conn.commit()
    finally:
        conn.close()


def test_priority_check_accepts_all_three_levels(alembic_cfg: Config, sqlite_path: str) -> None:
    """All three valid priorities ('low','normal','high') must be accepted."""
    command.upgrade(alembic_cfg, "0009")
    conn = sqlite3.connect(sqlite_path)
    try:
        for i, p in enumerate(("low", "normal", "high"), start=1):
            conn.execute(
                "INSERT INTO sleeve_research_requests "
                "(id, request_id, trace_id, sleeve_id, underlying, "
                " scanner_finding_type, priority, summary, evidence_json, "
                " schema_version, emitted_at, created_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    i,
                    f"req-{p}",
                    "trace-A",
                    "A",
                    "SPY",
                    "unusual_ensemble_score",
                    p,
                    "x",
                    "{}",
                    1,
                    "2026-05-01T00:00:00Z",
                    "2026-05-01T00:00:00Z",
                ),
            )
        conn.commit()
        n = conn.execute("SELECT COUNT(*) FROM sleeve_research_requests").fetchone()[0]
        assert n == 3, f"expected 3 priority levels, got {n}"
    finally:
        conn.close()


def test_finding_type_check_accepts_all_documented_values(
    alembic_cfg: Config, sqlite_path: str
) -> None:
    """All eight documented finding types must be accepted by CHECK."""
    command.upgrade(alembic_cfg, "0009")
    conn = sqlite3.connect(sqlite_path)
    try:
        finding_types = (
            "unusual_ensemble_score",
            "unexpected_regime_alignment",
            "novel_signal_combination",
            "spread_anomaly",
            "volume_anomaly",
            "skew_anomaly",
            "term_structure_anomaly",
            "other",
        )
        for i, ft in enumerate(finding_types, start=1):
            conn.execute(
                "INSERT INTO sleeve_research_requests "
                "(id, request_id, trace_id, sleeve_id, underlying, "
                " scanner_finding_type, priority, summary, evidence_json, "
                " schema_version, emitted_at, created_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    i,
                    f"req-{i}",
                    "trace-A",
                    "A",
                    "SPY",
                    ft,
                    "normal",
                    "x",
                    "{}",
                    1,
                    "2026-05-01T00:00:00Z",
                    "2026-05-01T00:00:00Z",
                ),
            )
        conn.commit()
        n = conn.execute(
            "SELECT COUNT(DISTINCT scanner_finding_type) FROM sleeve_research_requests"
        ).fetchone()[0]
        assert n == len(finding_types), f"only {n}/{len(finding_types)} finding types accepted"
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 6. UNIQUE constraint introspection (G-208)
# ---------------------------------------------------------------------------


def test_unique_constraint_names_present_after_upgrade(alembic_cfg: Config, db_url: str) -> None:
    """Both UNIQUE constraints must be retrievable by their declared names.

    The migration declares:
      - ``uq_candidate_signals_trade_id`` on ``candidate_signals``
      - ``uq_sleeve_research_requests_request_id`` on
        ``sleeve_research_requests``

    SQLite reports these via ``inspector.get_unique_constraints``.
    """
    command.upgrade(alembic_cfg, "0009")
    engine = create_engine(db_url, echo=False)
    inspector = inspect(engine)

    cand_uniques = inspector.get_unique_constraints("candidate_signals")
    cand_names = {u["name"] for u in cand_uniques}
    assert "uq_candidate_signals_trade_id" in cand_names, (
        f"named UNIQUE missing on candidate_signals; saw {cand_names}"
    )

    req_uniques = inspector.get_unique_constraints("sleeve_research_requests")
    req_names = {u["name"] for u in req_uniques}
    assert "uq_sleeve_research_requests_request_id" in req_names, (
        f"named UNIQUE missing on sleeve_research_requests; saw {req_names}"
    )


# ---------------------------------------------------------------------------
# 7. Idempotency at table-content level
# ---------------------------------------------------------------------------


def test_three_cycle_round_trip_does_not_persist_data_across_downgrades(
    alembic_cfg: Config, sqlite_path: str
) -> None:
    """A row inserted at 0009 must NOT survive the downgrade to 0008.

    This exercises the migration's own ``downgrade()`` (which DROPs the
    tables). After a 3x cycle the surviving DB must have zero rows in
    each hypothesis table.
    """
    for _ in range(3):
        command.upgrade(alembic_cfg, "0009")
        conn = sqlite3.connect(sqlite_path)
        try:
            conn.execute(
                "INSERT INTO candidate_signals "
                "(id, trade_id, scan_run_id, signal_id, sleeve_id, underlying, "
                " strategy_type, expected_ev_per_dollar, p_win_base, "
                " ensemble_score, rank, regime_snapshot_json, "
                " candidate_payload, trace_id, schema_version, "
                " scanned_at, created_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    1,
                    "tid-cycle",
                    "scan-1",
                    "sig-1",
                    "A",
                    "SPY",
                    "debit_spread",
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
                ),
            )
            conn.commit()
        finally:
            conn.close()
        command.downgrade(alembic_cfg, "0008")

    # Final state: at 0008, hypothesis tables don't exist.
    conn = sqlite3.connect(sqlite_path)
    try:
        present = {
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name IN (?, ?)",
                tuple(HYPO_TABLES),
            ).fetchall()
        }
        assert not present, f"hypothesis tables persisted across cycles: {present}"
    finally:
        conn.close()
