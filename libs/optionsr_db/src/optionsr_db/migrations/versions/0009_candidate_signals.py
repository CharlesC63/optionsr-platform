"""Hypothesis Agent candidate-signal persistence.

Revision ID: 0009
Revises: 0008
Create Date: 2026-05-01

Quant-J deliverable: durable audit trail for every candidate the
Hypothesis Agent emits.

Tables created:
  - candidate_signals          (one row per candidate, replay-safe via
                                 UNIQUE(trade_id))
  - sleeve_research_requests  (one row per sleeve_research_request emitted
                                 to Signal Research, replay-safe via
                                 UNIQUE(request_id))

Design notes:
  - down_revision is '0008' (Quant-I Regime migration owns 0008).
  - All timestamp columns are TIMESTAMPTZ (timezone-aware).
  - JSONB used on Postgres; sa.Text on SQLite via the ``_is_postgres()``
    guard so alembic dry-run passes on both.
  - UNIQUE(trade_id) on candidate_signals — one durable record per
    Hypothesis-issued candidate, idempotent on replay
    (ON CONFLICT (trade_id) DO NOTHING).
  - UNIQUE(request_id) on sleeve_research_requests — same property for
    research requests.
  - Reversible: downgrade() drops both tables in reverse dep order.

Authority: Quant-J (Hypothesis Agent deliverable)
Lock: 16 (Postgres-in-Docker), 17 (review board)
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic
revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _is_postgres() -> bool:
    """Return True when running against a Postgres backend."""
    bind = op.get_bind()
    return bind.dialect.name == "postgresql"


def upgrade() -> None:
    """Create the two Hypothesis Agent state tables."""

    # ------------------------------------------------------------------ #
    #  candidate_signals                                                  #
    # ------------------------------------------------------------------ #
    op.create_table(
        "candidate_signals",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("trade_id", sa.Text(), nullable=False),
        sa.Column("scan_run_id", sa.Text(), nullable=False),
        sa.Column("signal_id", sa.Text(), nullable=False),
        sa.Column("sleeve_id", sa.Text(), nullable=False),
        sa.Column("underlying", sa.Text(), nullable=False),
        sa.Column("strategy_type", sa.Text(), nullable=False),
        sa.Column("expiry_date", sa.Text(), nullable=True),
        sa.Column("target_dte", sa.Integer(), nullable=True),
        sa.Column("expected_ev_per_dollar", sa.Text(), nullable=False),
        sa.Column("p_win_base", sa.Text(), nullable=False),
        sa.Column("p_win_haircut", sa.Text(), nullable=True),
        sa.Column("ensemble_score", sa.Text(), nullable=False),
        sa.Column("rank", sa.Integer(), nullable=False),
        sa.Column("delta_per_contract", sa.Text(), nullable=True),
        sa.Column("vega_per_contract", sa.Text(), nullable=True),
        sa.Column("bid_ask_spread_pct", sa.Text(), nullable=True),
        sa.Column("debit_per_contract", sa.Text(), nullable=True),
        sa.Column("contract_multiplier", sa.Integer(), nullable=True),
        sa.Column("kelly_fraction", sa.Text(), nullable=True),
        sa.Column("expected_mid", sa.Text(), nullable=True),
        sa.Column("n_live_trades", sa.Integer(), nullable=True),
        sa.Column("ema_stack_aligned", sa.Boolean(), nullable=True),
        sa.Column("tenor_matched", sa.Boolean(), nullable=True),
        sa.Column("uw_filters_passed", sa.Boolean(), nullable=True),
        sa.Column("regime_snapshot_json", sa.Text(), nullable=False),
        sa.Column("candidate_payload", sa.Text(), nullable=False),
        sa.Column("trace_id", sa.Text(), nullable=False),
        sa.Column("schema_version", sa.Integer(), server_default=sa.text("2"), nullable=False),
        sa.Column("scanned_at", sa.TIMESTAMP(timezone=True), nullable=False),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.text("NOW()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "strategy_type IN ('debit_spread','credit_spread','iron_condor',"
            "'iron_butterfly','naked_put','covered_call','calendar_spread',"
            "'diagonal_spread','long_call','long_put','straddle','strangle')",
            name="ck_candidate_signals_strategy_type",
        ),
        sa.CheckConstraint(
            "rank >= 1",
            name="ck_candidate_signals_rank_positive",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("trade_id", name="uq_candidate_signals_trade_id"),
    )
    op.create_index(
        "idx_candidate_signals_sleeve_date",
        "candidate_signals",
        ["sleeve_id", sa.text("scanned_at DESC")],
    )
    op.create_index(
        "idx_candidate_signals_run",
        "candidate_signals",
        ["scan_run_id"],
    )
    op.create_index(
        "idx_candidate_signals_trace",
        "candidate_signals",
        ["trace_id"],
    )
    op.create_index(
        "idx_candidate_signals_underlying_date",
        "candidate_signals",
        ["underlying", sa.text("scanned_at DESC")],
    )

    # ------------------------------------------------------------------ #
    #  sleeve_research_requests                                            #
    # ------------------------------------------------------------------ #
    op.create_table(
        "sleeve_research_requests",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("request_id", sa.Text(), nullable=False),
        sa.Column("trace_id", sa.Text(), nullable=False),
        sa.Column("sleeve_id", sa.Text(), nullable=False),
        sa.Column("underlying", sa.Text(), nullable=False),
        sa.Column("scanner_finding_type", sa.Text(), nullable=False),
        sa.Column("priority", sa.Text(), nullable=False, server_default=sa.text("'normal'")),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("evidence_json", sa.Text(), nullable=False),
        sa.Column("regime_snapshot_json", sa.Text(), nullable=True),
        sa.Column("candidate_signal_id", sa.Text(), nullable=True),
        sa.Column("schema_version", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column("emitted_at", sa.TIMESTAMP(timezone=True), nullable=False),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.text("NOW()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "priority IN ('low','normal','high')",
            name="ck_sleeve_research_requests_priority",
        ),
        sa.CheckConstraint(
            "scanner_finding_type IN ('unusual_ensemble_score',"
            "'unexpected_regime_alignment','novel_signal_combination',"
            "'spread_anomaly','volume_anomaly','skew_anomaly',"
            "'term_structure_anomaly','other')",
            name="ck_sleeve_research_requests_finding_type",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("request_id", name="uq_sleeve_research_requests_request_id"),
    )
    op.create_index(
        "idx_sleeve_research_requests_sleeve_date",
        "sleeve_research_requests",
        ["sleeve_id", sa.text("emitted_at DESC")],
    )
    op.create_index(
        "idx_sleeve_research_requests_trace",
        "sleeve_research_requests",
        ["trace_id"],
    )

    # ------------------------------------------------------------------ #
    #  JSONB upgrade (Postgres only)                                       #
    # ------------------------------------------------------------------ #
    if _is_postgres():
        for table, cols in (
            ("candidate_signals", ("regime_snapshot_json", "candidate_payload")),
            ("sleeve_research_requests", ("evidence_json", "regime_snapshot_json")),
        ):
            for col in cols:
                op.execute(
                    f"ALTER TABLE {table} ALTER COLUMN {col} SET DATA TYPE JSONB USING {col}::jsonb"
                )


def downgrade() -> None:
    """Drop both Hypothesis Agent state tables (reverse of upgrade)."""
    op.drop_table("sleeve_research_requests")
    op.drop_table("candidate_signals")
