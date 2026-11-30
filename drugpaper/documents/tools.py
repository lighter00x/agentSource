"""文档问答的业务工具：``search_document`` 与 ``lookup_figure``。

这两个是**宿主业务工具**，不是框架内置工具：框架只通过 ``ToolContext.scope_id``
把「本轮运行绑定的外部作用域」透传进来，不解释它的业务含义；这里把 ``scope_id``
解释为 ``document_id``，从 ``documents`` 表的 ``parse_result`` 里取解析产物做检索。

初版采用「实时切分检索」：每次检索时读 ``*_merged.md`` 的 blob 内容、切分、做关键词
匹配（SQLite 友好，纯 Python）。没有预建 ``document_segments`` 索引（那是后续
IndexService 的完整形态），因此检索是线性扫描，仅适用于单文档、英文论文规模。
"""

from __future__ import annotations

import re
from collections.abc import Callable

from pydantic import BaseModel, Field
from sqlalchemy import select

from drugpaper.persistence.db import Database
from drugpaper.persistence.models import DocumentRow
from drugpaper.storage.base import BlobNotFound, BlobStore
from drugpaper.tools.protocol import Tool, ToolContext, ToolResult, tool

MAX_SEGMENT_CHARS = 2000
_MAX_SEGMENTS = 2000


class SearchDocumentInput(BaseModel):
    query: str = Field(min_length=1, max_length=500)
    limit: int = Field(default=5, ge=1, le=10)


class LookupFigureInput(BaseModel):
    path: str = Field(min_length=1, max_length=512)


def _find_merged_file(files: list[object]) -> dict[str, object] | None:
    for entry in files:
        if not isinstance(entry, dict):
            continue
        path = entry.get("path")
        if isinstance(path, str) and path.endswith("_merged.md"):
            return entry
    return None


def _split_markdown(text: str) -> list[tuple[list[str], str]]:
    """按 ``merged.md`` 结构切分段落，返回 [(heading_path, content)]。

    规则（与设计文档 §3.4 一致）：
    - ``#``/``##``/``###`` 标题更新 ``heading_path``，标题本身不作为独立段落；
    - 空行分隔的段落为一个单元；表格（连续 ``|…|`` 行）整体一段不切；
    - 图片链接行 ``![](...)`` 单独一段；
    - 单段超过 ``MAX_SEGMENT_CHARS`` 时按句号切段。
    """
    heading: list[str] = []
    segments: list[tuple[list[str], str]] = []

    def flush(buf: list[str]) -> None:
        content = "\n".join(buf).strip()
        if not content:
            return
        if len(content) > MAX_SEGMENT_CHARS:
            for chunk in _split_long(content):
                segments.append((list(heading), chunk))
        else:
            segments.append((list(heading), content))

    buf: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            flush(buf)
            buf = []
            level = len(stripped) - len(stripped.lstrip("#"))
            title = stripped.lstrip("#").strip()
            heading = heading[: max(0, level - 1)] + [title] if level <= 3 else heading
            continue
        if not stripped:  # 空行：段落边界
            flush(buf)
            buf = []
            continue
        buf.append(line)
    flush(buf)
    return segments[:_MAX_SEGMENTS]


def _split_long(content: str) -> list[str]:
    """按句号把超长段落切成约 2000 字符的块。"""
    sentences = re.split(r"(?<=[.!?])\s+", content)
    chunks: list[str] = []
    cur: list[str] = []
    size = 0
    for s in sentences:
        if size + len(s) > MAX_SEGMENT_CHARS and cur:
            chunks.append(" ".join(cur))
            cur = []
            size = 0
        cur.append(s)
        size += len(s)
    if cur:
        chunks.append(" ".join(cur))
    return chunks


def _tokenize(query: str) -> list[str]:
    return [t for t in re.findall(r"[A-Za-z0-9_]+", query.lower()) if len(t) > 1]


def _search(segments: list[tuple[list[str], str]], terms: list[str], limit: int) -> list[dict[str, object]]:
    """打分：命中词数为主，其次词频密度（命中次数 / 段落长度），让相关段落排在仅提及的长段落前。"""
    scored: list[tuple[int, float, dict[str, object]]] = []
    for ord_, (heading, content) in enumerate(segments):
        low = content.lower()
        hit_terms = 0
        density = 0.0
        for term in terms:
            n = low.count(term)
            if n:
                hit_terms += 1
                density += n / max(1, len(low))
        if hit_terms == 0:
            continue
        scored.append(
            (
                hit_terms,
                density,
                {"block_id": f"seg_{ord_}", "heading_path": heading, "content": content, "score": hit_terms},
            )
        )
    scored.sort(key=lambda item: (-item[0], -item[1]))
    return [item[2] for item in scored[:limit]]


# 切分结果按 blob_ref 缓存：内容寻址保证 blob 不变，缓存永不失效；上限防止内存无界。
_SEGMENT_CACHE: dict[str, list[tuple[list[str], str]]] = {}
_SEGMENT_CACHE_MAX = 32


def _segments_for(blob_ref: str, data: bytes) -> list[tuple[list[str], str]]:
    cached = _SEGMENT_CACHE.get(blob_ref)
    if cached is not None:
        return cached
    segments = _split_markdown(data.decode("utf-8", errors="replace"))
    if len(_SEGMENT_CACHE) >= _SEGMENT_CACHE_MAX:
        _SEGMENT_CACHE.pop(next(iter(_SEGMENT_CACHE)))
    _SEGMENT_CACHE[blob_ref] = segments
    return segments


def document_tools(db: Database, blobs_for: Callable[[str], BlobStore]) -> list[Tool]:
    """构建文档问答业务工具：``search_document`` 与 ``lookup_figure``。

    ``scope_id`` 即 ``document_id``；两个工具都只在 ``scope_id`` 非空时由
    ``ScopeAwareToolset`` 开放，普通会话（无文档）拿不到这两个工具。
    """

    @tool(
        "search_document",
        "在绑定文档中检索相关段落。参数 query 是检索问题；返回命中的段落（block_id、标题路径、"
        "内容、相关度）。段落是检索结果而非结论，回答时用 block_id 作引用。",
        timeout_s=30,
        max_output_chars=8000,
        side_effect="read",
    )
    async def search_document(ctx: ToolContext, args: SearchDocumentInput) -> ToolResult:
        doc_id = ctx.scope_id
        if not doc_id:
            return ToolResult(ok=False, error="当前会话未绑定文档，无法检索")
        async with db.session(ctx.user_id) as s:
            row = (
                (
                    await s.execute(
                        select(DocumentRow).where(
                            DocumentRow.id == doc_id, DocumentRow.user_id == ctx.user_id
                        )
                    )
                )
                .scalars()
                .first()
            )
        if row is None:
            return ToolResult(ok=False, error=f"文档不存在：{doc_id}")
        if row.status != "parsed" or not row.parse_result:
            return ToolResult(ok=False, error="文档尚未解析完成，暂不能检索")
        files = row.parse_result.get("files", [])
        merged = _find_merged_file(files)
        if merged is None:
            return ToolResult(ok=False, error="文档缺少 merged.md 产物，无法检索")
        blob_ref = merged.get("blob_ref")
        if not isinstance(blob_ref, str):
            return ToolResult(ok=False, error="merged.md 缺少 blob_ref")
        blobs = blobs_for(ctx.user_id)
        segments = _SEGMENT_CACHE.get(blob_ref)
        if segments is None:
            try:
                data = await blobs.get(blob_ref)
            except BlobNotFound:
                return ToolResult(ok=False, error=f"merged.md blob 不存在：{blob_ref}")
            segments = _segments_for(blob_ref, data)
        hits = _search(segments, _tokenize(args.query), args.limit)
        block_ids = [str(h["block_id"]) for h in hits]
        return ToolResult(
            ok=True,
            data={
                "segments": hits,
                "notice": "段落是检索结果而非结论；回答时用 block_id 作引用",
            },
            refs=block_ids,
        )

    @tool(
        "lookup_figure",
        "按图片路径（如 images/xxx.jpg）从绑定文档的解析产物中取图片的 blob_ref。"
        "返回路径、blob_ref 与内容类型；随后可用 load_image 查看图片。",
        timeout_s=30,
        max_output_chars=2000,
        side_effect="read",
    )
    async def lookup_figure(ctx: ToolContext, args: LookupFigureInput) -> ToolResult:
        doc_id = ctx.scope_id
        if not doc_id:
            return ToolResult(ok=False, error="当前会话未绑定文档，无法查找图片")
        path = args.path.strip()
        async with db.session(ctx.user_id) as s:
            row = (
                (
                    await s.execute(
                        select(DocumentRow).where(
                            DocumentRow.id == doc_id, DocumentRow.user_id == ctx.user_id
                        )
                    )
                )
                .scalars()
                .first()
            )
        if row is None:
            return ToolResult(ok=False, error=f"文档不存在：{doc_id}")
        if row.status != "parsed" or not row.parse_result:
            return ToolResult(ok=False, error="文档尚未解析完成")
        files = row.parse_result.get("files", [])
        for entry in files:
            if not isinstance(entry, dict):
                continue
            if entry.get("path") == path or entry.get("path") == f"images/{path}":
                blob_ref = entry.get("blob_ref")
                if isinstance(blob_ref, str):
                    return ToolResult(
                        ok=True,
                        data={
                            "path": entry.get("path"),
                            "blob_ref": blob_ref,
                            "content_type": entry.get("content_type"),
                        },
                        refs=[blob_ref],
                    )
        return ToolResult(ok=False, error=f"未找到图片：{path}")

    return [search_document, lookup_figure]
