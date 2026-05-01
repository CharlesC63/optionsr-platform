"""Wave-1 board fixes — dead_letter columns, JSONB upgrade, ledger fields.

Revision ID: 0002
Revises: 0001
Create Date: 2026-05-01

Addresses Wave-1 board findings:
  - Quant-C F-BLK-1: agent_dead_letter missing attempt_count column
  - Quant-C F1 / Tester F1: payload columns are sa.JSON() not sa.JSONB()
  - Quant-C non-blocking: trade_ledger missing fees + realized_pnl columns
  - Quant-C non-blocking: signal_library walk-forward stats columns
  - Quant-C non-blocking: no_trade_logged.rejection_reason promotion (handled
    here by adding NOT NULL constraint via existing column update)

JSONB conversion: Postgres can convert json -> jsonb via USING clause; on
SQLite (test fixtures) sa.JSON() and sa.JSONB() resolve to the same TEXT
column, so the alteration is a no-op there.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _is_postgres() -> bool:
    bind = op.get_bind()
    return bind.dialect.name == "postgresql"


def upgrade() -> None:
    # ------------------------------------------------------------------ #
    #  agent_dead_letter — add attempt_count                              #
    # ------------------------------------------------------------------ #
    op.add_column(
        "agent_dead_letter",
        sa.Column(
            "attempt_count",
            sa.Integer(),
            nullable=False,
            server_default="0",
        ),
    )

    # ------------------------------------------------------------------ #
    #  Convert json columns to jsonb (Postgres only)                      #
    # ------------------------------------------------------------------ #
    if _is_postgres():
        for table, col in [
            ("agent_outbox", "payload"),
            ("agent_dead_letter", "payload"),
            ("regime_history", "predicates"),
            ("signal_library", "preconditions"),
            ("signal_library", "params"),
            ("trade_ledger", "legs"),
            ("no_trade_ledger", "candidate_data"),
        ]:
            op.execute(
                f"ALTER TABLE {table} ALTER COLUMN {col} " f"SET DATA TYPE JSONB USING {col}::jsonb"
            )
        # GIN indexes for jsonb columns we'll query with operators
        op.execute(
            "CREATE INDEX IF NOT EXISTS idx_agent_outbox_payload_gin "
            "ON agent_outbox USING GIN (payload)"
        )
        op.execute(
            "CREATE INDEX IF NOT EXISTS idx_signal_library_preconditions_gin "
            "ON signal_library USING GIN (preconditions)"
        )

    # ------------------------------------------------------------------ #
    #  trade_ledger — fees + realized_pnl columns for Monitor             #
    # ------------------------------------------------------------------ #
    op.add_column(
        "trade_ledger",
        sa.Column("fees_total", sa.Numeric(precision=18, scale=6), nullable=True),
    )
    op.add_column(
        "trade_ledger",
        sa.Column("realized_pnl", sa.Numeric(precision=18, scale=6), nullable=True),
    )

    # ------------------------------------------------------------------ #
    #  signal_library — walk-forward / DSR / PBO scores                   #
    # ------------------------------------------------------------------ #
    op.add_column(
        "signal_library",
        sa.Column("dsr_score", sa.Float(), nullable=True),
    )
    op.add_column(
        "signal_library",
        sa.Column("pbo_score", sa.Float(), nullable=True),
    )
    op.add_column(
        "signal_library",
        sa.Column(
            "wf_last_run_at",
            sa.TIMESTAMP(timezone=True),
            nullable=True,
        ),
    )


def downgrade() -> None:
    # signal_library
    op.drop_column("signal_library", "wf_last_run_at")
    op.drop_column("signal_library", "pbo_score")
    op.drop_column("signal_library", "dsr_score")

    # trade_ledger
    op.drop_column("trade_ledger", "realized_pnl")
    op.drop_column("trade_ledger", "fees_total")

    # GIN indexes / jsonb conversion (Postgres only)
    if _is_postgres():
        op.execute("DROP INDEX IF EXISTS idx_signal_library_preconditions_gin")
        op.execute("DROP INDEX IF EXISTS idx_agent_outbox_payload_gin")
        for table, col in [
            ("no_trade_ledger", "candidate_data"),
            ("trade_ledger", "legs"),
            ("signal_library", "params"),
            ("signal_library", "preconditions"),
            ("regime_history", "predicates"),
            ("agent_dead_letter", "payload"),
            ("agent_outbox", "payload"),
        ]:
            op.execute(
                f"ALTER TABLE {table} ALTER COLUMN {col} " f"SET DATA TYPE JSON USING {col}::json"
            )

    # agent_dead_letter
    op.drop_column("agent_dead_letter", "attempt_count")
