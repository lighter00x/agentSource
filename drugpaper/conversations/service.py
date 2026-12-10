"""用户可见会话管理层：任务（workspace）、会话（conversation）、消息（message）。

这是宿主的业务层，不是框架协作层（``agent_sessions`` / ``agent_tasks``）：
- ``workspace`` = 一份文档 + 若干会话（初版一任务一文档）；
- ``conversation`` = 一个多轮对话，``id`` 同时作为 LangGraph 的 ``thread_id``；
- ``message`` = 前端展示用消息，与 checkpoint 分离（运行态 vs 展示态）。

规则：
- 普通会话 ``workspace_id`` 为空；上传文档后「升级」为任务下会话（回填 workspace_id）。
- 同一用户同一文档只建一个任务（``workspaces`` 唯一约束），重复上传返回已有任务。
- 同会话同时最多一条进行中的 assistant 消息（``messages`` 部分唯一索引兜底）。
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from datetime import timedelta
from typing import Any

from sqlalchemy import and_, case, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from drugpaper.domain.ids import new_id
from drugpaper.persistence.db import Database
from drugpaper.persistence.models import (
    ConversationRow,
    DocumentRow,
    MessageRow,
    WorkspaceRow,
    utcnow,
)

STATUS_PENDING = "pending"
STATUS_COMPLETE = "complete"
STATUS_ERROR = "error"
STATUS_CANCELLED = "cancelled"

logger = logging.getLogger(__name__)


class ConversationError(Exception):
    def __init__(self, code: str, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.status = status


def _title_from_text(text: str, limit: int = 30) -> str:
    text = " ".join(text.split())
    return text[:limit] + ("…" if len(text) > limit else "")


def workspace_dict(
    row: WorkspaceRow, *, document: DocumentRow | None = None, conversation_count: int = 0
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": row.id,
        "document_id": row.document_id,
        "title": row.title,
        "conversation_count": conversation_count,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }
    if document is not None:
        out["document"] = {
            "id": document.id,
            "filename": document.filename,
            "status": document.status,
            "index_status": document.index_status,
            "index_error": document.index_error,
            "parse_error": document.parse_error,
            "page_count": document.page_count,
            "molecular_status": document.molecular_status,
            "molecular_error": document.molecular_error,
        }
    return out


def conversation_dict(row: ConversationRow) -> dict[str, Any]:
    return {
        "id": row.id,
        "workspace_id": row.workspace_id,
        "title": row.title,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


def message_dict(row: MessageRow) -> dict[str, Any]:
    return {
        "id": row.id,
        "role": row.role,
        "content": row.content,
        "image_blob_refs": row.image_blob_refs,
        "text_contexts": row.text_contexts,
        "citations": row.citations,
        "run_id": row.run_id,
        "status": row.status,
        "error": row.error,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


class ConversationService:
    def __init__(
        self,
        db: Database,
        *,
        delete_thread: Callable[[str], Awaitable[None]] | None = None,
        delete_document: Callable[..., Awaitable[int]] | None = None,
    ) -> None:
        """``delete_thread`` 删 LangGraph checkpoint（按 thread_id）；``delete_document`` 删文档及其 blob。
        两者由 ``Services`` 注入；未注入时只删数据库行（单测 / 无 checkpointer 场景）。
        """
        self.db = db
        self._delete_thread = delete_thread
        self._delete_document = delete_document

    async def _purge_thread(self, conversation_id: str) -> None:
        if self._delete_thread is None:
            return
        try:
            await self._delete_thread(conversation_id)
        except Exception:  # noqa: BLE001 - checkpoint 是派生数据，删不掉不阻断
            logger.warning("删除 checkpoint 失败：%s", conversation_id, exc_info=True)

    # -------------------------------------------------------------- 内部

    @staticmethod
    async def _workspace(s: AsyncSession, workspace_id: str, user_id: str) -> WorkspaceRow:
        row = (
            (
                await s.execute(
                    select(WorkspaceRow).where(
                        WorkspaceRow.id == workspace_id, WorkspaceRow.user_id == user_id
                    )
                )
            )
            .scalars()
            .first()
        )
        if row is None:
            raise ConversationError("NOT_FOUND", f"任务不存在：{workspace_id}", status=404)
        return row

    @staticmethod
    async def _conversation(s: AsyncSession, conversation_id: str, user_id: str) -> ConversationRow:
        row = (
            (
                await s.execute(
                    select(ConversationRow).where(
                        ConversationRow.id == conversation_id, ConversationRow.user_id == user_id
                    )
                )
            )
            .scalars()
            .first()
        )
        if row is None:
            raise ConversationError("NOT_FOUND", f"会话不存在：{conversation_id}", status=404)
        return row

    @staticmethod
    async def _document(s: AsyncSession, document_id: str, user_id: str) -> DocumentRow:
        row = (
            (
                await s.execute(
                    select(DocumentRow).where(DocumentRow.id == document_id, DocumentRow.user_id == user_id)
                )
            )
            .scalars()
            .first()
        )
        if row is None:
            raise ConversationError("NOT_FOUND", f"文档不存在：{document_id}", status=404)
        return row

    # -------------------------------------------------------------- 任务

    async def create_workspace(
        self,
        *,
        document_id: str,
        conversation_id: str | None,
        user_id: str,
    ) -> tuple[WorkspaceRow, bool]:
        """上传文档后升级：创建（或复用）任务，并回填指定会话的 workspace_id。

        返回 (workspace, created)。同一用户同一文档只建一个任务；conversation_id 给定时，
        该会话从普通会话「升级」为任务下会话，原对话历史保留。
        """
        async with self.db.session(user_id) as s:
            document = await self._document(s, document_id, user_id)
            # 会话已绑定任务时，升级目标必须一致：一个会话只属于一个任务，升级不可静默改写归属。
            if conversation_id is not None:
                bound = await self._conversation(s, conversation_id, user_id)
                existing = (
                    (
                        await s.execute(
                            select(WorkspaceRow).where(
                                WorkspaceRow.user_id == user_id, WorkspaceRow.document_id == document_id
                            )
                        )
                    )
                    .scalars()
                    .first()
                )
                if bound.workspace_id is not None:
                    if existing is not None and bound.workspace_id != existing.id:
                        raise ConversationError(
                            "ALREADY_BOUND",
                            f"会话 {conversation_id} 已属于任务 {bound.workspace_id}",
                            status=409,
                        )
                    if existing is None:
                        raise ConversationError(
                            "ALREADY_BOUND",
                            f"会话 {conversation_id} 已属于任务 {bound.workspace_id}",
                            status=409,
                        )
                    return existing, False
                # 会话尚未绑定：走升级路径
                if existing is not None:
                    bound.workspace_id = existing.id
                    bound.updated_at = utcnow()
                    return existing, False
                title = (
                    document.filename.rsplit(".", 1)[0][:255]
                    if "." in document.filename
                    else document.filename[:255]
                )
                workspace = WorkspaceRow(
                    id=new_id("ws"),
                    user_id=user_id,
                    document_id=document_id,
                    title=title or "未命名任务",
                )
                s.add(workspace)
                await s.flush()
                bound.workspace_id = workspace.id
                bound.updated_at = utcnow()
                return workspace, True

            # 未给会话：仅按文档幂等创建/复用任务
            existing = (
                (
                    await s.execute(
                        select(WorkspaceRow).where(
                            WorkspaceRow.user_id == user_id, WorkspaceRow.document_id == document_id
                        )
                    )
                )
                .scalars()
                .first()
            )
            if existing is not None:
                return existing, False

            title = (
                document.filename.rsplit(".", 1)[0][:255]
                if "." in document.filename
                else document.filename[:255]
            )
            workspace = WorkspaceRow(
                id=new_id("ws"),
                user_id=user_id,
                document_id=document_id,
                title=title or "未命名任务",
            )
            s.add(workspace)
            await s.flush()
            return workspace, True

    async def list_workspaces(self, *, user_id: str) -> list[dict[str, Any]]:
        async with self.db.session(user_id) as s:
            rows = (
                (
                    await s.execute(
                        select(WorkspaceRow)
                        .where(WorkspaceRow.user_id == user_id)
                        .order_by(WorkspaceRow.created_at.desc())
                    )
                )
                .scalars()
                .all()
            )
            out: list[dict[str, Any]] = []
            for row in rows:
                count = (
                    (
                        await s.execute(
                            select(ConversationRow.id).where(
                                ConversationRow.workspace_id == row.id, ConversationRow.user_id == user_id
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
                document = await self._document(s, row.document_id, user_id)
                out.append(workspace_dict(row, document=document, conversation_count=len(count)))
            return out

    async def get_workspace(self, workspace_id: str, *, user_id: str) -> dict[str, Any]:
        async with self.db.session(user_id) as s:
            row = await self._workspace(s, workspace_id, user_id)
            document = await self._document(s, row.document_id, user_id)
            convs = (
                (
                    await s.execute(
                        select(ConversationRow)
                        .where(ConversationRow.workspace_id == row.id, ConversationRow.user_id == user_id)
                        .order_by(ConversationRow.updated_at.desc())
                    )
                )
                .scalars()
                .all()
            )
            return {
                **workspace_dict(row, document=document, conversation_count=len(convs)),
                "conversations": [conversation_dict(c) for c in convs],
            }

    async def rename_workspace(self, workspace_id: str, title: str, *, user_id: str) -> dict[str, Any]:
        title = title.strip()[:255]
        async with self.db.session(user_id) as s:
            row = await self._workspace(s, workspace_id, user_id)
            row.title = title or row.title
            row.updated_at = utcnow()
            return workspace_dict(row)

    async def delete_workspace(self, workspace_id: str, *, user_id: str) -> None:
        """级联删除：会话（含 checkpoint、消息）、文档（含 blob 与目录视图）、任务行。

        顺序：收集会话 ID 与文档 ID → 删 checkpoint → 删任务行（FK 级联删会话与消息）
        → 删文档派生数据（blob、目录视图、documents 行）。
        文档必须最后删：``workspaces.document_id`` 对 ``documents.id`` 有 ``ON DELETE CASCADE``，
        先删文档会顺带删掉任务行，再按 ID 删任务就会 404。
        """
        async with self.db.session(user_id) as s:
            row = await self._workspace(s, workspace_id, user_id)
            conv_ids = [
                str(c)
                for c in (
                    await s.execute(
                        select(ConversationRow.id).where(
                            ConversationRow.workspace_id == row.id, ConversationRow.user_id == user_id
                        )
                    )
                )
                .scalars()
                .all()
            ]
            document_id = row.document_id
            await s.delete(row)
        for cid in conv_ids:
            await self._purge_thread(cid)
        if self._delete_document is not None:
            await self._delete_document(document_id, user_id=user_id)

    # -------------------------------------------------------------- 会话

    async def create_conversation(
        self,
        *,
        workspace_id: str | None,
        user_id: str,
        title: str | None = None,
    ) -> ConversationRow:
        async with self.db.session(user_id) as s:
            if workspace_id is not None:
                await self._workspace(s, workspace_id, user_id)
            conv = ConversationRow(
                id=new_id("conv"),
                user_id=user_id,
                workspace_id=workspace_id,
                title=(title or "").strip()[:255] or "新会话",
            )
            s.add(conv)
            await s.flush()
            return conv

    async def get_conversation(self, conversation_id: str, *, user_id: str) -> ConversationRow:
        async with self.db.session(user_id) as s:
            return await self._conversation(s, conversation_id, user_id)

    async def rename_conversation(self, conversation_id: str, title: str, *, user_id: str) -> ConversationRow:
        title = title.strip()[:255]
        async with self.db.session(user_id) as s:
            row = await self._conversation(s, conversation_id, user_id)
            row.title = title or row.title
            row.updated_at = utcnow()
            return row

    async def delete_conversation(self, conversation_id: str, *, user_id: str) -> None:
        """删会话及其消息（FK 级联）与 LangGraph checkpoint。不动所属任务与文档。"""
        async with self.db.session(user_id) as s:
            row = await self._conversation(s, conversation_id, user_id)
            await s.delete(row)
        await self._purge_thread(conversation_id)

    async def conversation_scope_id(self, conversation_id: str, *, user_id: str) -> str | None:
        """会话绑定的文档 ID（=scope_id）。普通会话返回 None。

        文档检索等业务工具只在 scope_id 非空时开放；框架不解释该值的业务语义。
        """
        async with self.db.session(user_id) as s:
            conv = await self._conversation(s, conversation_id, user_id)
            if conv.workspace_id is None:
                return None
            ws = await self._workspace(s, conv.workspace_id, user_id)
            return ws.document_id

    # -------------------------------------------------------------- 消息

    async def list_conversations(self, *, user_id: str, limit: int = 200) -> list[ConversationRow]:
        """当前用户全部会话，按 updated_at 降序。前端自行按 workspace_id 分组。"""
        async with self.db.session(user_id) as s:
            rows = (
                (
                    await s.execute(
                        select(ConversationRow)
                        .where(ConversationRow.user_id == user_id)
                        .order_by(ConversationRow.updated_at.desc())
                        .limit(max(1, min(limit, 500)))
                    )
                )
                .scalars()
                .all()
            )
            return list(rows)

    async def list_messages(
        self, conversation_id: str, *, user_id: str, before: str | None = None, limit: int = 50
    ) -> list[MessageRow]:
        """返回**最新** limit 条消息，按时间升序返回（旧→新）。

        ``before`` 为向上翻页游标：取该消息之前的最近 limit 条。
        消息顺序以 created_at、role、id 组成的稳定键为准，不依赖 ULID 随机位。
        """
        limit = max(1, min(limit, 200))
        async with self.db.session(user_id) as s:
            await self._conversation(s, conversation_id, user_id)
            role_order = case((MessageRow.role == "user", 0), else_=1)
            stmt = (
                select(MessageRow)
                .where(MessageRow.conversation_id == conversation_id, MessageRow.user_id == user_id)
                .order_by(MessageRow.created_at.desc(), role_order.desc(), MessageRow.id.desc())
            )
            if before is not None:
                cursor = (
                    await s.execute(
                        select(MessageRow).where(
                            MessageRow.id == before,
                            MessageRow.conversation_id == conversation_id,
                            MessageRow.user_id == user_id,
                        )
                    )
                ).scalar_one_or_none()
                if cursor is None:
                    raise ConversationError("INVALID_MESSAGE_CURSOR", "消息分页游标无效", status=400)
                cursor_role_order = 0 if cursor.role == "user" else 1
                stmt = stmt.where(
                    or_(
                        MessageRow.created_at < cursor.created_at,
                        and_(
                            MessageRow.created_at == cursor.created_at,
                            role_order < cursor_role_order,
                        ),
                        and_(
                            MessageRow.created_at == cursor.created_at,
                            role_order == cursor_role_order,
                            MessageRow.id < cursor.id,
                        ),
                    )
                )
            rows = list((await s.execute(stmt.limit(limit))).scalars().all())
            rows.reverse()  # 数据库倒序取窗口，响应恢复为旧→新。
            return rows

    async def begin_turn(
        self,
        conversation_id: str,
        content: str,
        *,
        user_id: str,
        image_blob_refs: list[str] | None = None,
        text_contexts: list[dict[str, Any]] | None = None,
    ) -> tuple[MessageRow, MessageRow]:
        """落库 user 消息与 assistant 占位消息（status=pending，in_progress=True）。

        用部分唯一索引（conversation_id 上 in_progress 唯一）做数据库级互斥：
        同会话已有进行中的消息时抛出 409，不依赖进程内锁。
        """
        async with self.db.session(user_id) as s:
            conv = await self._conversation(s, conversation_id, user_id)
            user_created_at = utcnow()
            user_msg = MessageRow(
                id=new_id("msg"),
                user_id=user_id,
                conversation_id=conversation_id,
                role="user",
                content=content,
                image_blob_refs=list(image_blob_refs or []),
                text_contexts=list(text_contexts or []),
                status=STATUS_COMPLETE,
                created_at=user_created_at,
            )
            assistant_msg = MessageRow(
                id=new_id("msg"),
                user_id=user_id,
                conversation_id=conversation_id,
                role="assistant",
                content="",
                status=STATUS_PENDING,
                in_progress=True,
                created_at=user_created_at + timedelta(microseconds=1),
            )
            s.add(user_msg)
            s.add(assistant_msg)
            # 更新会话标题与时间（首条用户消息前 30 字）
            if not conv.title or conv.title == "新会话":
                conv.title = _title_from_text(content)
            conv.updated_at = utcnow()
            try:
                await s.flush()
            except IntegrityError as exc:
                raise ConversationError(
                    "RUN_IN_PROGRESS",
                    "该会话已有正在进行的回复，请等待完成或先取消",
                    status=409,
                ) from exc
            return user_msg, assistant_msg

    async def finish_turn(
        self,
        conversation_id: str,
        assistant_message_id: str,
        *,
        user_id: str,
        content: str,
        citations: list[Any] | None = None,
        run_id: str | None = None,
        error: str | None = None,
        cancelled: bool = False,
    ) -> MessageRow:
        async with self.db.session(user_id) as s:
            row = (
                (
                    await s.execute(
                        select(MessageRow).where(
                            MessageRow.id == assistant_message_id,
                            MessageRow.conversation_id == conversation_id,
                            MessageRow.user_id == user_id,
                        )
                    )
                )
                .scalars()
                .first()
            )
            if row is None:
                raise ConversationError("NOT_FOUND", f"消息不存在：{assistant_message_id}", status=404)
            row.content = content
            row.citations = list(citations or [])
            row.run_id = run_id
            if cancelled:
                row.status = STATUS_CANCELLED
                row.error = error
            elif error is not None:
                row.status = STATUS_ERROR
                row.error = error
            else:
                row.status = STATUS_COMPLETE
                row.error = None
            row.in_progress = False
            return row

    async def cancel_turn(self, conversation_id: str, *, user_id: str) -> bool:
        """把该会话进行中的 assistant 消息直接置 cancelled。

        进程内没有运行任务时（重启后悬挂 / 非流式运行）的数据库层兜底。
        """
        async with self.db.session(user_id) as s:
            await self._conversation(s, conversation_id, user_id)
            row = (
                (
                    await s.execute(
                        select(MessageRow).where(
                            MessageRow.conversation_id == conversation_id,
                            MessageRow.user_id == user_id,
                            MessageRow.in_progress.is_(True),
                        )
                    )
                )
                .scalars()
                .first()
            )
            if row is None:
                return False
            row.status = STATUS_CANCELLED
            row.error = "用户取消"
            row.in_progress = False
            return True

    async def mark_stale_turns_cancelled(self) -> None:
        """进程重启后把停留在 pending 的 assistant 消息标为 cancelled（不再挂在进行中）。

        这是运维操作而不是用户查询：不加 ``user_id`` 过滤，所有用户的悬挂消息一次清完。
        ``Database.session()`` 的 ``user_id`` 参数只影响 PostgreSQL 的 RLS 变量，不影响查询范围。
        """
        async with self.db.session() as s:
            rows = (
                (
                    await s.execute(
                        select(MessageRow).where(
                            MessageRow.role == "assistant",
                            MessageRow.in_progress.is_(True),
                        )
                    )
                )
                .scalars()
                .all()
            )
            for row in rows:
                row.status = STATUS_CANCELLED
                row.error = "服务重启，运行中断"
                row.in_progress = False


__all__ = [
    "ConversationError",
    "ConversationService",
    "STATUS_CANCELLED",
    "STATUS_COMPLETE",
    "STATUS_ERROR",
    "STATUS_PENDING",
    "conversation_dict",
    "message_dict",
    "workspace_dict",
]
