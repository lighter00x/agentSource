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

import orjson
from sqlalchemy import or_, select, update

from drugpaper.domain.ids import new_id
from drugpaper.gateway.base import ToolCall
from drugpaper.persistence.db import Database
from drugpaper.persistence.models import (
    DocumentRow,
    FigureClassificationJobRow,
    FigureClassificationResultRow,
    JsonFileVersionRow,
)
from drugpaper.storage.base import BlobStore, sha256_hex, sniff_content_type
from drugpaper.storage.documents import DocumentStore
from drugpaper.tools.protocol import ToolContext, ToolResult
from drugpaper.tools.registry import ToolRegistry

logger = logging.getLogger(__name__)

STATUS_UPLOADED = "uploaded"
STATUS_PARSING = "parsing"
STATUS_PARSED = "parsed"
STATUS_FAILED = "failed"

# 分子流水线状态（documents.molecular_status 列）
MOL_STATUS_NONE = "none"

MAX_PDF_BYTES = 200 * 1024 * 1024
PARSE_TOOL = "mineru_parse"

# 查看器图片资产目录前缀：merged_images/（成图，merged.md 引用）与 images/（中间过程文件，
# 被 img_path 停留在该目录的块引用）。两个目录文件名零交集，必须同时收集，两种 img_path 才都能解析。
VIEWER_ASSET_PREFIXES = ("images/", "merged_images/")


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


def molecular_blob_refs(result: dict[str, Any] | None) -> list[str]:
    """从 ``molecular_result`` 树提取 blob 引用（裁剪子图 ``crop_blob_ref``）。

    供文档删除时补齐 refs 计算（与 ``parse_result.files[]`` 同遍历方式）；防御式解析：
    非 dict / 缺键条目跳过，不因树损坏抛错。图表本身的 blob 已在 ``parse_result`` 内。
    """
    refs: list[str] = []
    if not isinstance(result, dict):
        return refs
    figures = result.get("figures")
    if not isinstance(figures, list):
        return refs
    for fig in figures:
        if not isinstance(fig, dict):
            continue
        molecules = fig.get("molecules")
        if not isinstance(molecules, list):
            continue
        for mol in molecules:
            if isinstance(mol, dict) and isinstance(mol.get("crop_blob_ref"), str):
                refs.append(mol["crop_blob_ref"])
    return refs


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
        "molecular_status": row.molecular_status,
        "molecular_error": row.molecular_error,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
        "parsed_at": row.parsed_at.isoformat() if row.parsed_at else None,
    }
    if include_result:
        out["parse_result"] = row.parse_result
    return out


def _find_by_suffix(files: list[object], suffix: str) -> dict[str, Any] | None:
    """按后缀取首个产物条目。MinerU 单文件任务当前各只有一个；出现多个时需先更新约定。"""
    for entry in files:
        if not isinstance(entry, dict):
            continue
        path = entry.get("path")
        if isinstance(path, str) and path.endswith(suffix):
            return entry
    return None


def _viewer_file(entry: dict[str, Any] | None) -> dict[str, Any] | None:
    """产物条目 → 查看器文件对象；条目缺失或缺 blob_ref 时视为不可用（None）。"""
    if entry is None:
        return None
    blob_ref = entry.get("blob_ref")
    if not isinstance(blob_ref, str):
        return None
    return {
        "blob_ref": blob_ref,
        "url": f"/api/v1/blobs/{blob_ref}",
        "bytes": entry.get("bytes"),
        "content_type": entry.get("content_type"),
    }


class DocumentService:
    def __init__(
        self,
        db: Database,
        blobs_for: Callable[[str], BlobStore],
        tools_for: Callable[[], Awaitable[ToolRegistry]],
        documents_for: Callable[[str], DocumentStore | None] | None = None,
        on_parsed: Callable[[str, str], Awaitable[None]] | None = None,
    ) -> None:
        self.db = db
        self.blobs_for = blobs_for
        self.tools_for = tools_for
        self.documents_for = documents_for
        # 解析成功后回调（Services 层注入 molecular 触发，避免 service 间循环依赖）
        self.on_parsed = on_parsed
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

    # -------------------------------------------------------------- 查看器

    async def viewer_manifest(self, document_id: str, *, user_id: str) -> dict[str, Any]:
        """查看器清单：渲染 PDF（merged/origin）、点击提取数据源（layout.json）与图片资产映射。

        纯内存组装：从 ``parse_result.files[]`` 按后缀 / 前缀筛选并转为 blob 引用，
        不读取文件字节（前端经 ``GET /blobs/{ref}`` 按用户隔离下载）。响应不含
        ``local_path`` / ``doc_out`` 等存储布局信息。
        """
        row = await self.get(document_id, user_id=user_id)  # 404 语义复用
        if row.status != STATUS_PARSED:
            message = "文档尚未解析完成，暂不能打开查看器"
            if row.status == STATUS_FAILED:
                message = f"文档解析失败：{(row.parse_error or '未知错误')[:300]}"
            raise DocumentError("NOT_PARSED", message, status=409)
        files = (row.parse_result or {}).get("files", [])
        if not isinstance(files, list):
            files = []
        merged = _viewer_file(_find_by_suffix(files, "_merged.pdf"))
        layout_json = _viewer_file(_find_by_suffix(files, "_layout.json"))
        if merged is None or layout_json is None:
            raise DocumentError(
                "VIEWER_SOURCE_MISSING",
                "解析产物缺少查看器必需数据（_merged.pdf 或 *_layout.json）",
                status=409,
            )
        assets: dict[str, dict[str, Any]] = {}
        for entry in files:
            if not isinstance(entry, dict):
                continue
            path = entry.get("path")
            content_type = entry.get("content_type")
            if not (isinstance(path, str) and isinstance(content_type, str)):
                continue
            if not path.startswith(VIEWER_ASSET_PREFIXES) or not content_type.startswith("image/"):
                continue
            item = _viewer_file(entry)
            if item is not None:
                assets[path] = item
        return {
            "document_id": row.id,
            "status": row.status,
            "page_count": row.page_count,
            "pdf": {
                "merged": merged,
                "origin": _viewer_file(_find_by_suffix(files, "_origin.pdf")),
            },
            "layout_json": layout_json,
            "assets": assets,
        }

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
            # 分子流水线产物（图表本身已在 parse_result 内；这里补裁剪子图 crop_blob_ref）
            refs.update(molecular_blob_refs(row.molecular_result))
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
                shared.update(molecular_blob_refs(o.molecular_result))
            # Older parse versions may survive only in another document's classification history.
            image_refs: list[str | None] = list(
                await s.scalars(
                    select(
                        FigureClassificationResultRow.payload["source"]["source_image_blob_ref"].as_string()
                    ).where(
                        FigureClassificationResultRow.user_id == user_id,
                        FigureClassificationResultRow.document_id != document_id,
                    )
                )
            )
            shared.update(ref for ref in image_refs if ref)
            layout_refs = await s.scalars(
                select(FigureClassificationJobRow.layout_ref).where(
                    FigureClassificationJobRow.user_id == user_id,
                    FigureClassificationJobRow.document_id != document_id,
                )
            )
            shared.update(layout_refs)
            # Storage reference accounting spans this user's sessions, without reading JSON payloads.
            # Retained JSON snapshots/audits must survive deletion of their source document.
            candidates = list(refs)
            for start in range(0, len(candidates), 200):
                batch = candidates[start : start + 200]
                snapshots = await s.execute(
                    select(JsonFileVersionRow.blob_ref, JsonFileVersionRow.patch_blob_ref).where(
                        JsonFileVersionRow.user_id == user_id,
                        or_(
                            JsonFileVersionRow.blob_ref.in_(batch),
                            JsonFileVersionRow.patch_blob_ref.in_(batch),
                        ),
                    )
                )
                for blob_ref, patch_ref in snapshots:
                    shared.update((blob_ref, patch_ref))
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
            changed = await s.execute(
                update(DocumentRow)
                .where(
                    DocumentRow.id == document_id,
                    DocumentRow.user_id == user_id,
                    DocumentRow.status != STATUS_PARSING,
                )
                .values(
                    status=STATUS_PARSING,
                    parse_generation=DocumentRow.parse_generation + 1,
                    parse_error=None,
                    parse_result=None,
                    parse_started_at=utcnow(),
                    molecular_status=MOL_STATUS_NONE,
                    molecular_result=None,
                    molecular_error=None,
                    molecular_started_at=None,
                    molecular_finished_at=None,
                )
            )
            if changed.rowcount != 1:  # type: ignore[attr-defined]
                raise DocumentError("ALREADY_PARSING", "该文档正在解析中或已删除", status=409)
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
        # 页数统计在事务外读 blob（layout.json 约百 KB）：辅助展示字段，失败只记 warning，
        # 不阻塞 parsed 状态（前端以 pdf.js numPages 为准）。
        page_count: int | None = None
        if result.ok and result.data is not None:
            page_count = await self._count_pages(user_id, document_id, result.data)
        async with self.db.session(user_id) as s:
            row = await s.get(DocumentRow, document_id)
            if row is None:
                return
            if result.ok and result.data is not None:
                row.status = STATUS_PARSED
                row.parse_result = result.data
                row.parse_task_id = result.data.get("task_id")
                row.parsed_at = utcnow()
                row.page_count = page_count
            else:
                row.status = STATUS_FAILED
                row.parse_error = result.error or "解析失败（未返回错误信息）"
        # 解析成功后自动触发分子流水线（失败只记日志：解析与分子处理独立，
        # 流水线自身会把编排级失败落 molecular_error，不回滚 parsed）
        if result.ok and result.data is not None and self.on_parsed is not None:
            try:
                await self.on_parsed(document_id, user_id)
            except Exception:  # noqa: BLE001 - 分子流水线触发失败不影响解析结果
                logger.warning("文档 %s 触发分子流水线失败", document_id, exc_info=True)

    async def _count_pages(self, user_id: str, document_id: str, data: dict[str, Any]) -> int | None:
        """从 ``*_layout.json`` 产物统计页数（顶层页数组长度）。

        读取或解析失败只记 warning 并返回 None，不影响 ``parsed`` 状态；
        存量已解析文档不回填（后续重新解析时自然写入）。
        """
        files = data.get("files")
        if not isinstance(files, list):
            return None
        entry = _find_by_suffix(files, "_layout.json")
        blob_ref = entry.get("blob_ref") if isinstance(entry, dict) else None
        if not isinstance(blob_ref, str):
            return None
        try:
            raw = await self.blobs_for(user_id).get(blob_ref)
            layout = orjson.loads(raw)
        except Exception as exc:  # noqa: BLE001 - 辅助字段，失败不阻塞解析状态（AGENTS.md §10）
            logger.warning("文档 %s 统计页数失败（layout.json 读取/解析）：%s", document_id, exc)
            return None
        if not isinstance(layout, list):
            logger.warning("文档 %s 的 layout.json 顶层不是数组，无法统计页数", document_id)
            return None
        return len(layout)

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
    "molecular_blob_refs",
    "to_dict",
    "validate_pdf",
]
