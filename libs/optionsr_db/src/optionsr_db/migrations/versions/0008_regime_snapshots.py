"""Regime Agent snapshot table.

Revision ID: 0008
Revises: 0007
Create Date: 2026-05-01

Quant-I deliverable: persistent classification snapshot table for the
Regime Agent (Master Plan v2 §2.2).

Tables created:
  - regime_snapshots          (one row per intraday + daily classification
                                snapshot — durable audit trail, re-emittable)

Design notes:
  - down_revision is '0007' (Quant-H Signal Research migration owns 0007).
  - All timestamp columns are TIMESTAMPTZ (timezone-aware).
  - JSONB used on Postgres (auto-upgrade); sa.Text on SQLite for dry-run
    parity with sibling migrations (0005, 0006).
  - UNIQUE on (snapshot_ts, regime_label) for ON CONFLICT DO NOTHING
    idempotency: replaying the same bar's classification cannot create a
    duplicate row, but a regime *flip* at the same timestamp is permitted
    (different label, different row).
  - Reversible: downgrade() drops the table.

Authority: Quant-I (Regime Agent deliverable)
Lock: 16 (Postgres-in-Docker), 17 (review board), 18 (quant swarm)
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic
revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _is_postgres() -> bool:
    """Return True when running against a Postgres backend."""
    bind = op.get_bind()
    return bind.dialect.name == "postgresql"


def upgrade() -> None:
    """Create the regime_snapshots table."""

    op.create_table(
        "regime_snapshots",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("snapshot_ts", sa.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("snapshot_kind", sa.Text(), nullable=False),
        sa.Column("regime_label", sa.Text(), nullable=False),
        sa.Column("prior_regime_label", sa.Text(), nullable=True),
        sa.Column("transitioned", sa.Boolean(), nullable=False, server_default=sa.text("FALSE")),
        # Inputs (decimal as Text for precision parity with other agents)
        sa.Column("vix_spot", sa.Text(), nullable=True),
        sa.Column("vvix_spot", sa.Text(), nullable=True),
        sa.Column("es_level", sa.Text(), nullable=True),
        sa.Column("vix_term_slope", sa.Text(), nullable=True),
        sa.Column("breadth_ratio", sa.Text(), nullable=True),
        sa.Column("rv_20d", sa.Text(), nullable=True),
        sa.Column("rv_60d", sa.Text(), nullable=True),
        sa.Column("spx_1min_return", sa.Text(), nullable=True),
        sa.Column("news_sentiment", sa.Text(), nullable=True),
        # Derived classification metadata
        sa.Column("vol_level", sa.Text(), nullable=False),
        sa.Column("term_structure", sa.Text(), nullable=False),
        sa.Column("breadth_band", sa.Text(), nullable=False),
        sa.Column("is_stressed_intraday", sa.Boolean(), nullable=False),
        sa.Column("regime_override", sa.Text(), nullable=True),
        sa.Column("effective_sizing_scalar", sa.Text(), nullable=False),
        sa.Column("halt_zero_dte", sa.Boolean(), nullable=False, server_default=sa.text("FALSE")),
        # Allocation overrides per Lock 12 (Quarter-Kelly capping)
        sa.Column("allocation_overrides", sa.Text(), nullable=False),
        # Provenance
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
            "snapshot_kind IN ('daily','intraday','rth_minute','off_hours_5min')",
            name="ck_regime_snapshots_kind",
        ),
        sa.CheckConstraint(
            "regime_label IN ('risk_on_low_vol','risk_on_high_vol','risk_off','crisis')",
            name="ck_regime_snapshots_label",
        ),
        sa.CheckConstraint(
            "vol_level IN ('low','normal','elevated','extreme')",
            name="ck_regime_snapshots_vol_level",
        ),
        sa.CheckConstraint(
            "term_structure IN ('contango','flat','backwardation','unknown')",
            name="ck_regime_snapshots_term_structure",
        ),
        sa.CheckConstraint(
            "breadth_band IN ('expanding','neutral','contracting','unknown')",
            name="ck_regime_snapshots_breadth_band",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "snapshot_ts",
            "regime_label",
            name="uq_regime_snapshots_ts_label",
        ),
    )
    op.create_index(
        "idx_regime_snapshots_ts",
        "regime_snapshots",
        [sa.text("snapshot_ts DESC")],
    )
    op.create_index(
        "idx_regime_snapshots_label_ts",
        "regime_snapshots",
        ["regime_label", sa.text("snapshot_ts DESC")],
    )
    op.create_index(
        "idx_regime_snapshots_trace",
        "regime_snapshots",
        ["trace_id"],
    )
    op.create_index(
        "idx_regime_snapshots_transitioned",
        "regime_snapshots",
        [sa.text("snapshot_ts DESC")],
        postgresql_where=sa.text("transitioned = TRUE"),
    )

    if _is_postgres():
        op.execute(
            "ALTER TABLE regime_snapshots "
            "ALTER COLUMN payload_json SET DATA TYPE JSONB USING payload_json::jsonb"
        )
        op.execute(
            "ALTER TABLE regime_snapshots "
            "ALTER COLUMN allocation_overrides "
            "SET DATA TYPE JSONB USING allocation_overrides::jsonb"
        )


def downgrade() -> None:
    """Drop the regime_snapshots table (reverse of upgrade)."""
    op.drop_index("idx_regime_snapshots_transitioned", table_name="regime_snapshots")
    op.drop_index("idx_regime_snapshots_trace", table_name="regime_snapshots")
    op.drop_index("idx_regime_snapshots_label_ts", table_name="regime_snapshots")
    op.drop_index("idx_regime_snapshots_ts", table_name="regime_snapshots")
    op.drop_table("regime_snapshots")
