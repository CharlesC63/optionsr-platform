"""Experiments ledger — every backtest logged with mandatory decision + rationale.

Revision ID: 0011
Revises: 0010
Create Date: 2026-05-04

Phase 4 DoD per Master Plan v2 §8: every backtest result lands in this
ledger; ``decision`` and ``rationale`` are NOT NULL fields.  The
Hypothesis Agent, the Signal Research Agent, and the cockpit Research
Lab all read/write this table.

Schema:
    - id                      : UUID primary key (gen_random_uuid on PG;
                                 random.uuid string on SQLite).
    - parent_experiment_id    : UUID, nullable, self-FK (decision DAG).
    - sleeve_id               : TEXT NOT NULL.
    - signal_id               : TEXT NOT NULL.
    - hypothesis_doc_path     : TEXT NOT NULL — path to
                                 ``hypotheses/{signal_id}_v{N}.md``.
    - run_started_at          : TIMESTAMPTZ NOT NULL.
    - run_completed_at        : TIMESTAMPTZ, nullable (in-flight runs).
    - kernel_version          : TEXT NOT NULL.
    - param_keys              : JSONB NOT NULL — locked parameter keys
                                 (Wave-4 Lock 18 — locked params only).
    - metrics                 : JSONB NOT NULL — sharpe, dsr, pbo,
                                 cpcv_paths, fold_results,
                                 ensemble_ablation, etc.
    - gates_passed            : JSONB NOT NULL — {gate_1: bool, ...,
                                 gate_5: bool} per Master Plan §8 8-gate
                                 framework.
    - decision                : TEXT NOT NULL — enum ``promote`` /
                                 ``reject`` / ``iterate`` / ``cemetery``
                                 (CHECK constraint).
    - rationale               : TEXT NOT NULL — min 50 chars enforced at
                                 the application layer (the agent owns
                                 the message, not the DB).
    - decided_by              : TEXT NOT NULL — ``hypothesis_agent``,
                                 ``signal_research_agent``,
                                 ``human:charles``, etc.
    - decided_at              : TIMESTAMPTZ NOT NULL DEFAULT now().
    - artifact_s3_uri         : TEXT, nullable — pointer to the full
                                 backtest artifact in S3.

Indexes:
    - (sleeve_id, decided_at DESC)        — sleeve timelines.
    - (parent_experiment_id)              — DAG traversal.
    - (decision)                          — decision rollups.

Reversible: ``downgrade()`` drops the table and all its indexes.

Authority: M9 / Phase 4 closure (Master Plan v2 §8 DoD)
Lock: 16 (Postgres-in-Docker), 17 (review board), 18 (locked params)
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic
revision: str = "0011"
down_revision: str | None = "0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


_TABLE_NAME = "experiments"
_DECISION_CK = "ck_experiments_decision"
_PARENT_FK = "fk_experiments_parent_experiment_id"
_PK = "pk_experiments"
_IDX_SLEEVE_TIMELINE = "idx_experiments_sleeve_decided_at"
_IDX_PARENT = "idx_experiments_parent_experiment_id"
_IDX_DECISION = "idx_experiments_decision"


def _is_postgres() -> bool:
    """Return True when running against a Postgres backend."""
    bind = op.get_bind()
    return bind.dialect.name == "postgresql"


def _uuid_type() -> Any:
    """UUID column type — postgresql.UUID(as_uuid=True) on PG, TEXT on SQLite.

    Alembic's dry-run path uses SQLite, which has no native UUID type;
    matching the storage to the dialect keeps the migration runnable
    under both.  Return type is ``Any`` because SQLAlchemy's TypeEngine
    is generic in the value's Python type and the two branches return
    distinct generic instantiations — :class:`UUID` vs :class:`Text` —
    that have no useful common supertype to expose to mypy.
    """
    if _is_postgres():
        return postgresql.UUID(as_uuid=True)
    return sa.Text()


def _jsonb_type() -> Any:
    """JSONB column type — postgresql.JSONB on PG, sa.JSON on SQLite."""
    if _is_postgres():
        return postgresql.JSONB()
    return sa.JSON()


def upgrade() -> None:
    """Create the experiments ledger table, indexes, and constraints."""
    op.create_table(
        _TABLE_NAME,
        sa.Column("id", _uuid_type(), nullable=False),
        sa.Column("parent_experiment_id", _uuid_type(), nullable=True),
        sa.Column("sleeve_id", sa.Text(), nullable=False),
        sa.Column("signal_id", sa.Text(), nullable=False),
        sa.Column("hypothesis_doc_path", sa.Text(), nullable=False),
        sa.Column("run_started_at", sa.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("run_completed_at", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("kernel_version", sa.Text(), nullable=False),
        sa.Column("param_keys", _jsonb_type(), nullable=False),
        sa.Column("metrics", _jsonb_type(), nullable=False),
        sa.Column("gates_passed", _jsonb_type(), nullable=False),
        sa.Column("decision", sa.Text(), nullable=False),
        sa.Column("rationale", sa.Text(), nullable=False),
        sa.Column("decided_by", sa.Text(), nullable=False),
        sa.Column(
            "decided_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.text("NOW()" if _is_postgres() else "CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column("artifact_s3_uri", sa.Text(), nullable=True),
        sa.CheckConstraint(
            "decision IN ('promote','reject','iterate','cemetery')",
            name=_DECISION_CK,
        ),
        sa.ForeignKeyConstraint(
            ["parent_experiment_id"],
            [f"{_TABLE_NAME}.id"],
            name=_PARENT_FK,
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=_PK),
    )

    op.create_index(
        _IDX_SLEEVE_TIMELINE,
        _TABLE_NAME,
        ["sleeve_id", sa.text("decided_at DESC")],
    )
    op.create_index(
        _IDX_PARENT,
        _TABLE_NAME,
        ["parent_experiment_id"],
    )
    op.create_index(
        _IDX_DECISION,
        _TABLE_NAME,
        ["decision"],
    )


def downgrade() -> None:
    """Drop the experiments ledger table and all its indexes."""
    op.drop_index(_IDX_DECISION, table_name=_TABLE_NAME)
    op.drop_index(_IDX_PARENT, table_name=_TABLE_NAME)
    op.drop_index(_IDX_SLEEVE_TIMELINE, table_name=_TABLE_NAME)
    op.drop_table(_TABLE_NAME)
