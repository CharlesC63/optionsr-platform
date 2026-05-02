"""Signal Research Agent state tables.

Revision ID: 0007
Revises: 0006
Create Date: 2026-05-01

Quant-H deliverable: persistent state for the Signal Research Agent
(Master Plan v2 §2.4).

Tables created:
  - signal_research_findings   (one row per emitted ``signal_research_finding``,
                                 idempotent on UNIQUE
                                 (sleeve_id, strategy_id, lookback_days,
                                  regime_filter, emitted_at) — replay-safe via
                                 ON CONFLICT DO NOTHING)

Design notes:
  - down_revision is '0006' (Quant-G Execution migration owns 0006).
  - All timestamp columns are TIMESTAMPTZ (timezone-aware).
  - JSONB used on Postgres (auto-upgrade); sa.Text on SQLite for dry-run
    parity with sibling migrations (0005, 0006).
  - UNIQUE on (sleeve_id, strategy_id, lookback_days, regime_filter,
    emitted_at) — collapses replay duplicates onto a single row, matching
    the outbox dedup_key. The agent's findings_persistence module renders
    a dedup key with the same field tuple.
  - Reversible: downgrade() drops the table.

Authority: Quant-H (Signal Research Agent deliverable)
Lock: 16 (Postgres-in-Docker), 17 (review board), 18 (quant swarm)
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic
revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _is_postgres() -> bool:
    """Return True when running against a Postgres backend."""
    bind = op.get_bind()
    return bind.dialect.name == "postgresql"


def upgrade() -> None:
    """Create the signal_research_findings table."""
    op.create_table(
        "signal_research_findings",
        # Identity ------------------------------------------------------
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("finding_id", sa.Text(), nullable=False),
        sa.Column("trace_id", sa.Text(), nullable=False),
        sa.Column(
            "schema_version",
            sa.Integer(),
            server_default=sa.text("1"),
            nullable=False,
        ),
        sa.Column("emitted_at", sa.TIMESTAMP(timezone=True), nullable=False),
        # Strategy / sleeve / regime axes ------------------------------
        sa.Column("sleeve_id", sa.Text(), nullable=False),
        sa.Column("strategy_id", sa.Text(), nullable=False),
        sa.Column("regime_filter", sa.Text(), nullable=False),
        sa.Column("lookback_days", sa.Integer(), nullable=False),
        # Harness output (decimal-as-text for portable dry-run on SQLite;
        # Postgres consumers cast back to NUMERIC at query time) -------
        sa.Column("n_trades", sa.Integer(), nullable=False),
        sa.Column("win_rate", sa.Text(), nullable=False),
        sa.Column("avg_r", sa.Text(), nullable=False),
        sa.Column("sharpe", sa.Text(), nullable=False),
        sa.Column("max_dd", sa.Text(), nullable=False),
        sa.Column("kelly_fraction", sa.Text(), nullable=False),
        # Lock-12 classification ---------------------------------------
        sa.Column("kelly_tier", sa.Text(), nullable=False),
        sa.Column("confidence_tier", sa.Text(), nullable=False),
        sa.Column("recommended_status", sa.Text(), nullable=False),
        # Provenance ---------------------------------------------------
        sa.Column("harness_id", sa.Text(), nullable=True),
        sa.Column("request_id", sa.Text(), nullable=True),
        sa.Column("hypothesis_id", sa.Text(), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        # Optional metrics --------------------------------------------
        sa.Column("deflated_sharpe", sa.Text(), nullable=True),
        sa.Column("pbo", sa.Text(), nullable=True),
        # Wire payload archive (JSONB on Postgres) --------------------
        sa.Column("payload_json", sa.Text(), nullable=False),
        # Bookkeeping --------------------------------------------------
        sa.Column(
            "created_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.text("NOW()"),
            nullable=False,
        ),
        # Lock-12 enum check -------------------------------------------
        sa.CheckConstraint(
            "confidence_tier IN ('TIER_1','TIER_2','TIER_3','TIER_4')",
            name="ck_signal_research_findings_confidence_tier",
        ),
        sa.CheckConstraint(
            "recommended_status IN ('research','paper_live','live','retire')",
            name="ck_signal_research_findings_recommended_status",
        ),
        sa.CheckConstraint(
            "kelly_tier IN ('research','validated','proven','high_conviction')",
            name="ck_signal_research_findings_kelly_tier",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "sleeve_id",
            "strategy_id",
            "lookback_days",
            "regime_filter",
            "emitted_at",
            name="uq_signal_research_findings_replay",
        ),
    )

    # Indexes -----------------------------------------------------------
    op.create_index(
        "idx_signal_research_findings_sleeve",
        "signal_research_findings",
        ["sleeve_id", sa.text("emitted_at DESC")],
    )
    op.create_index(
        "idx_signal_research_findings_strategy",
        "signal_research_findings",
        ["strategy_id", sa.text("emitted_at DESC")],
    )
    op.create_index(
        "idx_signal_research_findings_trace",
        "signal_research_findings",
        ["trace_id"],
    )
    op.create_index(
        "idx_signal_research_findings_request",
        "signal_research_findings",
        ["request_id"],
    )
    op.create_index(
        "idx_signal_research_findings_recommended",
        "signal_research_findings",
        ["recommended_status", sa.text("emitted_at DESC")],
    )

    # JSONB upgrade (Postgres only) ------------------------------------
    if _is_postgres():
        op.execute(
            "ALTER TABLE signal_research_findings "
            "ALTER COLUMN payload_json SET DATA TYPE JSONB "
            "USING payload_json::jsonb"
        )


def downgrade() -> None:
    """Drop the signal_research_findings table (reverse of upgrade)."""
    op.drop_index(
        "idx_signal_research_findings_recommended",
        table_name="signal_research_findings",
    )
    op.drop_index(
        "idx_signal_research_findings_request",
        table_name="signal_research_findings",
    )
    op.drop_index(
        "idx_signal_research_findings_trace",
        table_name="signal_research_findings",
    )
    op.drop_index(
        "idx_signal_research_findings_strategy",
        table_name="signal_research_findings",
    )
    op.drop_index(
        "idx_signal_research_findings_sleeve",
        table_name="signal_research_findings",
    )
    op.drop_table("signal_research_findings")
