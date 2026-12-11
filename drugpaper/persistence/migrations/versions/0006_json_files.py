"""Versioned JSON working files.

Revision ID: 0006_json_files
Revises: 0005_text_contexts
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0006_json_files"
down_revision = "0005_text_contexts"
branch_labels = None
depends_on = None


def upgrade() -> None:
    json_type = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")
    op.create_table(
        "json_files",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("user_id", sa.String(64), nullable=False, server_default="default"),
        sa.Column("session_id", sa.String(64), sa.ForeignKey("agent_sessions.id"), nullable=False),
        sa.Column("logical_key", sa.String(256), nullable=False),
        sa.Column("writer_task_id", sa.String(64), sa.ForeignKey("agent_tasks.id"), nullable=False),
        sa.Column("editable_paths", json_type, nullable=False),
        sa.Column("creation_fingerprint", sa.String(64), nullable=False),
        sa.Column("head_version", sa.Integer(), nullable=False),
        sa.Column("head_sha256", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("user_id", "session_id", "logical_key", name="uq_json_files_key"),
    )
    op.create_index("ix_json_files_session", "json_files", ["user_id", "session_id"])
    op.create_table(
        "json_file_versions",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("user_id", sa.String(64), nullable=False, server_default="default"),
        sa.Column("session_id", sa.String(64), sa.ForeignKey("agent_sessions.id"), nullable=False),
        sa.Column("file_id", sa.String(64), sa.ForeignKey("json_files.id"), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("parent_version", sa.Integer()),
        sa.Column("base_sha256", sa.String(64)),
        sa.Column("blob_ref", sa.String(64), nullable=False),
        sa.Column("patch_blob_ref", sa.String(64), nullable=False),
        sa.Column("byte_count", sa.Integer(), nullable=False),
        sa.Column("operation_count", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("request_id", sa.String(96), nullable=False),
        sa.Column("request_fingerprint", sa.String(64), nullable=False),
        sa.Column("writer_task_id", sa.String(64), nullable=False),
        sa.Column("run_id", sa.String(96)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("file_id", "version", name="uq_json_file_version"),
        sa.UniqueConstraint("file_id", "request_id", name="uq_json_file_request"),
    )
    op.create_index(
        "ix_json_file_versions_session", "json_file_versions", ["user_id", "session_id", "file_id"]
    )


def downgrade() -> None:
    op.drop_index("ix_json_file_versions_session", table_name="json_file_versions")
    op.drop_table("json_file_versions")
    op.drop_index("ix_json_files_session", table_name="json_files")
    op.drop_table("json_files")
