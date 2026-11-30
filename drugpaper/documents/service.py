"""文档服务：PDF 上传登记、按内容去重、触发并跟踪 MinerU 解析。

解析是耗时操作（分钟级），在进程内后台任务中执行；状态持久化在 ``documents`` 表，
HTTP 请求只负责触发和查询。进程重启后处于 ``parsing`` 的记录可由前端重新触发。
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select

from drugpaper.domain.ids import new_id
from drugpaper.gateway.base import ToolCall
from drugpaper.persistence.db import Database
from drugpaper.persistence.models import DocumentRow
from drugpaper.storage.base import BlobStore, sha256_hex, sniff_content_type
from drugpaper.storage.documents import DocumentStore
from drugpaper.tools.protocol import ToolContext, ToolResult
from drugpaper.tools.registry import ToolRegistry

logger = logging.getLogger(__name__)

STATUS_UPLOADED = "uploaded"
STATUS_PARSING = "parsing"
STATUS_PARSED = "parsed"
STATUS_FAILED = "failed"

MAX_PDF_BYTES = 200 * 1024 * 1024
PARSE_TOOL = "mineru_parse"


def utcnow() -> datetime:
    return datetime.now(UTC)


class DocumentError(Exception):
    def __init__(self, code: str, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.status = status


def validate_pdf(data: bytes) -> None:
    if not data:
        raise DocumentError("EMPTY_BODY", "上传内容为空")
    if len(data) > MAX_PDF_BYTES:
        raise DocumentError("PAYLOAD_TOO_LARGE", f"PDF 超过 {MAX_PDF_BYTES} 字节上限", status=413)
    if sniff_content_type(data) != "application/pdf":
        raise DocumentError("UNSUPPORTED_TYPE", "只接受 PDF 文件", status=415)


def to_dict(row: DocumentRow, *, include_result: bool = False) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": row.id,
        "filename": row.filename,
        "sha256": row.sha256,
        "bytes": row.bytes,
        "page_count": row.page_count,
        "status": row.status,
        "parse_task_id": row.parse_task_id,
        "parse_error": row.parse_error,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
        "parsed_at": row.parsed_at.isoformat() if row.parsed_at else None,
    }
    if include_result:
        out["parse_result"] = row.parse_result
    return out


class DocumentService:
    def __init__(
        self,
        db: Database,
        blobs_for: Callable[[str], BlobStore],
        tools_for: Callable[[], Awaitable[ToolRegistry]],
        documents_for: Callable[[str], DocumentStore | None] | None = None,
    ) -> None:
        self.db = db
        self.blobs_for = blobs_for
        self.tools_for = tools_for
        self.documents_for = documents_for
        # 进程内：防止同一文档重复启动；不是调度器，不做跨进程协调
        self._running: set[str] = set()
        self._tasks: set[asyncio.Task[None]] = set()

    # -------------------------------------------------------------- 查询

    async def get(self, document_id: str, *, user_id: str) -> DocumentRow:
        async with self.db.session(user_id) as s:
            row = await s.get(DocumentRow, document_id)
            if row is None or row.user_id != user_id:
                raise DocumentError("NOT_FOUND", f"文档不存在：{document_id}", status=404)
            return row

    async def list(self, *, user_id: str, limit: int = 50, offset: int = 0) -> list[DocumentRow]:
        async with self.db.session(user_id) as s:
            rows = await s.execute(
                select(DocumentRow)
                .where(DocumentRow.user_id == user_id)
                .order_by(DocumentRow.created_at.desc())
                .offset(offset)
                .limit(limit)
            )
            return list(rows.scalars().all())

    # -------------------------------------------------------------- 删除

    async def delete(self, document_id: str, *, user_id: str) -> int:
        """删除文档及其全部派生数据：blob（PDF + 产物）、目录视图、``documents`` 记录。

        blob 是内容寻址的，可能被其他文档共享；只删**没有其他记录引用**的 blob。
        返回删除的 blob 数。文档不存在抛 404。
        """
        async with self.db.session(user_id) as s:
            row = await s.get(DocumentRow, document_id)
            if row is None or row.user_id != user_id:
                raise DocumentError("NOT_FOUND", f"文档不存在：{document_id}", status=404)
            refs = {row.pdf_blob_ref}
            for rec in (row.parse_result or {}).get("files", []) if row.parse_result else []:
                if isinstance(rec, dict) and isinstance(rec.get("blob_ref"), str):
                    refs.add(rec["blob_ref"])
            doc_id_prefix = row.sha256[:16]
            # 其他文档记录（任何用户）引用了哪些 blob：这些不能删
            others = (
                (await s.execute(select(DocumentRow).where(DocumentRow.id != document_id))).scalars().all()
            )
            shared = set()
            for o in others:
                shared.add(o.pdf_blob_ref)
                for rec in (o.parse_result or {}).get("files", []) if o.parse_result else []:
                    if isinstance(rec, dict) and isinstance(rec.get("blob_ref"), str):
                        shared.add(rec["blob_ref"])
            await s.delete(row)

        to_delete = sorted(refs - shared)
        blobs = self.blobs_for(user_id)
        removed = 0
        for ref in to_delete:
            try:
                removed += 1 if await blobs.delete(ref) else 0
            except Exception:  # noqa: BLE001 - 记录已删，blob 删不掉只记日志
                logger.warning("删除 blob 失败：%s", ref, exc_info=True)
        if self.documents_for is not None:
            docs = self.documents_for(user_id)
            if docs is not None:
                try:
                    await docs.delete_doc(doc_id_prefix)
                except Exception:  # noqa: BLE001 - 目录是视图
                    logger.warning("删除目录视图失败：%s", doc_id_prefix, exc_info=True)
        return removed

    # -------------------------------------------------------------- 上传

    async def upload(self, data: bytes, filename: str, *, user_id: str) -> tuple[DocumentRow, bool]:
        """登记一份 PDF。同一用户同一内容已存在时返回已有记录（created=False）。"""
        validate_pdf(data)
        filename = (filename or "document.pdf").strip()[:255] or "document.pdf"
        sha = sha256_hex(data)
        async with self.db.session(user_id) as s:
            existing = (
                (
                    await s.execute(
                        select(DocumentRow).where(DocumentRow.user_id == user_id, DocumentRow.sha256 == sha)
                    )
                )
                .scalars()
                .first()
            )
            if existing is not None:
                return existing, False
            blob_ref = await self.blobs_for(user_id).put(data, "application/pdf")
            row = DocumentRow(
                id=new_id("doc"),
                user_id=user_id,
                filename=filename,
                pdf_blob_ref=blob_ref,
                sha256=sha,
                bytes=len(data),
                status=STATUS_UPLOADED,
            )
            s.add(row)
            return row, True

    # -------------------------------------------------------------- 解析

    async def start_parse(self, document_id: str, *, user_id: str) -> DocumentRow:
        """触发后台解析；已在解析中则 409。"""
        row = await self.get(document_id, user_id=user_id)
        if row.status == STATUS_PARSING or document_id in self._running:
            raise DocumentError("ALREADY_PARSING", "该文档正在解析中", status=409)
        async with self.db.session(user_id) as s:
            current = await s.get(DocumentRow, document_id)
            if current is None:
                raise DocumentError("NOT_FOUND", "文档不存在", status=404)
            current.status = STATUS_PARSING
            current.parse_error = None
            current.parse_result = None
            current.parse_started_at = utcnow()
        self._spawn(user_id, document_id, row.pdf_blob_ref, row.filename)
        return await self.get(document_id, user_id=user_id)

    def _spawn(self, user_id: str, document_id: str, pdf_blob_ref: str, filename: str) -> None:
        self._running.add(document_id)
        task = asyncio.create_task(self._run_parse(user_id, document_id, pdf_blob_ref, filename))
        self._tasks.add(task)
        task.add_done_callback(self._done)

    def _done(self, task: asyncio.Task[None]) -> None:
        self._tasks.discard(task)
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            logger.error("文档解析后台任务异常退出：%s", exc)

    async def wait_idle(self) -> None:
        """等待所有后台解析任务结束；用于测试和进程关闭。"""
        if self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)

    async def _run_parse(self, user_id: str, document_id: str, pdf_blob_ref: str, filename: str) -> None:
        try:
            tools = await self.tools_for()
            if PARSE_TOOL not in tools:
                raise RuntimeError(f"{PARSE_TOOL} 工具未注册（检查 MINERU_URL）")
            result = await tools.invoke(
                ToolContext(
                    run_id=new_id("docparse"), trace_id=document_id, user_id=user_id, scope_id=document_id
                ),
                ToolCall(
                    id=new_id("call"),
                    name=PARSE_TOOL,
                    arguments={"pdf_blob_ref": pdf_blob_ref, "filename": filename},
                ),
                allowed={PARSE_TOOL},
                truncate=False,
            )
            await self._finish(user_id, document_id, result)
        except Exception as exc:  # noqa: BLE001 - 后台任务异常必须落到状态里
            await self._fail(user_id, document_id, f"{type(exc).__name__}: {exc}")
        finally:
            self._running.discard(document_id)

    async def _finish(self, user_id: str, document_id: str, result: ToolResult) -> None:
        async with self.db.session(user_id) as s:
            row = await s.get(DocumentRow, document_id)
            if row is None:
                return
            if result.ok and result.data is not None:
                row.status = STATUS_PARSED
                row.parse_result = result.data
                row.parse_task_id = result.data.get("task_id")
                row.parsed_at = utcnow()
            else:
                row.status = STATUS_FAILED
                row.parse_error = result.error or "解析失败（未返回错误信息）"

    async def _fail(self, user_id: str, document_id: str, message: str) -> None:
        logger.error("文档 %s 解析失败：%s", document_id, message)
        try:
            async with self.db.session(user_id) as s:
                row = await s.get(DocumentRow, document_id)
                if row is not None:
                    row.status = STATUS_FAILED
                    row.parse_error = message[:2000]
        except Exception:  # noqa: BLE001 - 状态写入也失败时只能记日志
            logger.exception("写入文档 %s 的失败状态时出错", document_id)


__all__ = [
    "DocumentError",
    "DocumentService",
    "PARSE_TOOL",
    "STATUS_FAILED",
    "STATUS_PARSED",
    "STATUS_PARSING",
    "STATUS_UPLOADED",
    "to_dict",
    "validate_pdf",
]
