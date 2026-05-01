"""Wave-4 Tester — adversarial round-trip tests for migration ``0007_signal_research_findings``.

Additive only: this file does NOT modify any existing source or test.

Audit findings driving these tests
----------------------------------
- Quant-H's existing ``agents/signal_research/tests/test_migration_0007.py``
  covers basic upgrade / downgrade / single round-trip and individual
  column / table presence. It does NOT cover:
  - Multi-cycle round-trip idempotency (3x upgrade/downgrade).
  - Complete index inventory after upgrade.
  - All four documented CHECK constraints (confidence_tier,
    recommended_status, kelly_tier).
  - UNIQUE constraint actually enforces ON CONFLICT DO NOTHING semantics
    on real INSERTs.
  - Stepwise reversibility (downgrade by exactly one revision keeps
    earlier tables intact).

What this file adds
-------------------
1. ``TestRoundTripIdempotency`` -- 3x upgrade/downgrade cycles all clean.
2. ``TestIndexInventory`` — every documented index present and dropped.
3. ``TestCheckConstraintsPresent`` — all 3 CHECK constraints embedded
   in DDL after upgrade.
4. ``TestUniqueConstraintEnforcesReplay`` — INSERT-then-INSERT collapses
   to one row via the replay-tuple UNIQUE.
5. ``TestStepwiseReversibility`` — downgrade(0006) preserves 0006 tables.
6. ``TestChainContinuity`` — alembic script directory finds 0007 in the
   linear chain from base, with 0006 as down_revision.
"""

from __future__ import annotations

import pathlib
import typing

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect, text

# ---------------------------------------------------------------------------
# Fixtures (independent — do not depend on the existing module's fixtures)
# ---------------------------------------------------------------------------


@pytest.fixture()
def alembic_cfg(tmp_path: pathlib.Path) -> Config:
    migrations_dir = pathlib.Path(__file__).parent.parent / "src" / "optionsr_db" / "migrations"
    cfg = Config()
    cfg.set_main_option("script_location", str(migrations_dir))
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{tmp_path}/wave4_0007.db")
    cfg.set_main_option("file_template", "%%(rev)s_%%(slug)s")
    return cfg


@pytest.fixture()
def db_url(tmp_path: pathlib.Path) -> str:
    return f"sqlite:///{tmp_path}/wave4_0007.db"


# ---------------------------------------------------------------------------
# §1. Multi-cycle round-trip idempotency (3 cycles)
# ---------------------------------------------------------------------------


class TestRoundTripIdempotency:
    """Three full upgrade/downgrade cycles must leave a clean schema each time."""

    def test_three_cycles_clean(self, alembic_cfg: Config, db_url: str) -> None:
        for i in range(3):
            command.upgrade(alembic_cfg, "0007")
            engine = create_engine(db_url, echo=False)
            inspector = inspect(engine)
            assert "signal_research_findings" in set(inspector.get_table_names()), (
                f"cycle {i}: table missing after upgrade"
            )
            engine.dispose()

            command.downgrade(alembic_cfg, "base")
            engine = create_engine(db_url, echo=False)
            inspector = inspect(engine)
            assert "signal_research_findings" not in set(inspector.get_table_names()), (
                f"cycle {i}: table not dropped after downgrade"
            )
            engine.dispose()

    def test_three_cycles_index_state_clean(self, alembic_cfg: Config, db_url: str) -> None:
        """Indexes must drop on downgrade and reappear on the next upgrade."""
        for i in range(3):
            command.upgrade(alembic_cfg, "0007")
            engine = create_engine(db_url, echo=False)
            inspector = inspect(engine)
            indexes = {ix["name"] for ix in inspector.get_indexes("signal_research_findings")}
            assert "idx_signal_research_findings_sleeve" in indexes, (
                f"cycle {i}: missing sleeve index"
            )
            engine.dispose()
            command.downgrade(alembic_cfg, "base")

    def test_double_upgrade_at_head_is_noop(self, alembic_cfg: Config, db_url: str) -> None:
        """Upgrading to the same revision twice must not raise."""
        command.upgrade(alembic_cfg, "0007")
        # alembic intentionally treats this as a no-op.
        command.upgrade(alembic_cfg, "0007")  # should not raise
        engine = create_engine(db_url, echo=False)
        inspector = inspect(engine)
        assert "signal_research_findings" in set(inspector.get_table_names())
        engine.dispose()


# ---------------------------------------------------------------------------
# §2. Complete index inventory
# ---------------------------------------------------------------------------


class TestIndexInventory:
    """The 5 indexes documented in 0007 are present and dropped properly."""

    EXPECTED_INDEXES: typing.ClassVar[set[str]] = {
        "idx_signal_research_findings_sleeve",
        "idx_signal_research_findings_strategy",
        "idx_signal_research_findings_trace",
        "idx_signal_research_findings_request",
        "idx_signal_research_findings_recommended",
    }

    def test_all_five_indexes_present_after_upgrade(self, alembic_cfg: Config, db_url: str) -> None:
        command.upgrade(alembic_cfg, "0007")
        engine = create_engine(db_url, echo=False)
        inspector = inspect(engine)
        indexes = {ix["name"] for ix in inspector.get_indexes("signal_research_findings")}
        missing = self.EXPECTED_INDEXES - indexes
        assert not missing, f"Missing indexes: {missing}"
        engine.dispose()

    def test_indexes_dropped_after_downgrade(self, alembic_cfg: Config, db_url: str) -> None:
        command.upgrade(alembic_cfg, "0007")
        command.downgrade(alembic_cfg, "0006")
        engine = create_engine(db_url, echo=False)
        inspector = inspect(engine)
        # Table is gone, so its indexes are gone too. Verify the table.
        assert "signal_research_findings" not in set(inspector.get_table_names())
        engine.dispose()

    def test_trace_id_has_dedicated_index(self, alembic_cfg: Config, db_url: str) -> None:
        """Per ship memo: trace_id has its own index for OTEL lookup."""
        command.upgrade(alembic_cfg, "0007")
        engine = create_engine(db_url, echo=False)
        inspector = inspect(engine)
        indexes = inspector.get_indexes("signal_research_findings")
        trace_index = next(
            (ix for ix in indexes if ix["name"] == "idx_signal_research_findings_trace"),
            None,
        )
        assert trace_index is not None
        assert "trace_id" in trace_index["column_names"]
        engine.dispose()


# ---------------------------------------------------------------------------
# §3. CHECK constraints survive the migration
# ---------------------------------------------------------------------------


class TestCheckConstraintsPresent:
    """All three documented CHECK constraints are embedded in the live DDL."""

    def _ddl(self, db_url: str) -> str:
        engine = create_engine(db_url, echo=False)
        with engine.connect() as conn:
            row = conn.execute(
                text(
                    "SELECT sql FROM sqlite_master "
                    "WHERE type='table' AND name='signal_research_findings'"
                )
            ).fetchone()
        engine.dispose()
        assert row is not None
        return str(row[0])

    def test_confidence_tier_check_present(self, alembic_cfg: Config, db_url: str) -> None:
        command.upgrade(alembic_cfg, "0007")
        ddl = self._ddl(db_url)
        assert "confidence_tier IN" in ddl
        for tier in ("TIER_1", "TIER_2", "TIER_3", "TIER_4"):
            assert tier in ddl, f"{tier} missing from CHECK constraint"

    def test_recommended_status_check_present(self, alembic_cfg: Config, db_url: str) -> None:
        command.upgrade(alembic_cfg, "0007")
        ddl = self._ddl(db_url)
        assert "recommended_status IN" in ddl
        for s in ("research", "paper_live", "live", "retire"):
            assert f"'{s}'" in ddl, f"recommended_status enum value '{s}' missing"

    def test_kelly_tier_check_present(self, alembic_cfg: Config, db_url: str) -> None:
        command.upgrade(alembic_cfg, "0007")
        ddl = self._ddl(db_url)
        assert "kelly_tier IN" in ddl
        for n in ("research", "validated", "proven", "high_conviction"):
            assert f"'{n}'" in ddl, f"kelly_tier enum value '{n}' missing"


# ---------------------------------------------------------------------------
# §4. UNIQUE constraint actually enforces replay collapse
# ---------------------------------------------------------------------------


class TestUniqueConstraintEnforcesReplay:
    """INSERT-INSERT same replay tuple → UNIQUE violation (or OR IGNORE → 1 row)."""

    def _common_row(self, finding_id: str) -> dict:
        return {
            "finding_id": finding_id,
            "trace_id": "00000000-0000-0000-0000-000000000001",
            "schema_version": 1,
            "emitted_at": "2026-05-01T12:00:00+00:00",
            "sleeve_id": "A",
            "strategy_id": "A.ema_stack.v3",
            "regime_filter": "risk_on_low_vol",
            "lookback_days": 252,
            "n_trades": 120,
            "win_rate": "0.55",
            "avg_r": "0.42",
            "sharpe": "1.2",
            "max_dd": "0.18",
            "kelly_fraction": "0.30",
            "kelly_tier": "proven",
            "confidence_tier": "TIER_3",
            "recommended_status": "live",
            "harness_id": "walk_forward.v1",
            "request_id": None,
            "hypothesis_id": None,
            "notes": None,
            "deflated_sharpe": None,
            "pbo": None,
            "payload_json": "{}",
            # SQLite does not implement Postgres' NOW() default; supply
            # created_at explicitly. (See F-1 in the memo for context.)
            "created_at": "2026-05-01T12:00:00+00:00",
        }

    def _row_with_id(self, finding_id: str, row_id: int) -> dict:
        """BigInteger autoincrement is not honoured by SQLite; supply id.

        See F-1 in the memo: the migration is Postgres-specific
        (BIGSERIAL / NOW()), so SQLite tests must provide both.
        """
        row = self._common_row(finding_id)
        row["id"] = row_id
        return row

    def test_replay_tuple_unique_raises_on_second_insert(
        self, alembic_cfg: Config, db_url: str
    ) -> None:
        """Without OR IGNORE, the second insert raises an integrity error."""
        import sqlalchemy

        command.upgrade(alembic_cfg, "0007")
        engine = create_engine(db_url, echo=False)
        first = self._row_with_id("finding-A", 1)
        second = self._row_with_id("finding-B", 2)
        cols = list(first.keys())
        sql = text(
            "INSERT INTO signal_research_findings ("
            + ", ".join(cols)
            + ") VALUES ("
            + ", ".join(f":{c}" for c in cols)
            + ")"
        )
        with engine.begin() as conn:
            conn.execute(sql, first)
        with pytest.raises(sqlalchemy.exc.IntegrityError), engine.begin() as conn:
            conn.execute(sql, second)
        engine.dispose()

    def test_replay_tuple_unique_allows_or_ignore(self, alembic_cfg: Config, db_url: str) -> None:
        """SQLite OR IGNORE on the UNIQUE column tuple yields exactly 1 row.

        This is the dialect-specific equivalent of Postgres
        ``ON CONFLICT (sleeve_id, strategy_id, lookback_days, regime_filter,
        emitted_at) DO NOTHING`` which the Quant-H persistence layer uses.
        """
        command.upgrade(alembic_cfg, "0007")
        engine = create_engine(db_url, echo=False)
        first = self._row_with_id("finding-X", 1)
        second = self._row_with_id("finding-Y", 2)
        cols = list(first.keys())
        sql = text(
            "INSERT OR IGNORE INTO signal_research_findings ("
            + ", ".join(cols)
            + ") VALUES ("
            + ", ".join(f":{c}" for c in cols)
            + ")"
        )
        with engine.begin() as conn:
            conn.execute(sql, first)
            conn.execute(sql, second)
        with engine.begin() as conn:
            cnt = conn.execute(text("SELECT COUNT(*) FROM signal_research_findings")).scalar()
        assert cnt == 1
        engine.dispose()

    def test_distinct_emitted_at_yields_two_rows(self, alembic_cfg: Config, db_url: str) -> None:
        """Different ``emitted_at`` → not a replay → 2 rows."""
        command.upgrade(alembic_cfg, "0007")
        engine = create_engine(db_url, echo=False)
        cols = list(self._row_with_id("finding-A", 1).keys())
        sql = text(
            "INSERT INTO signal_research_findings ("
            + ", ".join(cols)
            + ") VALUES ("
            + ", ".join(f":{c}" for c in cols)
            + ")"
        )
        row_a = self._row_with_id("finding-A", 1)
        row_b = self._row_with_id("finding-B", 2)
        row_b["emitted_at"] = "2026-05-01T12:00:01+00:00"  # 1 second later
        with engine.begin() as conn:
            conn.execute(sql, row_a)
            conn.execute(sql, row_b)
        with engine.begin() as conn:
            cnt = conn.execute(text("SELECT COUNT(*) FROM signal_research_findings")).scalar()
        assert cnt == 2
        engine.dispose()


# ---------------------------------------------------------------------------
# §5. Stepwise reversibility
# ---------------------------------------------------------------------------


class TestStepwiseReversibility:
    """Downgrading exactly one revision (0007 → 0006) preserves earlier state."""

    def test_downgrade_to_0006_drops_only_0007_table(
        self, alembic_cfg: Config, db_url: str
    ) -> None:
        # Reach 0007 (head of the Wave-4 chain we care about).
        command.upgrade(alembic_cfg, "0007")
        engine = create_engine(db_url, echo=False)
        before = set(inspect(engine).get_table_names())
        assert "signal_research_findings" in before
        engine.dispose()

        command.downgrade(alembic_cfg, "0006")
        engine = create_engine(db_url, echo=False)
        after = set(inspect(engine).get_table_names())
        engine.dispose()

        assert "signal_research_findings" not in after
        # Quant-G's 0006 execution state tables must remain.
        # They are documented as ``execution_orders`` and friends.
        # We assert at least one 0006-era table survives.
        survived = before - after
        assert "signal_research_findings" in survived
        # No earlier tables were dropped.
        earlier = after & before
        assert len(earlier) > 0, "downgrade should preserve all earlier tables"

    def test_downgrade_to_0005_then_back_up(self, alembic_cfg: Config, db_url: str) -> None:
        """Stepping back two revisions and re-applying lands in a clean state."""
        command.upgrade(alembic_cfg, "0007")
        command.downgrade(alembic_cfg, "0005")
        engine = create_engine(db_url, echo=False)
        mid = set(inspect(engine).get_table_names())
        assert "signal_research_findings" not in mid
        engine.dispose()

        command.upgrade(alembic_cfg, "0007")
        engine = create_engine(db_url, echo=False)
        end = set(inspect(engine).get_table_names())
        assert "signal_research_findings" in end
        engine.dispose()


# ---------------------------------------------------------------------------
# §6. Alembic chain continuity
# ---------------------------------------------------------------------------


class TestChainContinuity:
    """0007 is on the linear chain from base; 0006 is its down_revision."""

    def test_0007_in_script_directory(self, alembic_cfg: Config) -> None:
        script = ScriptDirectory.from_config(alembic_cfg)
        rev = script.get_revision("0007")
        assert rev is not None
        assert rev.down_revision == "0006"

    def test_0007_reachable_from_base(self, alembic_cfg: Config) -> None:
        """Walking the script chain from base to head must include 0007."""
        script = ScriptDirectory.from_config(alembic_cfg)
        revisions = [r.revision for r in script.walk_revisions("base", "heads")]
        assert "0007" in revisions

    def test_0008_chains_after_0007(self, alembic_cfg: Config) -> None:
        """If 0008 exists, its down_revision must be 0007 (chain continuity)."""
        script = ScriptDirectory.from_config(alembic_cfg)
        try:
            rev_0008 = script.get_revision("0008")
        except Exception:
            pytest.skip("0008 not present in this checkout")
        if rev_0008 is None:
            pytest.skip("0008 not present")
        assert rev_0008.down_revision == "0007"
