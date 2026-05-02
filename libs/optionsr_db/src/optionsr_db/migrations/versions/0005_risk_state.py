"""Risk Agent state tables.

Revision ID: 0005
Revises: 0004
Create Date: 2026-05-01

Tables created:
  - risk_portfolio_state  (open positions / greeks for crash-recovery hydrate)
  - risk_no_trade_ledger  (every Risk rejection — quarterly review)
  - risk_decisions        (audit trail of every approved/rejected decision)

Design notes:
  - down_revision is '0004' (Quant-E Monitor migration owns 0004).
  - Quant-G's execution-state migration is 0006 with down_revision '0005'.
  - All timestamp columns are TIMESTAMPTZ (timezone-aware).
  - JSONB used for structured payload columns; sa.JSON() falls back to TEXT
    on SQLite for the alembic dry-run.
  - risk_no_trade_ledger has UNIQUE (trace_id, signal_id) for idempotent
    replay (matches the ON CONFLICT DO NOTHING in
    :mod:`risk.no_trade_ledger`).
  - risk_decisions has UNIQUE (trace_id, decision_id) for the same reason.
  - Reversible: downgrade() drops all three tables in reverse dependency
    order.

Authority: Quant-F (Risk Agent deliverable)
Lock: 16 (Postgres-in-Docker), 17 (review board)
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic
revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _is_postgres() -> bool:
    """Return True when running against a Postgres backend."""
    bind = op.get_bind()
    return bind.dialect.name == "postgresql"


def upgrade() -> None:
    """Create all Risk Agent state tables and indexes."""

    # ------------------------------------------------------------------ #
    #  risk_portfolio_state — open positions snapshot                     #
    # ------------------------------------------------------------------ #
    op.create_table(
        "risk_portfolio_state",
        sa.Column("trade_id", sa.UUID(), nullable=False),
        sa.Column("signal_id", sa.Text(), nullable=False),
        sa.Column("sleeve_id", sa.Text(), nullable=False),
        sa.Column("underlying", sa.Text(), nullable=False),
        sa.Column("contracts", sa.Integer(), nullable=False),
        sa.Column("cost_basis", sa.Numeric(18, 4), nullable=False),
        sa.Column("delta", sa.Numeric(18, 6), server_default=sa.text("0"), nullable=False),
        sa.Column("vega", sa.Numeric(18, 6), server_default=sa.text("0"), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column(
            "opened_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.text("NOW()"),
            nullable=False,
        ),
        sa.Column(
            "last_event_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.text("NOW()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('approved','submitted','filled','partial_fill',"
            "'cancelled','rejected','expired','closed_manually')",
            name="ck_rps_status",
        ),
        sa.PrimaryKeyConstraint("trade_id"),
    )
    op.create_index(
        "idx_rps_underlying",
        "risk_portfolio_state",
        ["underlying"],
    )
    op.create_index(
        "idx_rps_sleeve",
        "risk_portfolio_state",
        ["sleeve_id"],
    )
    op.create_index(
        "idx_rps_status",
        "risk_portfolio_state",
        ["status", sa.text("last_event_at DESC")],
    )

    # ------------------------------------------------------------------ #
    #  risk_no_trade_ledger — every Risk rejection                        #
    # ------------------------------------------------------------------ #
    op.create_table(
        "risk_no_trade_ledger",
        sa.Column("no_trade_id", sa.UUID(), nullable=False),
        sa.Column("trace_id", sa.UUID(), nullable=False),
        sa.Column("signal_id", sa.Text(), nullable=False),
        sa.Column("sleeve_id", sa.Text(), nullable=False),
        sa.Column("underlying", sa.Text(), nullable=False),
        sa.Column("strategy_type", sa.Text(), nullable=True),
        # gate_failed = the schema-compatible enum string written on the wire
        sa.Column("gate_failed", sa.Text(), nullable=False),
        # internal_reason = the finer-grained Risk Agent enum value
        sa.Column("internal_reason", sa.Text(), nullable=False),
        sa.Column("rejection_reason", sa.Text(), nullable=False),
        sa.Column("gate_value", sa.Text(), nullable=True),
        sa.Column("gate_threshold", sa.Text(), nullable=True),
        sa.Column("candidate_data", sa.JSON(), nullable=False),
        sa.Column("regime_snapshot", sa.JSON(), nullable=True),
        sa.Column("rejected_at", sa.TIMESTAMP(timezone=True), nullable=False),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.text("NOW()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "gate_failed IN ("
            "'gate_1_ema_stack','gate_2_ensemble_score','gate_3_tenor',"
            "'gate_4_ev','gate_5_p_win_haircut','gate_6_spread',"
            "'book_per_name_cap','book_per_sleeve_cap','book_per_day_risk_cap',"
            "'book_vega_cap','circuit_breaker','context_stale',"
            "'context_stressed','regime_mismatch')",
            name="ck_rntl_gate_failed",
        ),
        sa.PrimaryKeyConstraint("no_trade_id"),
        # Idempotent replay: a (trace_id, signal_id) pair is rejected at most
        # once. The :mod:`risk.no_trade_ledger.persist` SQL relies on this.
        sa.UniqueConstraint("trace_id", "signal_id", name="uq_rntl_trace_signal"),
    )
    op.create_index(
        "idx_rntl_signal",
        "risk_no_trade_ledger",
        ["signal_id", sa.text("rejected_at DESC")],
    )
    op.create_index(
        "idx_rntl_sleeve",
        "risk_no_trade_ledger",
        ["sleeve_id", sa.text("rejected_at DESC")],
    )
    op.create_index(
        "idx_rntl_gate_failed",
        "risk_no_trade_ledger",
        ["gate_failed", sa.text("rejected_at DESC")],
    )
    op.create_index(
        "idx_rntl_trace",
        "risk_no_trade_ledger",
        ["trace_id"],
    )

    # ------------------------------------------------------------------ #
    #  risk_decisions — audit trail of every approve/reject decision      #
    # ------------------------------------------------------------------ #
    op.create_table(
        "risk_decisions",
        sa.Column("decision_id", sa.UUID(), nullable=False),
        sa.Column("trace_id", sa.UUID(), nullable=False),
        sa.Column("signal_id", sa.Text(), nullable=False),
        sa.Column("sleeve_id", sa.Text(), nullable=False),
        sa.Column("underlying", sa.Text(), nullable=False),
        sa.Column("decision", sa.Text(), nullable=False),
        sa.Column("internal_reason", sa.Text(), nullable=True),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("decided_at", sa.TIMESTAMP(timezone=True), nullable=False),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.text("NOW()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "decision IN ('approved','rejected')",
            name="ck_rd_decision",
        ),
        sa.PrimaryKeyConstraint("decision_id"),
        sa.UniqueConstraint("trace_id", "decision_id", name="uq_rd_trace_decision"),
    )
    op.create_index(
        "idx_rd_signal",
        "risk_decisions",
        ["signal_id", sa.text("decided_at DESC")],
    )
    op.create_index(
        "idx_rd_decision",
        "risk_decisions",
        ["decision", sa.text("decided_at DESC")],
    )
    op.create_index(
        "idx_rd_trace",
        "risk_decisions",
        ["trace_id"],
    )

    # ------------------------------------------------------------------ #
    #  JSONB upgrade (Postgres only)                                      #
    # ------------------------------------------------------------------ #
    if _is_postgres():
        for table, col in [
            ("risk_no_trade_ledger", "candidate_data"),
            ("risk_no_trade_ledger", "regime_snapshot"),
            ("risk_decisions", "payload"),
        ]:
            op.execute(
                f"ALTER TABLE {table} ALTER COLUMN {col} SET DATA TYPE JSONB USING {col}::jsonb"
            )


def downgrade() -> None:
    """Drop all Risk Agent state tables (reverse of upgrade)."""
    op.drop_table("risk_decisions")
    op.drop_table("risk_no_trade_ledger")
    op.drop_table("risk_portfolio_state")
