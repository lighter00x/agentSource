"""Durable merged-figure classification jobs and immutable results.

Revision ID: 0007_figure_classification
Revises: 0006_json_files
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0007_figure_classification"
down_revision = "0006_json_files"
branch_labels = None
depends_on = None


def upgrade() -> None:
    j = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")
    op.add_column(
        "documents", sa.Column("parse_generation", sa.Integer(), nullable=False, server_default="0")
    )
    op.add_column(
        "documents", sa.Column("classification_revision", sa.Integer(), nullable=False, server_default="0")
    )

    def common() -> list[sa.Column[Any]]:
        return [
            sa.Column("id", sa.String(64), primary_key=True),
            sa.Column("user_id", sa.String(64), nullable=False, server_default="default"),
            sa.Column(
                "document_id",
                sa.String(64),
                sa.ForeignKey("documents.id", ondelete="CASCADE"),
                nullable=False,
            ),
        ]

    op.create_table(
        "figure_classification_jobs",
        *common(),
        sa.Column("generation", sa.Integer(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("layout_ref", sa.String(64), nullable=False),
        sa.Column("source_hash", sa.String(64), nullable=False),
        sa.Column("policy_hash", sa.String(64), nullable=False),
        sa.Column("request_id", sa.String(96), nullable=False),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("full_document", sa.Boolean(), nullable=False),
        sa.Column("force", sa.Boolean(), nullable=False),
        sa.Column("retry_of", sa.String(64)),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("error", sa.Text()),
        sa.Column("policy", j, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("user_id", "document_id", "request_id", name="uq_figure_classification_request"),
    )
    op.create_index(
        "ix_figure_jobs_scope", "figure_classification_jobs", ["user_id", "document_id", "revision"]
    )
    op.create_table(
        "figure_classification_results",
        *common(),
        sa.Column("input_signature", sa.String(64), nullable=False),
        sa.Column("payload", j, nullable=False),
        sa.Column("payload_hash", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index(
        "ix_figure_results_cache",
        "figure_classification_results",
        ["user_id", "document_id", "input_signature"],
    )
    op.create_table(
        "figure_classification_items",
        *common(),
        sa.Column(
            "job_id",
            sa.String(64),
            sa.ForeignKey("figure_classification_jobs.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("block_ref", sa.String(32), nullable=False),
        sa.Column("source", j, nullable=False),
        sa.Column("input_signature", sa.String(64), nullable=False),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("attempt", sa.Integer(), nullable=False),
        sa.Column("lease_token", sa.String(64)),
        sa.Column("lease_until", sa.DateTime(timezone=True)),
        sa.Column("result_id", sa.String(64), sa.ForeignKey("figure_classification_results.id")),
        sa.Column("cached", sa.Boolean(), nullable=False),
        sa.Column("error", sa.Text()),
        sa.UniqueConstraint("job_id", "block_ref", name="uq_figure_classification_block"),
    )
    op.create_index("ix_figure_items_work", "figure_classification_items", ["status", "lease_until"])


def downgrade() -> None:
    op.drop_table("figure_classification_items")
    op.drop_table("figure_classification_results")
    op.drop_table("figure_classification_jobs")
    op.drop_column("documents", "classification_revision")
    op.drop_column("documents", "parse_generation")
