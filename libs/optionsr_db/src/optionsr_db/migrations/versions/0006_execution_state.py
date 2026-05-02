"""Execution Agent state tables.

Revision ID: 0006
Revises: 0005
Create Date: 2026-05-01

Quant-G deliverable: persistent state tables for the Execution Agent.

Tables created:
  - execution_order_book      (parent BAG combo orders, working/terminal)
  - execution_fills           (per-fill events, full and partial)
  - execution_slippage        (per-fill slippage measurements)
  - execution_rejections      (broker rejections — distinct from Risk's
                                no_trade_ledger which records Risk-side
                                rejections)

Design notes:
  - down_revision is '0005' (Quant-F Risk migration owns 0005).
  - All timestamp columns are TIMESTAMPTZ (timezone-aware).
  - JSONB used on Postgres; sa.Text on SQLite (alembic dry-run passes on
    both via the ``_is_postgres()`` guard).
  - UNIQUE on execution_order_book.trade_id — exactly-once delivery from Risk.
  - UNIQUE on execution_fills.order_id — IBKR order_id is unique per submit.
  - Reversible: downgrade() drops all four tables in reverse dep order.

Authority: Quant-G (Execution Agent deliverable)
Lock: 16 (Postgres-in-Docker), 17 (review board)
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic
revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _is_postgres() -> bool:
    """Return True when running against a Postgres backend."""
    bind = op.get_bind()
    return bind.dialect.name == "postgresql"


def upgrade() -> None:
    """Create the four Execution Agent state tables."""

    # ------------------------------------------------------------------ #
    #  execution_order_book                                                #
    # ------------------------------------------------------------------ #
    op.create_table(
        "execution_order_book",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("trade_id", sa.Text(), nullable=False),
        sa.Column("order_id", sa.Text(), nullable=True),
        sa.Column("signal_id", sa.Text(), nullable=True),
        sa.Column("sleeve_id", sa.Text(), nullable=True),
        sa.Column("underlying", sa.Text(), nullable=False),
        sa.Column("action", sa.Text(), nullable=False),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("limit_price", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column(
            "cumulative_filled",
            sa.Integer(),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column("submitted_at", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("last_event_at", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("rejection_code", sa.Integer(), nullable=True),
        sa.Column("rejection_msg", sa.Text(), nullable=True),
        sa.Column("trace_id", sa.Text(), nullable=False),
        sa.Column("schema_version", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column("payload_json", sa.Text(), nullable=False),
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
            "status IN ('pending','submitted','partial_fill','filled',"
            "'cancelled','rejected','expired')",
            name="ck_execution_order_book_status",
        ),
        sa.CheckConstraint(
            "action IN ('BUY','SELL')",
            name="ck_execution_order_book_action",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("trade_id", name="uq_execution_order_book_trade_id"),
    )
    op.create_index(
        "idx_execution_order_book_status",
        "execution_order_book",
        ["status", sa.text("created_at DESC")],
    )
    op.create_index(
        "idx_execution_order_book_underlying",
        "execution_order_book",
        ["underlying", sa.text("created_at DESC")],
    )
    op.create_index(
        "idx_execution_order_book_trace",
        "execution_order_book",
        ["trace_id"],
    )

    # ------------------------------------------------------------------ #
    #  execution_fills                                                     #
    # ------------------------------------------------------------------ #
    op.create_table(
        "execution_fills",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("order_id", sa.Text(), nullable=False),
        sa.Column("trade_id", sa.Text(), nullable=False),
        sa.Column("signal_id", sa.Text(), nullable=True),
        sa.Column("sleeve_id", sa.Text(), nullable=True),
        sa.Column("underlying", sa.Text(), nullable=False),
        sa.Column("fill_price", sa.Text(), nullable=False),
        sa.Column("fill_quantity", sa.Integer(), nullable=False),
        sa.Column("limit_price", sa.Text(), nullable=False),
        sa.Column("slippage_dollars", sa.Text(), nullable=False),
        sa.Column("fill_status", sa.Text(), nullable=False),
        sa.Column("fill_exchange_ts", sa.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("ibkr_perm_id", sa.BigInteger(), nullable=True),
        sa.Column("trace_id", sa.Text(), nullable=False),
        sa.Column("schema_version", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column("payload_json", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.text("NOW()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "fill_status IN ('filled','partial_fill')",
            name="ck_execution_fills_status",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("order_id", name="uq_execution_fills_order_id"),
    )
    op.create_index(
        "idx_execution_fills_trade",
        "execution_fills",
        ["trade_id", sa.text("created_at DESC")],
    )
    op.create_index(
        "idx_execution_fills_sleeve_date",
        "execution_fills",
        ["sleeve_id", sa.text("created_at DESC")],
    )
    op.create_index(
        "idx_execution_fills_trace",
        "execution_fills",
        ["trace_id"],
    )

    # ------------------------------------------------------------------ #
    #  execution_slippage                                                  #
    # ------------------------------------------------------------------ #
    op.create_table(
        "execution_slippage",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("trade_id", sa.Text(), nullable=False),
        sa.Column("order_id", sa.Text(), nullable=True),
        sa.Column("sleeve_id", sa.Text(), nullable=True),
        sa.Column("underlying", sa.Text(), nullable=False),
        sa.Column("fill_price", sa.Text(), nullable=False),
        sa.Column("expected_mid", sa.Text(), nullable=False),
        sa.Column("slippage_per_combo", sa.Text(), nullable=False),
        sa.Column("slippage_pct", sa.Text(), nullable=False),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("total_slippage_dollars", sa.Text(), nullable=True),
        sa.Column("fill_exchange_ts", sa.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("trace_id", sa.Text(), nullable=False),
        sa.Column("schema_version", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column("payload_json", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.text("NOW()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "idx_execution_slippage_trade",
        "execution_slippage",
        ["trade_id", sa.text("created_at DESC")],
    )
    op.create_index(
        "idx_execution_slippage_sleeve_date",
        "execution_slippage",
        ["sleeve_id", sa.text("created_at DESC")],
    )
    op.create_index(
        "idx_execution_slippage_trace",
        "execution_slippage",
        ["trace_id"],
    )

    # ------------------------------------------------------------------ #
    #  execution_rejections                                                #
    # ------------------------------------------------------------------ #
    op.create_table(
        "execution_rejections",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("trade_id", sa.Text(), nullable=False),
        sa.Column("order_id", sa.Text(), nullable=True),
        sa.Column("signal_id", sa.Text(), nullable=True),
        sa.Column("underlying", sa.Text(), nullable=False),
        sa.Column("ibkr_error_code", sa.Integer(), nullable=False),
        sa.Column("ibkr_error_msg", sa.Text(), nullable=False),
        sa.Column("rejection_category", sa.Text(), nullable=True),
        sa.Column("rejected_at", sa.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("submitted_price", sa.Text(), nullable=True),
        sa.Column("trace_id", sa.Text(), nullable=False),
        sa.Column("schema_version", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column("payload_json", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.text("NOW()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "rejection_category IS NULL OR rejection_category IN ("
            "'insufficient_margin','market_closed','contract_not_found',"
            "'price_out_of_range','duplicate_order','connection_lost','other')",
            name="ck_execution_rejections_category",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "idx_execution_rejections_trade",
        "execution_rejections",
        ["trade_id"],
    )
    op.create_index(
        "idx_execution_rejections_category_date",
        "execution_rejections",
        ["rejection_category", sa.text("rejected_at DESC")],
    )
    op.create_index(
        "idx_execution_rejections_trace",
        "execution_rejections",
        ["trace_id"],
    )

    # ------------------------------------------------------------------ #
    #  JSONB upgrade (Postgres only)                                       #
    # ------------------------------------------------------------------ #
    if _is_postgres():
        for table in (
            "execution_order_book",
            "execution_fills",
            "execution_slippage",
            "execution_rejections",
        ):
            op.execute(
                f"ALTER TABLE {table} ALTER COLUMN payload_json "
                f"SET DATA TYPE JSONB USING payload_json::jsonb"
            )


def downgrade() -> None:
    """Drop all Execution Agent state tables (reverse of upgrade)."""
    op.drop_table("execution_rejections")
    op.drop_table("execution_slippage")
    op.drop_table("execution_fills")
    op.drop_table("execution_order_book")
