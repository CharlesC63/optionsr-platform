"""Signal Research findings — replay-idempotency UNIQUE fix.

Revision ID: 0010
Revises: 0009
Create Date: 2026-05-01

Wave-4 fix-up (F-H-01 BLOCK): the original 0007 migration anchored the
replay-idempotency UNIQUE constraint on
``(sleeve_id, strategy_id, lookback_days, regime_filter, emitted_at)``.
Because the agent stamps ``emitted_at = datetime.now(tz=UTC)`` at emit
time, every retry of the same logical research request produced a
*different* tuple — defeating ``ON CONFLICT DO NOTHING``. Replays were
NOT idempotent; the audit ledger and outbox both grew duplicates.

This migration replaces the offending UNIQUE with a tuple based on a
deterministic ``dedup_key`` column. The agent renders ``dedup_key``
from the inbound request's stable identifiers — not from wallclock —
so a replay of the same logical request collapses onto the existing
row.

Changes:
  - Add ``dedup_key TEXT`` column to ``signal_research_findings``.
  - Backfill ``dedup_key`` for any existing rows using a stable
    expression on the existing columns (deterministic).
  - Make ``dedup_key`` NOT NULL after backfill.
  - Drop the old UNIQUE on
    ``(sleeve_id, strategy_id, lookback_days, regime_filter, emitted_at)``.
  - Add a new UNIQUE on ``(dedup_key)``.

Reversible: ``downgrade()`` reverses every step.

Authority: Wave-4 fix-up swarm (Lock 17 review board)
Lock: 16 (Postgres-in-Docker), 17 (review board)
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic
revision: str = "0010"
down_revision: str | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


_OLD_UNIQUE_NAME = "uq_signal_research_findings_replay"
_NEW_UNIQUE_NAME = "uq_signal_research_findings_dedup"


def _is_postgres() -> bool:
    bind = op.get_bind()
    return bind.dialect.name == "postgresql"


def upgrade() -> None:
    """Replace the wallclock-based UNIQUE with a deterministic dedup_key UNIQUE.

    Uses ``batch_alter_table`` so the migration runs cleanly on SQLite
    (which lacks ``ALTER COLUMN`` and ``DROP CONSTRAINT``) by recreating
    the table with the new schema.
    """
    # 1. Add dedup_key column (nullable for backfill).
    with op.batch_alter_table("signal_research_findings") as batch_op:
        batch_op.add_column(sa.Column("dedup_key", sa.Text(), nullable=True))

    # 2. Backfill dedup_key on existing rows. We rebuild the same string
    #    the new agent code uses for legacy rows: "finding|{sleeve}|{strategy}|
    #    {lookback}|{regime}|legacy:{finding_id}". The ``legacy:{finding_id}``
    #    suffix guarantees uniqueness even for pre-fix rows that only differ
    #    by emitted_at — we never want the migration itself to merge rows.
    op.execute(
        "UPDATE signal_research_findings SET dedup_key = "
        "'finding|' || sleeve_id || '|' || strategy_id || '|' || "
        "CAST(lookback_days AS TEXT) || '|' || regime_filter || "
        "'|legacy:' || finding_id "
        "WHERE dedup_key IS NULL"
    )

    # 3. Make dedup_key NOT NULL, drop the old UNIQUE, add the new UNIQUE —
    #    all in one batch so SQLite's table-recreate path applies the
    #    full transformation atomically.
    with op.batch_alter_table("signal_research_findings") as batch_op:
        batch_op.alter_column(
            "dedup_key",
            existing_type=sa.Text(),
            nullable=False,
        )
        batch_op.drop_constraint(_OLD_UNIQUE_NAME, type_="unique")
        batch_op.create_unique_constraint(_NEW_UNIQUE_NAME, ["dedup_key"])


def downgrade() -> None:
    """Reverse: drop dedup_key UNIQUE/column, restore old UNIQUE."""
    with op.batch_alter_table("signal_research_findings") as batch_op:
        batch_op.drop_constraint(_NEW_UNIQUE_NAME, type_="unique")
        batch_op.create_unique_constraint(
            _OLD_UNIQUE_NAME,
            ["sleeve_id", "strategy_id", "lookback_days", "regime_filter", "emitted_at"],
        )
        batch_op.drop_column("dedup_key")
