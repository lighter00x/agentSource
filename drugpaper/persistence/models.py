"""SQLAlchemy 模型：运行、产物、Skill/能力与会话协作。

所有表带 `user_id`；多租户隔离目前只预留列与查询参数，尚未启用鉴权或 RLS。
JSON 字段在 PostgreSQL 上是 JSONB，在 SQLite 上是 JSON。
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

JsonType = JSON().with_variant(JSONB(), "postgresql")
DEFAULT_USER = "default"


def utcnow() -> datetime:
    return datetime.now(UTC)


class Base(DeclarativeBase):
    type_annotation_map = {dict[str, Any]: JsonType, list[Any]: JsonType}


def _user_col() -> Mapped[str]:
    return mapped_column(String(64), nullable=False, default=DEFAULT_USER, server_default=text("'default'"))


class RunRow(Base):
    __tablename__ = "runs"
    __table_args__ = (Index("ix_runs_parent", "parent_run_id"), Index("ix_runs_trace", "trace_id"))

    id: Mapped[str] = mapped_column(String(96), primary_key=True)
    user_id: Mapped[str] = _user_col()
    # 可选的外部作用域（文档、数据集、工作区等）；框架不解释其语义。
    scope_id: Mapped[str | None] = mapped_column(String(64))
    # agent / skill / model_call / tool / validation / event / chat_turn
    run_type: Mapped[str] = mapped_column(String(32), nullable=False)
    component: Mapped[str] = mapped_column(String(128), nullable=False)
    component_version: Mapped[str | None] = mapped_column(String(64))
    component_hash: Mapped[str | None] = mapped_column(String(64))
    inputs: Mapped[dict[str, Any]] = mapped_column(JsonType, default=dict)
    outputs: Mapped[dict[str, Any]] = mapped_column(JsonType, default=dict)
    model: Mapped[dict[str, Any] | None] = mapped_column(JsonType)
    parent_run_id: Mapped[str | None] = mapped_column(String(96))
    trace_id: Mapped[str | None] = mapped_column(String(96))
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="running")
    error: Mapped[dict[str, Any] | None] = mapped_column(JsonType)
    metrics: Mapped[dict[str, Any]] = mapped_column(JsonType, default=dict)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ArtifactRow(Base):
    __tablename__ = "artifacts"
    __table_args__ = (
        Index(
            "uq_artifacts_active_work_unit",
            "work_unit_key",
            unique=True,
            postgresql_where=text("is_active"),
            sqlite_where=text("is_active"),
        ),
        Index("ix_artifacts_scope_target", "scope_id", "target_ref"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = _user_col()
    scope_id: Mapped[str | None] = mapped_column(String(64))
    artifact_type: Mapped[str] = mapped_column(String(64), nullable=False)
    target_ref: Mapped[str] = mapped_column(String(256), nullable=False)
    work_unit_key: Mapped[str] = mapped_column(String(256), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    schema_name: Mapped[str | None] = mapped_column(String(128))
    schema_version: Mapped[str | None] = mapped_column(String(32))
    payload: Mapped[dict[str, Any] | None] = mapped_column(JsonType)
    blob_ref: Mapped[str | None] = mapped_column(String(64))
    input_fingerprint: Mapped[str | None] = mapped_column(String(64))
    run_id: Mapped[str | None] = mapped_column(String(96))
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="completed")
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    confidence: Mapped[float | None] = mapped_column(Float)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ArtifactDependencyRow(Base):
    __tablename__ = "artifact_dependencies"
    __table_args__ = (
        Index("ix_artifact_deps_upstream", "upstream"),
        Index("ix_artifact_deps_downstream", "downstream"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = _user_col()
    upstream: Mapped[str] = mapped_column(String(256), nullable=False)
    downstream: Mapped[str] = mapped_column(String(64), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False, default="input")


# ---------------------------------------------------------------- 文档


class DocumentRow(Base):
    """前端上传的 PDF 及其解析状态。

    ``pdf_blob_ref`` 是 BlobStore 内容引用；``sha256`` 与之相同（内容寻址），单独保留便于按文件去重查询。
    ``parse_result`` 保存 mineru_parse 返回的索引（``files[]``、``doc_out``、``local_dir`` 等），
    产物本身仍在 BlobStore / 目录视图里，这里只存引用。同一用户同一内容只保留一条记录。
    """

    __tablename__ = "documents"
    __table_args__ = (
        UniqueConstraint("user_id", "sha256", name="uq_documents_user_sha256"),
        Index("ix_documents_user_status", "user_id", "status"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = _user_col()
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    pdf_blob_ref: Mapped[str] = mapped_column(String(64), nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    page_count: Mapped[int | None] = mapped_column(Integer)
    # uploaded → parsing → parsed | failed
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="uploaded")
    parse_generation: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    classification_revision: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    parse_task_id: Mapped[str | None] = mapped_column(String(64))
    parse_result: Mapped[dict[str, Any] | None] = mapped_column(JsonType)
    parse_error: Mapped[str | None] = mapped_column(Text)
    parse_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    parsed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # 检索索引状态独立于解析状态：none → indexing → indexed | failed，便于重新索引而不重新解析。
    index_status: Mapped[str] = mapped_column(String(32), nullable=False, default="none")
    index_error: Mapped[str | None] = mapped_column(Text)
    # 分子流水线状态独立于解析状态：none → running → done | failed。
    # molecular_result 是树状 JSON（document → figures → molecules），与 parse_result 同一
    # 持久化模式：权威数据进本列，大字节（裁剪子图）在 BlobStore，这里只存引用。
    molecular_status: Mapped[str] = mapped_column(String(32), nullable=False, default="none")
    molecular_result: Mapped[dict[str, Any] | None] = mapped_column(JsonType)
    molecular_error: Mapped[str | None] = mapped_column(Text)
    molecular_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    molecular_finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


# ---------------------------------------------------------------- 用户可见会话管理层


class WorkspaceRow(Base):
    """用户可见「任务」：一份文档 + 若干会话。初版一个任务绑定一份文档。

    与协作层的 ``agent_sessions`` 无关：后者是多智能体的运行边界，本表是前端可见对象。
    ``(user_id, document_id)`` 唯一，同一用户同一文档只建一个任务。
    """

    __tablename__ = "workspaces"
    __table_args__ = (
        UniqueConstraint("user_id", "document_id", name="uq_workspaces_user_document"),
        Index("ix_workspaces_user_created", "user_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = _user_col()
    document_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("documents.id", ondelete="CASCADE"), nullable=False
    )
    title: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class ConversationRow(Base):
    """用户可见「会话」：一个多轮对话。``id`` 同时作为 LangGraph 的 ``thread_id``，
    让同一会话的所有 run 共享同一份 checkpoint 历史。``workspace_id`` 为空即普通会话。
    """

    __tablename__ = "conversations"
    __table_args__ = (
        Index("ix_conversations_user_workspace_updated", "user_id", "workspace_id", "updated_at"),
        Index("ix_conversations_user_updated", "user_id", "updated_at"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = _user_col()
    workspace_id: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("workspaces.id", ondelete="CASCADE")
    )
    title: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class MessageRow(Base):
    """前端展示用消息（user / assistant）。与 checkpoint 分离：checkpoint 是运行态
    （含工具消息），本表是稳定、可分页的展示态；两者用 ``run_id`` 关联。

    ``in_progress`` 用于数据库层互斥：同一会话同时最多一条进行中的 assistant 消息，
    由部分唯一索引保证（不依赖进程内锁）。
    """

    __tablename__ = "messages"
    __table_args__ = (
        Index("ix_messages_conversation_created", "conversation_id", "created_at"),
        Index(
            "uq_messages_conversation_in_progress",
            "conversation_id",
            unique=True,
            postgresql_where=text("in_progress"),
            sqlite_where=text("in_progress"),
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = _user_col()
    conversation_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("conversations.id", ondelete="CASCADE"), nullable=False
    )
    role: Mapped[str] = mapped_column(String(16), nullable=False)  # user / assistant
    content: Mapped[str] = mapped_column(Text, nullable=False, default="")
    image_blob_refs: Mapped[list[Any]] = mapped_column(JsonType, default=list)
    text_contexts: Mapped[list[Any]] = mapped_column(JsonType, default=list, server_default="[]")
    citations: Mapped[list[Any]] = mapped_column(JsonType, default=list)
    run_id: Mapped[str | None] = mapped_column(String(96))
    # 仅 assistant 使用：pending → streaming → complete | error | cancelled；user 消息固定 complete。
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="complete")
    in_progress: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


# ---------------------------------------------------------------- Skill 与能力


class SkillVersionRow(Base):
    __tablename__ = "skill_versions"
    __table_args__ = (
        UniqueConstraint(
            "name", "version", "content_hash", "scope", "owner_user_id", name="uq_skill_versions_identity"
        ),
        Index("ix_skill_versions_name_status", "name", "status"),
        Index(
            "uq_skill_active_scope",
            "name",
            "scope",
            "owner_user_id",
            unique=True,
            postgresql_where=text("status = 'active'"),
            sqlite_where=text("status = 'active'"),
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = _user_col()
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    version: Mapped[str] = mapped_column(String(32), nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    scope: Mapped[str] = mapped_column(String(16), nullable=False)  # builtin / system / user
    owner_user_id: Mapped[str] = mapped_column(
        String(64), nullable=False, default="", server_default=text("''")
    )
    source: Mapped[str] = mapped_column(String(16), nullable=False, default="manual")
    # discovered / validating / testing / staged / active / invalid / disabled
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    path: Mapped[str | None] = mapped_column(Text)
    manifest: Mapped[dict[str, Any]] = mapped_column(JsonType, default=dict)
    test_report: Mapped[dict[str, Any]] = mapped_column(JsonType, default=dict)
    errors: Mapped[list[Any]] = mapped_column(JsonType, default=list)
    warnings: Mapped[list[Any]] = mapped_column(JsonType, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    activated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class CapabilityIndexRow(Base):
    __tablename__ = "capability_index"
    __table_args__ = (Index("ix_capability_index_version_user", "registry_version", "user_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = _user_col()
    registry_version: Mapped[int] = mapped_column(Integer, nullable=False)
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    version: Mapped[str | None] = mapped_column(String(32))
    kind: Mapped[str] = mapped_column(String(16), nullable=False)  # skill / tool / toolkit
    scope: Mapped[str] = mapped_column(String(16), nullable=False)
    owner_user_id: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    toolkit: Mapped[str | None] = mapped_column(String(64))
    audiences: Mapped[list[Any]] = mapped_column(JsonType, default=list)
    l0_text: Mapped[str] = mapped_column(Text, nullable=False, default="")
    l1_text: Mapped[str | None] = mapped_column(Text)
    triggers: Mapped[dict[str, Any]] = mapped_column(JsonType, default=dict)
    invocation: Mapped[str] = mapped_column(String(16), nullable=False, default="tool_call")
    token_counts: Mapped[dict[str, Any]] = mapped_column(JsonType, default=dict)


class CapabilityDisclosureRow(Base):
    __tablename__ = "capability_disclosures"
    __table_args__ = (Index("ix_capability_disclosures_run", "run_id"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = _user_col()
    run_id: Mapped[str] = mapped_column(String(96), nullable=False)
    audience: Mapped[str] = mapped_column(String(32), nullable=False)
    disclosed: Mapped[list[Any]] = mapped_column(JsonType, default=list)
    used: Mapped[list[Any]] = mapped_column(JsonType, default=list)
    total_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    context: Mapped[dict[str, Any]] = mapped_column(JsonType, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


# ---------------------------------------------------------------- 会话内多 Agent 协作


class AgentSessionRow(Base):
    """一个大任务的持久化共享边界；不会跨 session 形成用户长期记忆。"""

    __tablename__ = "agent_sessions"
    __table_args__ = (
        Index("ix_agent_sessions_user_status", "user_id", "status"),
        Index("ix_agent_sessions_root_run", "root_run_id"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = _user_col()
    root_run_id: Mapped[str | None] = mapped_column(String(96))
    scope_id: Mapped[str | None] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active")
    goal: Mapped[dict[str, Any]] = mapped_column(JsonType, default=dict)
    config: Mapped[dict[str, Any]] = mapped_column(JsonType, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AgentTaskRow(Base):
    """会话内的一次分工；output_schema 在创建任务时冻结。"""

    __tablename__ = "agent_tasks"
    __table_args__ = (
        Index("ix_agent_tasks_session_status", "session_id", "status"),
        Index("ix_agent_tasks_parent", "parent_task_id"),
        Index("ix_agent_tasks_run", "run_id"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = _user_col()
    session_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("agent_sessions.id", ondelete="CASCADE"), nullable=False
    )
    parent_task_id: Mapped[str | None] = mapped_column(String(64))
    run_id: Mapped[str | None] = mapped_column(String(96))
    agent_name: Mapped[str] = mapped_column(String(128), nullable=False)
    task_type: Mapped[str] = mapped_column(String(64), nullable=False, default="general")
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    topics: Mapped[list[Any]] = mapped_column(JsonType, default=list)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="queued")
    input: Mapped[dict[str, Any]] = mapped_column(JsonType, default=dict)
    output_schema: Mapped[dict[str, Any]] = mapped_column(JsonType, default=dict)
    output_schema_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    # 不设数据库 FK，避免 task ↔ object 的建表循环；Service 在同一事务维护完整性。
    result_object_id: Mapped[str | None] = mapped_column(String(64))
    attempt: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    error: Mapped[dict[str, Any] | None] = mapped_column(JsonType)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class SessionObjectRow(Base):
    """会话内不可变的权威 JSON 对象；修正通过 supersedes_id 生成新版本。"""

    __tablename__ = "session_objects"
    __table_args__ = (
        Index("ix_session_objects_session_kind", "session_id", "kind"),
        Index("ix_session_objects_producer", "producer_task_id"),
        Index("ix_session_objects_schema", "session_id", "schema_name", "schema_version"),
        UniqueConstraint(
            "session_id",
            "producer_task_id",
            "payload_sha256",
            "kind",
            "schema_hash",
            name="uq_session_object_payload",
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = _user_col()
    session_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("agent_sessions.id", ondelete="CASCADE"), nullable=False
    )
    producer_task_id: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("agent_tasks.id", ondelete="SET NULL")
    )
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    schema_name: Mapped[str] = mapped_column(String(128), nullable=False)
    schema_version: Mapped[str] = mapped_column(String(32), nullable=False)
    schema_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    payload: Mapped[dict[str, Any] | None] = mapped_column(JsonType)
    blob_ref: Mapped[str | None] = mapped_column(String(64))
    payload_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    descriptor: Mapped[dict[str, Any]] = mapped_column(JsonType, default=dict)
    validation_status: Mapped[str] = mapped_column(String(32), nullable=False, default="validated")
    validation_errors: Mapped[list[Any]] = mapped_column(JsonType, default=list)
    supersedes_id: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("session_objects.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class SessionEventRow(Base):
    """追加式会话公告；只携带发现信息和 object 引用，不复制完整 payload。"""

    __tablename__ = "session_events"
    __table_args__ = (
        Index("ix_session_events_session_id", "session_id", "id"),
        Index("ix_session_events_recipient", "session_id", "recipient_task_id", "id"),
        UniqueConstraint("session_id", "idempotency_key", name="uq_session_event_idempotency"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = _user_col()
    session_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("agent_sessions.id", ondelete="CASCADE"), nullable=False
    )
    producer_task_id: Mapped[str | None] = mapped_column(String(64))
    event_type: Mapped[str] = mapped_column(String(32), nullable=False)
    topic: Mapped[str] = mapped_column(String(128), nullable=False, default="general")
    audience: Mapped[str] = mapped_column(String(16), nullable=False, default="all")
    recipient_task_id: Mapped[str | None] = mapped_column(String(64))
    object_id: Mapped[str | None] = mapped_column(String(64))
    envelope: Mapped[dict[str, Any]] = mapped_column(JsonType, default=dict)
    priority: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    idempotency_key: Mapped[str] = mapped_column(String(160), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class SessionCursorRow(Base):
    """每个 task/consumer 在共享公告流中的已读位置。"""

    __tablename__ = "session_cursors"

    session_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("agent_sessions.id", ondelete="CASCADE"), primary_key=True
    )
    consumer_id: Mapped[str] = mapped_column(String(96), primary_key=True)
    user_id: Mapped[str] = _user_col()
    last_event_id: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class JsonFileRow(Base):
    """Mutable head of a session-scoped logical file; content lives in immutable blobs."""

    __tablename__ = "json_files"
    __table_args__ = (
        UniqueConstraint("user_id", "session_id", "logical_key", name="uq_json_files_key"),
        Index("ix_json_files_session", "user_id", "session_id"),
    )
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = _user_col()
    session_id: Mapped[str] = mapped_column(String(64), ForeignKey("agent_sessions.id"), nullable=False)
    logical_key: Mapped[str] = mapped_column(String(256), nullable=False)
    writer_task_id: Mapped[str] = mapped_column(String(64), ForeignKey("agent_tasks.id"), nullable=False)
    editable_paths: Mapped[list[Any]] = mapped_column(JsonType, nullable=False)
    creation_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    head_version: Mapped[int] = mapped_column(Integer, nullable=False)
    head_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class JsonFileVersionRow(Base):
    """Append-only successful revisions, including no-op submissions and explicit resets."""

    __tablename__ = "json_file_versions"
    __table_args__ = (
        UniqueConstraint("file_id", "version", name="uq_json_file_version"),
        UniqueConstraint("file_id", "request_id", name="uq_json_file_request"),
        Index("ix_json_file_versions_session", "user_id", "session_id", "file_id"),
    )
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = _user_col()
    session_id: Mapped[str] = mapped_column(String(64), ForeignKey("agent_sessions.id"), nullable=False)
    file_id: Mapped[str] = mapped_column(String(64), ForeignKey("json_files.id"), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    parent_version: Mapped[int | None] = mapped_column(Integer)
    base_sha256: Mapped[str | None] = mapped_column(String(64))
    blob_ref: Mapped[str] = mapped_column(String(64), nullable=False)
    patch_blob_ref: Mapped[str] = mapped_column(String(64), nullable=False)
    byte_count: Mapped[int] = mapped_column(Integer, nullable=False)
    operation_count: Mapped[int] = mapped_column(Integer, nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    request_id: Mapped[str] = mapped_column(String(96), nullable=False)
    request_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    writer_task_id: Mapped[str] = mapped_column(String(64), nullable=False)
    run_id: Mapped[str | None] = mapped_column(String(96))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class FigureClassificationJobRow(Base):
    __tablename__ = "figure_classification_jobs"
    __table_args__ = (
        UniqueConstraint("user_id", "document_id", "request_id", name="uq_figure_classification_request"),
        Index("ix_figure_jobs_scope", "user_id", "document_id", "revision"),
    )
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = _user_col()
    document_id: Mapped[str] = mapped_column(String(64), ForeignKey("documents.id", ondelete="CASCADE"))
    generation: Mapped[int] = mapped_column(Integer)
    revision: Mapped[int] = mapped_column(Integer)
    layout_ref: Mapped[str] = mapped_column(String(64))
    source_hash: Mapped[str] = mapped_column(String(64))
    policy_hash: Mapped[str] = mapped_column(String(64))
    request_id: Mapped[str] = mapped_column(String(96))
    fingerprint: Mapped[str] = mapped_column(String(64))
    full_document: Mapped[bool] = mapped_column(Boolean)
    force: Mapped[bool] = mapped_column(Boolean)
    retry_of: Mapped[str | None] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(32), default="queued")
    error: Mapped[str | None] = mapped_column(Text)
    policy: Mapped[dict[str, Any]] = mapped_column(JsonType)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class FigureClassificationResultRow(Base):
    __tablename__ = "figure_classification_results"
    __table_args__ = (Index("ix_figure_results_cache", "user_id", "document_id", "input_signature"),)
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = _user_col()
    document_id: Mapped[str] = mapped_column(String(64), ForeignKey("documents.id", ondelete="CASCADE"))
    input_signature: Mapped[str] = mapped_column(String(64))
    payload: Mapped[dict[str, Any]] = mapped_column(JsonType)
    payload_hash: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class FigureClassificationItemRow(Base):
    __tablename__ = "figure_classification_items"
    __table_args__ = (
        UniqueConstraint("job_id", "block_ref", name="uq_figure_classification_block"),
        Index("ix_figure_items_work", "status", "lease_until"),
    )
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = _user_col()
    document_id: Mapped[str] = mapped_column(String(64), ForeignKey("documents.id", ondelete="CASCADE"))
    job_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("figure_classification_jobs.id", ondelete="CASCADE")
    )
    position: Mapped[int] = mapped_column(Integer)
    block_ref: Mapped[str] = mapped_column(String(32))
    source: Mapped[dict[str, Any]] = mapped_column(JsonType)
    input_signature: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(32), default="pending")
    attempt: Mapped[int] = mapped_column(Integer, default=0)
    lease_token: Mapped[str | None] = mapped_column(String(64))
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    result_id: Mapped[str | None] = mapped_column(String(64), ForeignKey("figure_classification_results.id"))
    cached: Mapped[bool] = mapped_column(Boolean, default=False)
    error: Mapped[str | None] = mapped_column(Text)


class RouteExtractionRow(Base):
    """Host-owned single-figure controller state; model JSON is stored separately."""

    __tablename__ = "route_extractions"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = _user_col()
    session_id: Mapped[str] = mapped_column(String(64), ForeignKey("agent_sessions.id", ondelete="CASCADE"))
    task_id: Mapped[str] = mapped_column(String(64), ForeignKey("agent_tasks.id", ondelete="CASCADE"))
    owner_run_id: Mapped[str] = mapped_column(String(96))
    revision: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    state: Mapped[dict[str, Any]] = mapped_column(JsonType, default=dict)
