"""Monitor Agent state tables.

Revision ID: 0004
Revises: 0003
Create Date: 2026-05-01

Tables created:
  - monitor_agent_health        (rolling 24h health report archive)
  - monitor_reconciliation_reports (reconciliation run history)
  - monitor_decay_history       (per-signal decay event log)
  - signal_cemetery             (retired signals with moratorium tracking)

Design notes:
  - down_revision is '0003' (Quant-D Orchestrator migration owns 0003).
  - All timestamp columns are TIMESTAMPTZ (timezone-aware).
  - JSONB used for structured sub-fields; sa.JSON() maps to TEXT on SQLite
    (alembic dry-run passes on both dialects).
  - Reversible: downgrade() drops all four tables in reverse dependency order.

Authority: Quant-E (Monitor Agent deliverable)
Lock: 16 (Postgres-in-Docker), 17 (review board)
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic
revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _is_postgres() -> bool:
    """Return True when running against a Postgres backend."""
    bind = op.get_bind()
    return bind.dialect.name == "postgresql"


def upgrade() -> None:
    """Create all Monitor Agent state tables and indexes."""

    # ------------------------------------------------------------------ #
    #  monitor_agent_health — rolling 24h health report archive           #
    # ------------------------------------------------------------------ #
    op.create_table(
        "monitor_agent_health",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("report_date", sa.Date(), nullable=False),
        sa.Column("report_hour_utc", sa.Integer(), nullable=False),
        sa.Column("observed_agent_id", sa.Text(), nullable=False),
        sa.Column("overall_status", sa.Text(), nullable=False),
        sa.Column("heartbeat_status", sa.Text(), nullable=True),
        sa.Column("last_seen_at", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("consecutive_misses", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("subsystems_snapshot", sa.JSON(), nullable=True),
        sa.Column("degraded_reasons", sa.JSON(), nullable=True),
        sa.Column("build_version", sa.Text(), nullable=True),
        sa.Column("trace_id", sa.UUID(), nullable=False),
        sa.Column("schema_version", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.text("NOW()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "overall_status IN ('ok','degraded','critical','starting','stopping')",
            name="ck_monitor_agent_health_overall_status",
        ),
        sa.CheckConstraint(
            "report_hour_utc >= 0 AND report_hour_utc <= 23",
            name="ck_monitor_agent_health_hour",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "idx_mah_agent_date",
        "monitor_agent_health",
        ["observed_agent_id", sa.text("report_date DESC"), "report_hour_utc"],
    )
    op.create_index(
        "idx_mah_created_at",
        "monitor_agent_health",
        [sa.text("created_at DESC")],
    )
    op.create_index(
        "idx_mah_trace",
        "monitor_agent_health",
        ["trace_id"],
    )
    # Partial index for degraded/critical rows (alerting query)
    op.create_index(
        "idx_mah_non_ok",
        "monitor_agent_health",
        ["observed_agent_id", sa.text("created_at DESC")],
        postgresql_where=sa.text("overall_status IN ('degraded','critical')"),
    )

    # ------------------------------------------------------------------ #
    #  monitor_reconciliation_reports — reconciliation run history        #
    # ------------------------------------------------------------------ #
    op.create_table(
        "monitor_reconciliation_reports",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("report_date", sa.Date(), nullable=False),
        sa.Column("report_ts", sa.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("reconciliation_status", sa.Text(), nullable=False),
        sa.Column("positions_matched", sa.Integer(), nullable=False),
        sa.Column("positions_divergent", sa.Integer(), nullable=False),
        sa.Column("total_positions", sa.Integer(), nullable=False),
        sa.Column("total_pnl_internal", sa.Text(), nullable=False),
        sa.Column("total_pnl_broker", sa.Text(), nullable=False),
        sa.Column("pnl_divergence", sa.Text(), nullable=True),
        sa.Column("divergent_positions", sa.JSON(), nullable=True),
        sa.Column("per_sleeve_summary", sa.JSON(), nullable=True),
        sa.Column("circuit_breakers_active", sa.JSON(), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("trace_id", sa.UUID(), nullable=False),
        sa.Column("schema_version", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.text("NOW()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "reconciliation_status IN ('clean','divergent','error')",
            name="ck_mrr_status",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "idx_mrr_report_date",
        "monitor_reconciliation_reports",
        [sa.text("report_date DESC"), "reconciliation_status"],
    )
    op.create_index(
        "idx_mrr_trace",
        "monitor_reconciliation_reports",
        ["trace_id"],
    )
    # Partial index to quickly find divergent reports
    op.create_index(
        "idx_mrr_divergent",
        "monitor_reconciliation_reports",
        [sa.text("report_date DESC")],
        postgresql_where=sa.text("reconciliation_status = 'divergent'"),
    )

    # ------------------------------------------------------------------ #
    #  monitor_decay_history — per-signal decay event log                 #
    # ------------------------------------------------------------------ #
    op.create_table(
        "monitor_decay_history",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("signal_id", sa.Text(), nullable=False),
        sa.Column("sleeve_id", sa.Text(), nullable=False),
        sa.Column("alert_date", sa.Date(), nullable=False),
        sa.Column("detector", sa.Text(), nullable=False),
        sa.Column("severity", sa.Text(), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("detector_value", sa.Text(), nullable=True),
        sa.Column("detector_threshold", sa.Text(), nullable=True),
        sa.Column("sharpe_rolling_63d", sa.Text(), nullable=True),
        sa.Column("sharpe_rolling_21d", sa.Text(), nullable=True),
        sa.Column("recommended_action", sa.Text(), nullable=True),
        sa.Column("n_live_trades_to_date", sa.Integer(), nullable=True),
        sa.Column("trace_id", sa.UUID(), nullable=False),
        sa.Column("schema_version", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.text("NOW()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "detector IN ("
            "'cusum','page_hinkley','sprt','rolling_sharpe_63d',"
            "'rolling_sharpe_21d','t_test_40trade',"
            "'velocity_kill','concentration_kill','capacity_kill')",
            name="ck_mdh_detector",
        ),
        sa.CheckConstraint(
            "severity IN ('warning','critical','terminal')",
            name="ck_mdh_severity",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "idx_mdh_signal_date",
        "monitor_decay_history",
        ["signal_id", sa.text("alert_date DESC")],
    )
    op.create_index(
        "idx_mdh_sleeve_date",
        "monitor_decay_history",
        ["sleeve_id", sa.text("alert_date DESC")],
    )
    op.create_index(
        "idx_mdh_severity",
        "monitor_decay_history",
        ["severity", sa.text("created_at DESC")],
    )
    op.create_index(
        "idx_mdh_trace",
        "monitor_decay_history",
        ["trace_id"],
    )

    # ------------------------------------------------------------------ #
    #  signal_cemetery — retired signals with moratorium tracking         #
    # ------------------------------------------------------------------ #
    op.create_table(
        "signal_cemetery",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("signal_id", sa.Text(), nullable=False),
        sa.Column("sleeve_id", sa.Text(), nullable=False),
        sa.Column("retirement_date", sa.Date(), nullable=False),
        sa.Column("moratorium_until_date", sa.Date(), nullable=False),
        sa.Column("retirement_reason", sa.Text(), nullable=False),
        sa.Column("triggering_detector", sa.Text(), nullable=False),
        sa.Column("s3_certificate_path", sa.Text(), nullable=False),
        sa.Column("final_sharpe_252d", sa.Text(), nullable=True),
        sa.Column("total_live_trades", sa.Integer(), nullable=True),
        sa.Column("total_pnl", sa.Text(), nullable=True),
        sa.Column("final_kelly_tier", sa.Text(), nullable=True),
        sa.Column("trace_id", sa.UUID(), nullable=False),
        sa.Column("schema_version", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.text("NOW()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "triggering_detector IN ("
            "'cusum','page_hinkley','sprt','rolling_sharpe_63d',"
            "'rolling_sharpe_21d','manual','hypothesis_retracted',"
            "'velocity_kill','concentration_kill','capacity_kill')",
            name="ck_sc_triggering_detector",
        ),
        sa.CheckConstraint(
            "final_kelly_tier IS NULL OR final_kelly_tier IN "
            "('research','validated','proven','high_conviction')",
            name="ck_sc_kelly_tier",
        ),
        sa.PrimaryKeyConstraint("id"),
        # Each signal can only be retired once (the moratorium tracks re-entry)
        sa.UniqueConstraint("signal_id", "retirement_date", name="uq_sc_signal_retirement"),
    )
    op.create_index(
        "idx_sc_signal_id",
        "signal_cemetery",
        ["signal_id"],
        unique=False,
    )
    op.create_index(
        "idx_sc_moratorium",
        "signal_cemetery",
        ["moratorium_until_date"],
    )
    op.create_index(
        "idx_sc_sleeve",
        "signal_cemetery",
        ["sleeve_id", sa.text("retirement_date DESC")],
    )
    op.create_index(
        "idx_sc_trace",
        "signal_cemetery",
        ["trace_id"],
    )

    # ------------------------------------------------------------------ #
    #  JSONB upgrade (Postgres only)                                      #
    # ------------------------------------------------------------------ #
    if _is_postgres():
        for table, col in [
            ("monitor_agent_health", "subsystems_snapshot"),
            ("monitor_agent_health", "degraded_reasons"),
            ("monitor_reconciliation_reports", "divergent_positions"),
            ("monitor_reconciliation_reports", "per_sleeve_summary"),
            ("monitor_reconciliation_reports", "circuit_breakers_active"),
        ]:
            op.execute(
                f"ALTER TABLE {table} ALTER COLUMN {col} " f"SET DATA TYPE JSONB USING {col}::jsonb"
            )


def downgrade() -> None:
    """Drop all Monitor Agent state tables (reverse of upgrade)."""
    op.drop_table("signal_cemetery")
    op.drop_table("monitor_decay_history")
    op.drop_table("monitor_reconciliation_reports")
    op.drop_table("monitor_agent_health")
