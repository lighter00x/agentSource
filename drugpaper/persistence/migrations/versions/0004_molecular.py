"""molecular

分子流水线持久化：documents 增加分子处理状态与树状结果列（模式对齐 parse_*）。

Revision ID: 0004_molecular
Revises: 0003_conversations
Create Date: 2026-12-02
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0004_molecular"
down_revision = "0003_conversations"
branch_labels = None
depends_on = None


def _json_type() -> sa.JSON:
    return sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")


def upgrade() -> None:
    op.add_column(
        "documents",
        sa.Column("molecular_status", sa.String(length=32), nullable=False, server_default="none"),
    )
    op.add_column("documents", sa.Column("molecular_result", _json_type(), nullable=True))
    op.add_column("documents", sa.Column("molecular_error", sa.Text(), nullable=True))
    op.add_column("documents", sa.Column("molecular_started_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("documents", sa.Column("molecular_finished_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("documents", "molecular_finished_at")
    op.drop_column("documents", "molecular_started_at")
    op.drop_column("documents", "molecular_error")
    op.drop_column("documents", "molecular_result")
    op.drop_column("documents", "molecular_status")
