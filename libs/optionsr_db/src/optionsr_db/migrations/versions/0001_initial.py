"""Initial schema — MVP tables for OptionsR agent communication layer.

Revision ID: 0001
Revises: (none — initial migration)
Create Date: 2026-05-01

Schema authority: Quant-C (agent_message_contracts.md §2)
Lock: 15 (agent communication), 16 (Postgres-in-Docker)

Tables created (MVP — needed before Wave 2 deploy):
  - agent_outbox          (transactional outbox for all inter-agent messages)
  - agent_dead_letter     (failed/invalid messages + PagerDuty trigger)
  - regime_history        (daily + intraday regime classifications, append-only)
  - signal_library        (versioned signal definitions and validation state)
  - trade_ledger          (every trade attempt with full lifecycle)
  - no_trade_ledger       (every Risk Agent rejection)
  - circuit_breaker_state (master kill-switch state per scope)

Future tables (migration 0002+):
  - hypothesis_registry
  - experiment_ledger
  - trade_journal

IMPORTANT: The agent_outbox DDL here MUST stay in sync with
libs/optionsr_agent/src/optionsr_agent/outbox.py CREATE_TABLES_SQL.
Quant-A's OutboxClient is the consumer; Quant-C owns the schema.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic
revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create all MVP tables and indexes."""

    # ------------------------------------------------------------------ #
    #  agent_outbox — transactional outbox for all inter-agent messages   #
    # ------------------------------------------------------------------ #
    op.create_table(
        "agent_outbox",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("agent_from", sa.Text(), nullable=False),
        sa.Column("agent_to", sa.Text(), nullable=False),
        sa.Column("message_type", sa.Text(), nullable=False),
        sa.Column("schema_version", sa.Integer(), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("trace_id", sa.UUID(), nullable=False),
        sa.Column("dedup_key", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.text("NOW()"),
            nullable=False,
        ),
        sa.Column("processed_at", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("failed_at", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("failure_reason", sa.Text(), nullable=True),
        sa.Column("retry_count", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    # Idempotency index: same dedup_key is a no-op
    op.create_index(
        "idx_agent_outbox_dedup",
        "agent_outbox",
        ["dedup_key"],
        unique=True,
        postgresql_where=sa.text("dedup_key IS NOT NULL"),
    )
    # Primary drain index: each agent's pending queue in time order
    op.create_index(
        "idx_agent_outbox_to_pending",
        "agent_outbox",
        ["agent_to", "created_at"],
        postgresql_where=sa.text("processed_at IS NULL AND failed_at IS NULL"),
    )
    # OTEL trace correlation
    op.create_index("idx_agent_outbox_trace", "agent_outbox", ["trace_id"])
    # Backpressure check: count unread messages per upstream agent
    op.create_index(
        "idx_agent_outbox_from_pending",
        "agent_outbox",
        ["agent_from", "agent_to"],
        postgresql_where=sa.text("processed_at IS NULL AND failed_at IS NULL"),
    )

    # ------------------------------------------------------------------ #
    #  agent_dead_letter — failed/invalid messages                        #
    # ------------------------------------------------------------------ #
    op.create_table(
        "agent_dead_letter",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("original_outbox_id", sa.BigInteger(), nullable=False),
        sa.Column("agent_from", sa.Text(), nullable=False),
        sa.Column("agent_to", sa.Text(), nullable=False),
        sa.Column("message_type", sa.Text(), nullable=False),
        sa.Column("schema_version", sa.Integer(), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("trace_id", sa.UUID(), nullable=False),
        sa.Column("dedup_key", sa.Text(), nullable=True),
        sa.Column("failure_reason", sa.Text(), nullable=False),
        sa.Column(
            "moved_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.text("NOW()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("idx_dead_letter_trace", "agent_dead_letter", ["trace_id"])
    op.create_index(
        "idx_dead_letter_moved_at",
        "agent_dead_letter",
        [sa.text("moved_at DESC")],
    )
    op.create_index(
        "idx_dead_letter_message_type",
        "agent_dead_letter",
        ["message_type", sa.text("moved_at DESC")],
    )

    # ------------------------------------------------------------------ #
    #  regime_history — daily + intraday regime classifications           #
    # ------------------------------------------------------------------ #
    op.create_table(
        "regime_history",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("as_of_date", sa.Date(), nullable=False),
        sa.Column("as_of_ts", sa.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("classification_type", sa.Text(), nullable=False),
        sa.Column("state_hmm", sa.Integer(), nullable=False),
        sa.Column("state_posterior", sa.JSON(), nullable=False),
        sa.Column("confidence", sa.Numeric(5, 4), nullable=False),
        sa.Column("state_znth", sa.Integer(), nullable=True),
        sa.Column("state_semantic", sa.Text(), nullable=True),
        sa.Column("vol_level", sa.Text(), nullable=False),
        sa.Column("term_structure", sa.Text(), nullable=False),
        sa.Column("trajectory", sa.Text(), nullable=False),
        sa.Column("trend", sa.Text(), nullable=False),
        sa.Column(
            "transitioned",
            sa.Boolean(),
            server_default=sa.text("FALSE"),
            nullable=False,
        ),
        sa.Column("baseline_regime", sa.Text(), nullable=True),
        sa.Column(
            "death_cross",
            sa.Boolean(),
            server_default=sa.text("FALSE"),
            nullable=False,
        ),
        sa.Column(
            "vix_elevated",
            sa.Boolean(),
            server_default=sa.text("FALSE"),
            nullable=False,
        ),
        sa.Column(
            "is_stressed_intraday",
            sa.Boolean(),
            server_default=sa.text("FALSE"),
            nullable=False,
        ),
        sa.Column("sizing_scalar", sa.Numeric(4, 3), nullable=True),
        sa.Column("trace_id", sa.UUID(), nullable=False),
        sa.Column("schema_version", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.text("NOW()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "classification_type IN ('daily','intraday')",
            name="ck_regime_history_classification_type",
        ),
        sa.CheckConstraint(
            "vol_level IN ('low','normal','elevated','extreme')",
            name="ck_regime_history_vol_level",
        ),
        sa.CheckConstraint(
            "term_structure IN ('contango','flat','backwardation')",
            name="ck_regime_history_term_structure",
        ),
        sa.CheckConstraint(
            "trajectory IN ('improving','stable','deteriorating')",
            name="ck_regime_history_trajectory",
        ),
        sa.CheckConstraint(
            "trend IN ('bull','neutral','bear')",
            name="ck_regime_history_trend",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "idx_regime_history_ts_type",
        "regime_history",
        ["as_of_ts", "classification_type"],
        unique=True,
    )
    op.create_index(
        "idx_regime_history_date",
        "regime_history",
        [sa.text("as_of_date DESC")],
    )

    # ------------------------------------------------------------------ #
    #  signal_library — versioned signal definitions                      #
    # ------------------------------------------------------------------ #
    op.create_table(
        "signal_library",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("signal_id", sa.Text(), nullable=False),
        sa.Column("version", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column("sleeve_id", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("signal_family", sa.Text(), nullable=False),
        sa.Column("lookback_set", sa.JSON(), nullable=False),
        sa.Column("ensemble_method", sa.Text(), nullable=False),
        sa.Column("entry_conditions", sa.JSON(), nullable=False),
        sa.Column("exit_conditions", sa.JSON(), nullable=False),
        sa.Column("regime_preconditions", sa.JSON(), nullable=True),
        sa.Column("hypothesis_id", sa.Text(), nullable=True),
        sa.Column("gates_passed", sa.JSON(), nullable=True),
        sa.Column(
            "is_backtest_ok",
            sa.Boolean(),
            server_default=sa.text("FALSE"),
            nullable=False,
        ),
        sa.Column("n_live_trades", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("sharpe_rolling_63d", sa.Numeric(6, 4), nullable=True),
        sa.Column("sharpe_rolling_252d", sa.Numeric(6, 4), nullable=True),
        sa.Column("kelly_tier", sa.Text(), nullable=False),
        sa.Column("kelly_fraction", sa.Numeric(4, 3), nullable=False),
        sa.Column("yaml_config", sa.JSON(), nullable=True),
        sa.Column("trace_id", sa.UUID(), nullable=False),
        sa.Column("schema_version", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.text("NOW()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.text("NOW()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('candidate','validated','live','deprecated','cemetery')",
            name="ck_signal_library_status",
        ),
        sa.CheckConstraint(
            "kelly_tier IN ('research','validated','proven','high_conviction')",
            name="ck_signal_library_kelly_tier",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "idx_signal_library_id_version",
        "signal_library",
        ["signal_id", "version"],
        unique=True,
    )
    op.create_index(
        "idx_signal_library_status",
        "signal_library",
        ["status"],
        postgresql_where=sa.text("status IN ('validated','live')"),
    )
    op.create_index("idx_signal_library_sleeve", "signal_library", ["sleeve_id"])

    # ------------------------------------------------------------------ #
    #  trade_ledger — every trade attempt with full lifecycle             #
    # ------------------------------------------------------------------ #
    op.create_table(
        "trade_ledger",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("trade_id", sa.Text(), nullable=False),
        sa.Column("signal_id", sa.Text(), nullable=False),
        sa.Column("sleeve_id", sa.Text(), nullable=False),
        sa.Column("trace_id", sa.UUID(), nullable=False),
        sa.Column("underlying", sa.Text(), nullable=False),
        sa.Column("expiry_date", sa.Date(), nullable=True),
        sa.Column("strategy_type", sa.Text(), nullable=False),
        sa.Column("legs", sa.JSON(), nullable=False),
        sa.Column("action", sa.Text(), nullable=False),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("limit_price", sa.Text(), nullable=False),
        sa.Column("currency", sa.Text(), server_default=sa.text("'USD'"), nullable=False),
        sa.Column("ev_per_dollar", sa.Text(), nullable=True),
        sa.Column("p_win_base", sa.Text(), nullable=True),
        sa.Column("p_win_haircut", sa.Text(), nullable=True),
        sa.Column("kelly_fraction_used", sa.Text(), nullable=True),
        sa.Column("approved_at", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("submitted_at", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("filled_at", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("cancelled_at", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("rejected_at", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("fill_price", sa.Text(), nullable=True),
        sa.Column("fill_quantity", sa.Integer(), nullable=True),
        sa.Column("slippage_dollars", sa.Text(), nullable=True),
        sa.Column("broker_order_id", sa.Text(), nullable=True),
        sa.Column("ibkr_perm_id", sa.BigInteger(), nullable=True),
        sa.Column("regime_vol_level", sa.Text(), nullable=True),
        sa.Column("regime_trend", sa.Text(), nullable=True),
        sa.Column("regime_state_hmm", sa.Integer(), nullable=True),
        sa.Column("sizing_scalar_applied", sa.Text(), nullable=True),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("schema_version", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.text("NOW()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.text("NOW()"),
            nullable=False,
        ),
        sa.CheckConstraint("action IN ('buy','sell')", name="ck_trade_ledger_action"),
        sa.CheckConstraint(
            "status IN ('approved','submitted','filled','partial_fill','cancelled','rejected','expired')",
            name="ck_trade_ledger_status",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("trade_id", name="uq_trade_ledger_trade_id"),
    )
    op.create_index("idx_trade_ledger_signal", "trade_ledger", ["signal_id"])
    op.create_index("idx_trade_ledger_trace", "trade_ledger", ["trace_id"])
    op.create_index(
        "idx_trade_ledger_underlying",
        "trade_ledger",
        ["underlying", sa.text("created_at DESC")],
    )
    op.create_index(
        "idx_trade_ledger_status",
        "trade_ledger",
        ["status", sa.text("created_at DESC")],
    )
    op.create_index(
        "idx_trade_ledger_broker_order",
        "trade_ledger",
        ["broker_order_id"],
        postgresql_where=sa.text("broker_order_id IS NOT NULL"),
    )

    # ------------------------------------------------------------------ #
    #  no_trade_ledger — every Risk Agent rejection                       #
    # ------------------------------------------------------------------ #
    op.create_table(
        "no_trade_ledger",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("no_trade_id", sa.Text(), nullable=False),
        sa.Column("signal_id", sa.Text(), nullable=False),
        sa.Column("sleeve_id", sa.Text(), nullable=False),
        sa.Column("trace_id", sa.UUID(), nullable=False),
        sa.Column("underlying", sa.Text(), nullable=False),
        sa.Column("strategy_type", sa.Text(), nullable=True),
        sa.Column("expiry_date", sa.Date(), nullable=True),
        sa.Column("gate_failed", sa.Text(), nullable=False),
        sa.Column("gate_value", sa.Text(), nullable=True),
        sa.Column("gate_threshold", sa.Text(), nullable=True),
        sa.Column("rejection_reason", sa.Text(), nullable=False),
        sa.Column("candidate_data", sa.JSON(), nullable=False),
        sa.Column("regime_snapshot", sa.JSON(), nullable=True),
        sa.Column("schema_version", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.text("NOW()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("no_trade_id", name="uq_no_trade_ledger_no_trade_id"),
    )
    op.create_index(
        "idx_no_trade_signal",
        "no_trade_ledger",
        ["signal_id", sa.text("created_at DESC")],
    )
    op.create_index(
        "idx_no_trade_gate",
        "no_trade_ledger",
        ["gate_failed", sa.text("created_at DESC")],
    )
    op.create_index("idx_no_trade_trace", "no_trade_ledger", ["trace_id"])
    op.create_index(
        "idx_no_trade_underlying",
        "no_trade_ledger",
        ["underlying", sa.text("created_at DESC")],
    )

    # ------------------------------------------------------------------ #
    #  circuit_breaker_state — master kill-switch state per scope         #
    # ------------------------------------------------------------------ #
    op.create_table(
        "circuit_breaker_state",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("scope", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("action", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("triggered_by", sa.Text(), nullable=True),
        sa.Column("triggered_at", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("auto_reset_at", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("trace_id", sa.UUID(), nullable=True),
        sa.Column("schema_version", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.text("NOW()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.text("NOW()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('open','closed','half_open')",
            name="ck_circuit_breaker_state_status",
        ),
        sa.CheckConstraint(
            "action IN ('none','pause','halt','resume')",
            name="ck_circuit_breaker_state_action",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("scope", name="uq_circuit_breaker_scope"),
    )


def downgrade() -> None:
    """Drop all MVP tables (reverses upgrade)."""
    op.drop_table("circuit_breaker_state")
    op.drop_table("no_trade_ledger")
    op.drop_table("trade_ledger")
    op.drop_table("signal_library")
    op.drop_table("regime_history")
    op.drop_table("agent_dead_letter")
    op.drop_table("agent_outbox")
