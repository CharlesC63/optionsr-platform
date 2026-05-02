"""Orchestrator state tables — allocation history + circuit breaker history.

Revision ID: 0003
Revises: 0002
Create Date: 2026-05-01

Quant-D deliverable: adds persistent state tables for the Orchestrator Agent.

Tables created:
  - orchestrator_allocation_history
      Stores every allocation_update emitted by the Orchestrator.
      Used for the quarterly review read-back and audit trail.

  - orchestrator_circuit_breaker_history
      Append-only log of every circuit breaker state transition.
      Used by Monitor Agent for reconciliation and PagerDuty escalation.

Design notes:
- Both tables are append-only (no UPDATE paths); the Orchestrator inserts a
  new row on every state transition rather than updating existing rows.
- ``trace_id`` is included on both tables and has a UNIQUE constraint on
  BOTH tables to enable dedup-safe at-least-once re-publishes (F-D-04).
  ``orchestrator_circuit_breaker_history`` uses a composite UNIQUE on
  (trace_id, breaker_name) to allow one row per breaker per trace.
- All money amounts stored as NUMERIC(18,6) for precision; AUM as NUMERIC(18,2).
- Postgres-specific: payload_json stored as JSONB for query performance.
  SQLite (test only) stores it as TEXT — the ``_is_postgres()`` guard handles this.
- Both upgrade() and downgrade() are fully reversible.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic
revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _is_postgres() -> bool:
    """Return True when running against a PostgreSQL backend."""
    bind = op.get_bind()
    return bind.dialect.name == "postgresql"


def upgrade() -> None:
    """Create orchestrator state tables."""

    # ------------------------------------------------------------------ #
    #  orchestrator_allocation_history                                     #
    # ------------------------------------------------------------------ #
    op.create_table(
        "orchestrator_allocation_history",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("trace_id", sa.Text(), nullable=False),
        sa.Column("review_quarter", sa.Text(), nullable=False),
        sa.Column("effective_date", sa.Date(), nullable=False),
        sa.Column("total_capital", sa.Numeric(precision=18, scale=2), nullable=False),
        sa.Column("n_sleeves", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column(
            "ratchet_triggered",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("FALSE"),
        ),
        # JSONB on Postgres, TEXT on SQLite (see post-create ALTER below)
        sa.Column("payload_json", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.text("NOW()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("trace_id", name="uq_orch_alloc_trace_id"),
        # NOTE: regex check (review_quarter ~ '^[0-9]{4}Q[1-4]$') is Postgres-only;
        # omitted here for SQLite compatibility in test dry-runs.
    )
    op.create_index(
        "idx_orch_alloc_quarter",
        "orchestrator_allocation_history",
        ["review_quarter", sa.text("created_at DESC")],
    )
    op.create_index(
        "idx_orch_alloc_effective_date",
        "orchestrator_allocation_history",
        [sa.text("effective_date DESC")],
    )

    # Upgrade payload_json to JSONB on Postgres
    if _is_postgres():
        op.execute(
            "ALTER TABLE orchestrator_allocation_history "
            "ALTER COLUMN payload_json SET DATA TYPE JSONB "
            "USING payload_json::jsonb"
        )
        op.execute(
            "CREATE INDEX IF NOT EXISTS idx_orch_alloc_payload_gin "
            "ON orchestrator_allocation_history USING GIN (payload_json)"
        )

    # ------------------------------------------------------------------ #
    #  orchestrator_circuit_breaker_history                                #
    # ------------------------------------------------------------------ #
    op.create_table(
        "orchestrator_circuit_breaker_history",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("trace_id", sa.Text(), nullable=False),
        sa.Column("breaker_name", sa.Text(), nullable=False),
        sa.Column("scope", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("action", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("triggered_at", sa.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("auto_reset_at", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.text("NOW()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
        # F-D-04: UNIQUE on (trace_id, breaker_name) prevents duplicate rows on replay
        sa.UniqueConstraint("trace_id", "breaker_name", name="uq_orch_cb_trace_breaker"),
        sa.CheckConstraint(
            "status IN ('open','closed','half_open')",
            name="ck_orch_cb_status",
        ),
        sa.CheckConstraint(
            "action IN ('halt','pause','resume','none')",
            name="ck_orch_cb_action",
        ),
        sa.CheckConstraint(
            "scope IN ('global','orchestrator','regime','hypothesis','signal_research','risk','execution','monitor')",
            name="ck_orch_cb_scope",
        ),
    )
    op.create_index(
        "idx_orch_cb_breaker_name",
        "orchestrator_circuit_breaker_history",
        ["breaker_name", sa.text("created_at DESC")],
    )
    op.create_index(
        "idx_orch_cb_status",
        "orchestrator_circuit_breaker_history",
        ["status", sa.text("created_at DESC")],
    )
    op.create_index(
        "idx_orch_cb_trace",
        "orchestrator_circuit_breaker_history",
        ["trace_id"],
    )
    op.create_index(
        "idx_orch_cb_scope_status",
        "orchestrator_circuit_breaker_history",
        ["scope", "status"],
    )


def downgrade() -> None:
    """Drop orchestrator state tables (reverses upgrade)."""
    # Drop GIN index on Postgres first
    if _is_postgres():
        op.execute("DROP INDEX IF EXISTS idx_orch_alloc_payload_gin")

    # circuit_breaker_history
    op.drop_index("idx_orch_cb_scope_status", "orchestrator_circuit_breaker_history")
    op.drop_index("idx_orch_cb_trace", "orchestrator_circuit_breaker_history")
    op.drop_index("idx_orch_cb_status", "orchestrator_circuit_breaker_history")
    op.drop_index("idx_orch_cb_breaker_name", "orchestrator_circuit_breaker_history")
    op.drop_table("orchestrator_circuit_breaker_history")

    # allocation_history
    op.drop_index("idx_orch_alloc_effective_date", "orchestrator_allocation_history")
    op.drop_index("idx_orch_alloc_quarter", "orchestrator_allocation_history")
    op.drop_table("orchestrator_allocation_history")
