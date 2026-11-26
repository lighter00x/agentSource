"""Persistent, session-scoped JSON collaboration for multi-agent work."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0009_agent_sessions"
down_revision = "0008_full_text"
branch_labels = None
depends_on = None


def upgrade() -> None:
    jt = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")

    op.create_table(
        "agent_sessions",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("user_id", sa.String(64), nullable=False, server_default="default"),
        sa.Column("root_run_id", sa.String(96)),
        sa.Column("document_id", sa.String(64)),
        sa.Column("status", sa.String(32), nullable=False, server_default="active"),
        sa.Column("goal", jt, nullable=False),
        sa.Column("config", jt, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True)),
    )
    op.create_index("ix_agent_sessions_user_status", "agent_sessions", ["user_id", "status"])
    op.create_index("ix_agent_sessions_root_run", "agent_sessions", ["root_run_id"])

    op.create_table(
        "agent_tasks",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("user_id", sa.String(64), nullable=False, server_default="default"),
        sa.Column(
            "session_id",
            sa.String(64),
            sa.ForeignKey("agent_sessions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("parent_task_id", sa.String(64)),
        sa.Column("run_id", sa.String(96)),
        sa.Column("agent_name", sa.String(128), nullable=False),
        sa.Column("task_type", sa.String(64), nullable=False, server_default="general"),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("topics", jt, nullable=False),
        sa.Column("status", sa.String(32), nullable=False, server_default="queued"),
        sa.Column("input", jt, nullable=False),
        sa.Column("output_schema", jt, nullable=False),
        sa.Column("output_schema_hash", sa.String(64), nullable=False),
        sa.Column("result_object_id", sa.String(64)),
        sa.Column("attempt", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("error", jt),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("ended_at", sa.DateTime(timezone=True)),
    )
    op.create_index("ix_agent_tasks_session_status", "agent_tasks", ["session_id", "status"])
    op.create_index("ix_agent_tasks_parent", "agent_tasks", ["parent_task_id"])
    op.create_index("ix_agent_tasks_run", "agent_tasks", ["run_id"])

    op.create_table(
        "session_objects",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("user_id", sa.String(64), nullable=False, server_default="default"),
        sa.Column(
            "session_id",
            sa.String(64),
            sa.ForeignKey("agent_sessions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "producer_task_id",
            sa.String(64),
            sa.ForeignKey("agent_tasks.id", ondelete="SET NULL"),
        ),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("schema_name", sa.String(128), nullable=False),
        sa.Column("schema_version", sa.String(32), nullable=False),
        sa.Column("schema_hash", sa.String(64), nullable=False),
        sa.Column("payload", jt),
        sa.Column("blob_ref", sa.String(64)),
        sa.Column("payload_sha256", sa.String(64), nullable=False),
        sa.Column("descriptor", jt, nullable=False),
        sa.Column("validation_status", sa.String(32), nullable=False, server_default="validated"),
        sa.Column("validation_errors", jt, nullable=False),
        sa.Column(
            "supersedes_id",
            sa.String(64),
            sa.ForeignKey("session_objects.id", ondelete="SET NULL"),
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint(
            "session_id",
            "producer_task_id",
            "payload_sha256",
            "kind",
            "schema_hash",
            name="uq_session_object_payload",
        ),
    )
    op.create_index("ix_session_objects_session_kind", "session_objects", ["session_id", "kind"])
    op.create_index("ix_session_objects_producer", "session_objects", ["producer_task_id"])
    op.create_index(
        "ix_session_objects_schema",
        "session_objects",
        ["session_id", "schema_name", "schema_version"],
    )

    op.create_table(
        "session_events",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("user_id", sa.String(64), nullable=False, server_default="default"),
        sa.Column(
            "session_id",
            sa.String(64),
            sa.ForeignKey("agent_sessions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("producer_task_id", sa.String(64)),
        sa.Column("event_type", sa.String(32), nullable=False),
        sa.Column("topic", sa.String(128), nullable=False, server_default="general"),
        sa.Column("audience", sa.String(16), nullable=False, server_default="all"),
        sa.Column("recipient_task_id", sa.String(64)),
        sa.Column("object_id", sa.String(64)),
        sa.Column("envelope", jt, nullable=False),
        sa.Column("priority", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("idempotency_key", sa.String(160), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("session_id", "idempotency_key", name="uq_session_event_idempotency"),
    )
    op.create_index("ix_session_events_session_id", "session_events", ["session_id", "id"])
    op.create_index(
        "ix_session_events_recipient",
        "session_events",
        ["session_id", "recipient_task_id", "id"],
    )

    op.create_table(
        "session_cursors",
        sa.Column(
            "session_id",
            sa.String(64),
            sa.ForeignKey("agent_sessions.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("consumer_id", sa.String(96), primary_key=True),
        sa.Column("user_id", sa.String(64), nullable=False, server_default="default"),
        sa.Column("last_event_id", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("session_cursors")
    op.drop_index("ix_session_events_recipient", table_name="session_events")
    op.drop_index("ix_session_events_session_id", table_name="session_events")
    op.drop_table("session_events")
    op.drop_index("ix_session_objects_schema", table_name="session_objects")
    op.drop_index("ix_session_objects_producer", table_name="session_objects")
    op.drop_index("ix_session_objects_session_kind", table_name="session_objects")
    op.drop_table("session_objects")
    op.drop_index("ix_agent_tasks_run", table_name="agent_tasks")
    op.drop_index("ix_agent_tasks_parent", table_name="agent_tasks")
    op.drop_index("ix_agent_tasks_session_status", table_name="agent_tasks")
    op.drop_table("agent_tasks")
    op.drop_index("ix_agent_sessions_root_run", table_name="agent_sessions")
    op.drop_index("ix_agent_sessions_user_status", table_name="agent_sessions")
    op.drop_table("agent_sessions")
