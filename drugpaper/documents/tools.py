"""文档问答与区域探索工具：文本/版面检索、图表定位、页面标注与按块读取分子参考。

这些是**宿主业务工具**，不是框架内置工具：框架只通过 ``ToolContext.scope_id``
把「本轮运行绑定的外部作用域」透传进来，不解释它的业务含义；这里把 ``scope_id``
解释为 ``document_id``，从 ``documents`` 表的 ``parse_result`` 里取解析产物做检索。

初版采用「实时切分检索」：每次检索时读 ``*_merged.md`` 的 blob 内容、切分、做关键词
匹配（SQLite 友好，纯 Python）。没有预建 ``document_segments`` 索引（那是后续
IndexService 的完整形态），因此检索是线性扫描，仅适用于单文档、英文论文规模。

探索三工具走 ``*_layout.json``（块级结构，含 bbox / caption / 图表路径）与
``*_origin.pdf``（原稿渲染）：``search_layout`` 返回块引用 ``blk:{page}:{i}``
（与 ``search_document`` 的 ``refs=block_ids`` 同模式，供 findings 引用）；
``render_pages`` 把渲染产物写回 BlobStore 并以 blob_ref 作引用。
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable
from typing import Any, Literal, Self

import orjson
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select

from drugpaper.documents.layout import (
    block_bbox,
    content_blocks,
    display_location,
    image_path,
    indexed_blocks,
    page_size,
)
from drugpaper.persistence.db import Database
from drugpaper.persistence.models import DocumentRow
from drugpaper.storage.base import BlobNotFound, BlobStore, sniff_content_type
from drugpaper.tools.image_regions import ImageRegion, annotate_image_regions
from drugpaper.tools.pdf_render import (
    JPEG_CONTENT_TYPE,
    render_pdf_regions,
    stitch_pdf_pages,
)
from drugpaper.tools.protocol import Tool, ToolContext, ToolResult, tool

MAX_SEGMENT_CHARS = 2000
# markdown 图片链接（merged.md 引用 merged_images/…）
_IMG_RE = re.compile(r"!\[[^\]]*\]\(([^)]+)\)")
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
    """分词：小写提取 → 停用词过滤 → 轻量词干归一（变体互认）。

    - 停用词：高频虚词（and/with/of…）参与打分只会制造密度噪音；
    - 词干归一：后缀剥离（-ies/-es/-s/-ing/-ed/-ion/-al/-ly 等）——
      modulator/modulation、clinical/clinically 互认，提升召回；
      纯数字与化合物代号（LY3154207 等）不动（截断会破坏匹配）。
    """
    out: list[str] = []
    for t in re.findall(r"[A-Za-z0-9_]+", query.lower()):
        if len(t) <= 1 or t in _STOPWORDS:
            continue
        out.append(_stem(t))
    return out


# 常见英文虚词/代词——检索打分里几乎只有噪音价值。保持小而有据：覆盖真实
# query 里高频出现、且在正文里无处不在的词（覆盖不足时再补，不追求完备）。
_STOPWORDS = frozenset(
    (
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "been",
        "by",
        "for",
        "from",
        "has",
        "have",
        "in",
        "is",
        "it",
        "its",
        "of",
        "on",
        "or",
        "that",
        "the",
        "their",
        "these",
        "this",
        "those",
        "to",
        "was",
        "were",
        "will",
        "with",
        "would",
        "could",
        "should",
        "about",
        "into",
        "over",
        "under",
        "between",
        "during",
        "without",
        "within",
        "also",
        "which",
        "who",
        "whose",
        "what",
        "when",
        "where",
        "how",
        "than",
        "then",
        "there",
        "here",
        "more",
        "most",
        "other",
        "such",
        "only",
        "any",
        "can",
        "may",
        "might",
        "must",
        "shall",
        "using",
        "used",
        "use",
    )
)

_SUFFIXES = ("ies", "es", "s", "ing", "ed", "ion", "al", "ly")


def _stem(t: str) -> str:
    """轻量词干：剥常见后缀；剥完太短（<3）或含数字（代号类）则原样返回。

    数字不动是关键：LY3154207、D1、5-HT 这类代号截断即失配。
    """
    if any(c.isdigit() for c in t):
        return t
    for suf in _SUFFIXES:
        if len(t) - len(suf) >= 3 and t.endswith(suf):
            return t[: -len(suf)]
    return t


def _search(segments: list[tuple[list[str], str]], terms: list[str], limit: int) -> list[dict[str, object]]:
    """打分：命中词数为主，其次词频密度（命中次数 / 段落长度），让相关段落排在仅提及的长段落前。

    REFERENCES 章节下的段降权（0.2）：参考文献人名堆会吸住大量 query 词（作者名/
    期刊词与 query 撞车），检索价值极低——降权不删除（偶尔确需查文献条目）。
    """
    scored: list[tuple[float, float, dict[str, object]]] = []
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
        weight = (
            0.2
            if any(str(h).upper() in ("REFERENCES", "REFERENCE", "BIBLIOGRAPHY") for h in heading)
            else 1.0
        )
        # 命中段落附带图片路径：本段 + 相邻段（ord±1）。切分规则把图片链接行和 caption
        # 分成独立段落，只看本段会让模型拿不到路径而瞎猜（如 images/figure1）。
        images: list[str] = []
        for neighbor in (ord_ - 1, ord_, ord_ + 1):
            if 0 <= neighbor < len(segments):
                for p in _IMG_RE.findall(segments[neighbor][1]):
                    if p not in images:
                        images.append(p)
        scored.append(
            (
                hit_terms * weight,
                density * weight,
                {
                    "block_id": f"seg_{ord_}",
                    "heading_path": heading,
                    "content": content,
                    "score": round(hit_terms * weight, 2),
                    **({"images": images} if images else {}),
                },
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


# ---------------------------------------------------------------- layout 工具共用

_FIGURE_BLOCK_TYPES = ("image_body", "table_body")


class SearchLayoutInput(BaseModel):
    query: str = Field(min_length=1, max_length=200)
    page_idx: int | None = Field(default=None, ge=0)
    limit: int = Field(default=8, ge=1, le=8)


class ListFiguresInput(BaseModel):
    page_idx: int | None = Field(default=None, ge=0)


class RenderPagesInput(BaseModel):
    # 0 起始页码（与 layout 的 page_idx 对齐），1–4 页
    pages: list[int] = Field(min_length=1, max_length=4)
    style: Literal["single", "grid"] = "single"


class InspectLayoutBlockInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    page_number: int | None = Field(default=None, ge=1, le=1000000, description="界面页码，从1开始")
    block_number: int | None = Field(
        default=None, ge=0, le=1000000, description="该页layout合并区域confirmed_index，从0开始"
    )
    block_ref: str | None = Field(
        default=None,
        pattern=r"^blk:[0-9]{1,6}:[0-9]{1,6}$",
        description="内部引用；已有引用时可用，用户无需输入",
    )
    molecule_offset: int = Field(default=0, ge=0)
    limit: int = Field(default=5, ge=1, le=5)

    @model_validator(mode="after")
    def validate_location(self) -> Self:
        pair = self.page_number is not None and self.block_number is not None
        partial = (self.page_number is None) != (self.block_number is None)
        if partial or (self.block_ref is None and not pair):
            raise ValueError("请同时提供界面页码 page_number 和区域号 block_number，或提供已有 block_ref")
        if self.block_ref is not None and pair:
            page, index = self.coordinates()
            if (page + 1, index) != (self.page_number, self.block_number):
                raise ValueError("界面位置与内部 block_ref 不一致")
        return self

    def coordinates(self) -> tuple[int, int]:
        if self.block_ref is not None:
            _, page, index = self.block_ref.split(":")
            return int(page), int(index)
        assert self.page_number is not None and self.block_number is not None
        return self.page_number - 1, self.block_number


def _layout_ref(files: list[object]) -> str:
    entry = _find_file_by_suffix(files, "_layout.json")
    ref = entry.get("blob_ref") if entry else None
    if not isinstance(ref, str):
        raise ValueError("解析产物缺少 *_layout.json")
    return ref


async def _read_layout(files: list[object], blobs: BlobStore) -> list[dict[str, Any]]:
    ref = _layout_ref(files)
    try:
        pages = _layout_for(ref, await blobs.get(ref))
    except BlobNotFound as exc:
        raise ValueError("layout blob 不存在") from exc
    if not pages:
        raise ValueError("layout 页结构为空或无效")
    return pages


def _select_page(pages: list[dict[str, Any]], page_idx: int) -> dict[str, Any]:
    matches = [p for p in pages if p.get("page_idx") == page_idx]
    if len(matches) != 1:
        raise ValueError("layout 页不存在或页码重复")
    return matches[0]


def _matched_molecular_figure(row: DocumentRow, path: str | None, image_ref: object) -> dict[str, Any] | None:
    tree = row.molecular_result or {}
    figures = tree.get("figures") or []
    matches = [
        f
        for f in figures
        if isinstance(f, dict)
        and path is not None
        and f.get("img_path") == path
        and image_ref is not None
        and f.get("blob_ref") == image_ref
    ]
    if len(matches) > 1:
        raise ValueError("分子结果图像匹配不唯一")
    return matches[0] if matches else None


def _molecule_label(block_number: int, molecule: dict[str, Any]) -> str:
    index = molecule.get("index")
    if not isinstance(index, int) or isinstance(index, bool) or index < 0:
        raise ValueError("分子检测索引无效，无法对应标注编号")
    return str(index)


def _molecule_regions(figure: dict[str, Any], block_number: int) -> tuple[int, int, list[ImageRegion]]:
    width, height = figure.get("width"), figure.get("height")
    if not all(isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in (width, height)):
        raise ValueError("分子结果缺少原图尺寸，无法绘制 bbox")
    assert isinstance(width, int) and isinstance(height, int)
    colors = {"recognized": (1.0, 0.0, 0.0), "detect_only": (1.0, 0.5, 0.0), "failed": (0.5, 0.5, 0.5)}
    regions: list[ImageRegion] = []
    for molecule in figure.get("molecules") or []:
        bbox = molecule.get("bbox")
        if (
            not isinstance(bbox, list)
            or len(bbox) != 4
            or not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in bbox)
        ):
            raise ValueError("分子结果 bbox 无效")
        status = molecule.get("status")
        if status not in colors:
            raise ValueError("分子识别状态无效")
        regions.append(
            ImageRegion(
                bbox=(float(bbox[0]), float(bbox[1]), float(bbox[2]), float(bbox[3])),
                label=_molecule_label(block_number, molecule),
                color=colors[status],
            )
        )
    return width, height, regions


def _molecular_reference(
    row: DocumentRow, figure: dict[str, Any] | None, block_number: int, offset: int, limit: int
) -> dict[str, Any]:
    result: dict[str, Any] = {
        "document_status": row.molecular_status,
        "block_number": block_number,
        "status": "unavailable",
        "molecules": [],
        "has_more": False,
        "next_offset": None,
        "total": 0,
    }
    if figure is None:
        result["reason"] = row.molecular_error or "该块尚无与原图一致的分子结果"
        return result
    molecules = figure.get("molecules") or []
    items: list[dict[str, Any]] = []
    for molecule in molecules[offset : offset + limit]:
        item: dict[str, Any] = {
            "block_number": block_number,
            "source_index": molecule.get("index"),
            "annotation_label": _molecule_label(block_number, molecule),
            "status": molecule.get("status"),
            "bbox": molecule.get("bbox"),
        }
        # 有界输出；截断结构明确标记，不得当作完整 SMILES 使用。
        truncated: list[str] = []
        for key in ("smi", "esmi", "error", "groups"):
            value = molecule.get(key)
            if isinstance(value, str) and len(value) > 2000:
                value = value[:2000]
                truncated.append(key)
            item[key] = value
        item["truncated_fields"] = truncated
        item["markush"] = molecule.get("markush")
        items.append(item)
    next_offset = offset + len(items)
    result.update(
        status=figure.get("status"),
        error=figure.get("error"),
        total=len(molecules),
        molecules=items,
        has_more=next_offset < len(molecules),
        next_offset=next_offset if next_offset < len(molecules) else None,
    )
    return result


def _find_file_by_suffix(files: list[object], suffix: str) -> dict[str, object] | None:
    for entry in files:
        if not isinstance(entry, dict):
            continue
        path = entry.get("path")
        if isinstance(path, str) and path.endswith(suffix):
            return entry
    return None


def _block_text(block: dict[str, Any]) -> str:
    """块的可用文本：``text`` / ``caption_text`` 优先，图表块再拼接 caption 子块文本。

    兼容三种真实形态：``text``（文本块）、``caption_text``（真实样例图表块的直字段）、
    ``img_caption``/``table_caption`` 数组与 ``sub_blocks`` 中的 caption 块（middle json 形态）。
    """
    parts: list[str] = [str(block.get("text") or ""), str(block.get("caption_text") or "")]
    for key in ("img_caption", "table_caption"):
        for cap in block.get(key) or []:
            if isinstance(cap, dict) and cap.get("text"):
                parts.append(str(cap["text"]))
    for sub in block.get("sub_blocks") or []:
        if isinstance(sub, dict) and str(sub.get("type") or "").endswith("caption") and sub.get("text"):
            parts.append(str(sub["text"]))
    return " ".join(p for p in parts if p).strip()


# layout 页数组按 blob_ref 缓存（内容寻址，blob 不变缓存不失效；上限防内存无界）。
_LAYOUT_CACHE: dict[str, list[dict[str, Any]]] = {}
_LAYOUT_CACHE_MAX = 16


def _layout_pages(data: bytes) -> list[dict[str, Any]]:
    parsed = orjson.loads(data)
    if isinstance(parsed, list):  # MinerU 常态：顶层即页数组
        return [p for p in parsed if isinstance(p, dict)]
    if isinstance(parsed, dict):  # 兼容 {"pdf_info": [...]} 形态
        pages = parsed.get("pdf_info")
        if isinstance(pages, list):
            return [p for p in pages if isinstance(p, dict)]
    return []


def _layout_for(blob_ref: str, data: bytes) -> list[dict[str, Any]]:
    cached = _LAYOUT_CACHE.get(blob_ref)
    if cached is not None:
        return cached
    pages = _layout_pages(data)
    if len(_LAYOUT_CACHE) >= _LAYOUT_CACHE_MAX:
        _LAYOUT_CACHE.pop(next(iter(_LAYOUT_CACHE)))
    _LAYOUT_CACHE[blob_ref] = pages
    return pages


async def _parsed_row(db: Database, ctx: ToolContext) -> tuple[DocumentRow, list[object]] | str:
    """加载已解析文档行；返回错误字符串（显式失败）或 (row, files)。"""
    doc_id = ctx.scope_id
    if not doc_id:
        return "当前会话未绑定文档"
    async with db.session(ctx.user_id) as s:
        row = (
            (
                await s.execute(
                    select(DocumentRow).where(DocumentRow.id == doc_id, DocumentRow.user_id == ctx.user_id)
                )
            )
            .scalars()
            .first()
        )
    if row is None:
        return f"文档不存在：{doc_id}"
    if row.status != "parsed" or not row.parse_result:
        return "文档尚未解析完成"
    return row, row.parse_result.get("files", [])


def document_tools(db: Database, blobs_for: Callable[[str], BlobStore]) -> list[Tool]:
    """构建宿主业务工具；scope_id 为 document_id，各 Agent 的 Toolset 决定开放范围。"""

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
                "notice": "段落是检索结果而非结论；回答时用 block_id 作引用；"
                "segments[].images 是段落附近的图片路径，可用 lookup_figure 解析后 load_image 查看",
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
        # 匹配顺序：完整路径 → 常见图片目录前缀（模型可能只传文件名）→ 文件名兜底（唯一命中才采用）。
        # 注意 merged.md 引用的是 merged_images/（合并后的成图），与 images/（版面裁切块）
        # 文件名零交集，不能只回退 images/ 前缀。
        candidates = {path}
        if "/" not in path:
            candidates |= {f"merged_images/{path}", f"images/{path}"}
        exact: dict[str, Any] | None = None
        by_name: list[dict[str, Any]] = []
        query_base = path.rsplit("/", 1)[-1]  # 查询的文件名（含目录时取末段）
        for entry in files:
            if not isinstance(entry, dict):
                continue
            p = entry.get("path")
            if not isinstance(p, str):
                continue
            if p in candidates:
                exact = entry
                break
            if p.rsplit("/", 1)[-1] == query_base:
                by_name.append(entry)
        chosen = exact or (by_name[0] if len(by_name) == 1 else None)
        if chosen is not None and isinstance(chosen.get("blob_ref"), str):
            blob_ref = chosen["blob_ref"]
            return ToolResult(
                ok=True,
                data={
                    "path": chosen.get("path"),
                    "blob_ref": blob_ref,
                    "content_type": chosen.get("content_type"),
                },
                refs=[blob_ref],
            )
        return ToolResult(ok=False, error=f"未找到图片：{path}")

    @tool(
        "search_layout",
        "在绑定文档的 layout 块结构中按关键词定位相关块。返回命中块的页码、块类型、bbox、"
        "文本摘要与图表路径；块引用 blk:{page}:{i} 可作为探索结论的引用。图表块的 caption "
        "同样可被检索。",
        timeout_s=20,
        max_output_chars=8000,
        side_effect="read",
    )
    async def search_layout(ctx: ToolContext, args: SearchLayoutInput) -> ToolResult:
        loaded = await _parsed_row(db, ctx)
        if isinstance(loaded, str):
            return ToolResult(ok=False, error=loaded)
        row, files = loaded
        entry = _find_file_by_suffix(files, "_layout.json")
        blob_ref = entry.get("blob_ref") if isinstance(entry, dict) else None
        if not isinstance(blob_ref, str):
            return ToolResult(ok=False, error="解析产物缺少 *_layout.json，无法按块检索")
        blobs = blobs_for(ctx.user_id)
        if blob_ref in _LAYOUT_CACHE:
            pages = _LAYOUT_CACHE[blob_ref]
        else:
            try:
                data = await blobs.get(blob_ref)
            except BlobNotFound:
                return ToolResult(ok=False, error=f"layout blob 不存在：{blob_ref}")
            pages = _layout_for(blob_ref, data)
        terms = _tokenize(args.query)
        scored: list[tuple[int, float, Any, int, dict[str, Any]]] = []
        for page in pages:
            if args.page_idx is not None and page.get("page_idx") != args.page_idx:
                continue
            for i, block in indexed_blocks(page):
                text = _block_text(block)
                low = text.lower()
                hit_terms = 0
                density = 0.0
                for term in terms:
                    n = low.count(term)
                    if n:
                        hit_terms += 1
                        density += n / max(1, len(low))
                if hit_terms == 0:
                    continue
                btype = str(block.get("type") or "")
                hit: dict[str, Any] = {
                    # 每条命中自带块引用（与 refs 同源）：模型引用时不再自行拼编号
                    # ——此前的缺口：refs 只进协议不进 data，模型猜错 blk:{page}:{i}
                    "ref": f"blk:{page.get('page_idx')}:{i}",
                    "display_location": display_location(int(page["page_idx"]), i),
                    "page_idx": page.get("page_idx"),
                    "block_type": btype,
                    "bbox": block.get("bbox"),
                    "text": text[:160],
                }
                img = block.get("merged_img_path") or block.get("img_path")
                if btype in _FIGURE_BLOCK_TYPES and isinstance(img, str):
                    hit["merged_img_path"] = img
                scored.append((hit_terms, density, page.get("page_idx"), i, hit))
        if not terms:
            return ToolResult(ok=True, data={"hits": [], "notice": "query 中没有可检索的词"})
        scored.sort(key=lambda item: (-item[0], -item[1]))
        top = scored[: args.limit]
        refs = [f"blk:{item[2]}:{item[3]}" for item in top]
        return ToolResult(
            ok=True,
            data={
                "hits": [item[4] for item in top],
                "notice": "每条命中自带 ref（blk:{page}:{i}，0 起始页码与页内合并块索引）——"
                "引用结论时必须使用该 ref，不要自行拼造编号；图表块的 merged_img_path 可经 "
                "lookup_figure 解析后 load_image 查看；也可用 inspect_layout_block(ref) 读取该块及其分子信息；命中页涉及图表内容本身（结构式、数据、"
                "版面）时，用 render_pages 渲染该页（页码用命中 page_idx）后 load_image 查看",
            },
            refs=refs,
        )

    @tool(
        "list_figures",
        "列出绑定文档指定页（或不限页）的图表块：caption 文本与图表路径。"
        "路径不是稳定对象 ID，需经 lookup_figure 解析为 blob 后才可引用与查看。",
        timeout_s=10,
        max_output_chars=4000,
        side_effect="read",
    )
    async def list_figures(ctx: ToolContext, args: ListFiguresInput) -> ToolResult:
        loaded = await _parsed_row(db, ctx)
        if isinstance(loaded, str):
            return ToolResult(ok=False, error=loaded)
        _row, files = loaded
        entry = _find_file_by_suffix(files, "_layout.json")
        blob_ref = entry.get("blob_ref") if isinstance(entry, dict) else None
        if not isinstance(blob_ref, str):
            return ToolResult(ok=False, error="解析产物缺少 *_layout.json，无法列出图表")
        pages = _LAYOUT_CACHE.get(blob_ref)
        if pages is None:
            try:
                data = await blobs_for(ctx.user_id).get(blob_ref)
            except BlobNotFound:
                return ToolResult(ok=False, error=f"layout blob 不存在：{blob_ref}")
            pages = _layout_for(blob_ref, data)
        figures: list[dict[str, Any]] = []
        for page in pages:
            if args.page_idx is not None and page.get("page_idx") != args.page_idx:
                continue
            for i, block in indexed_blocks(page):
                if block.get("type") not in _FIGURE_BLOCK_TYPES:
                    continue
                img = block.get("merged_img_path") or block.get("img_path")
                figures.append(
                    {
                        "page_idx": page.get("page_idx"),
                        "block_ref": f"blk:{page.get('page_idx')}:{i}",
                        "display_location": display_location(int(page["page_idx"]), i),
                        "block_number": i,
                        "caption_text": _block_text(block)[:200] or None,
                        "merged_img_path": img if isinstance(img, str) else None,
                    }
                )
        return ToolResult(
            ok=True,
            data={
                "figures": figures,
                "notice": "用 inspect_layout_block(block_ref) 获取选中块图像及同图分子参考（自动进入图像上下文）；"
                "需要图表所在页的整体版面或周围正文时，用 render_pages 渲染该页查看",
            },
        )

    @tool(
        "inspect_layout_block",
        "按界面位置读取区域：例如用户说第2页区域0，就传 page_number=2, block_number=0；"
        "不要求用户知道内部blk引用。兼容已有block_ref。有同图分子结果时，返回基于已存 bbox "
        "绘制框线和编号的图表 blob_ref（不重新检测识别），以及"
        "块文本、同一图像的分子参考及识别状态；返回图像自动加入下一轮上下文，无需再load_image。"
        "区域身份使用 layout 合并块编号，分子框号使用保存的 molecules[].index；"
        "molecule_offset/limit 分页。已有同图同版本结构可直接作为机器识别结果使用；缺失或用户明确要求重做时，另用检测、裁剪、识别工具补充。",
        timeout_s=60,
        max_output_chars=32000,
        side_effect="compute",
    )
    async def inspect_layout_block(ctx: ToolContext, args: InspectLayoutBlockInput) -> ToolResult:
        loaded = await _parsed_row(db, ctx)
        if isinstance(loaded, str):
            return ToolResult(ok=False, error=loaded)
        row, files = loaded
        blobs = blobs_for(ctx.user_id)
        page_idx, index = args.coordinates()
        block_ref = f"blk:{page_idx}:{index}"
        try:
            page = _select_page(await _read_layout(files, blobs), page_idx)
            blocks = content_blocks(page)
            block = dict(indexed_blocks(page)).get(index)
            if block is None:
                raise ValueError("合并块编号不存在")
            path = image_path(block)
            matches = [f for f in files if isinstance(f, dict) and f.get("path") == path] if path else []
            if len(matches) > 1:
                raise ValueError("块图像路径匹配不唯一")
            ref = matches[0].get("blob_ref") if matches else None
            original = isinstance(ref, str)
            if original:
                assert isinstance(ref, str)
                if not await blobs.exists(ref):
                    raise ValueError("块原图 blob 不存在")
            else:
                entry = _find_file_by_suffix(files, "_origin.pdf")
                pdf_ref = entry.get("blob_ref") if entry else None
                if not isinstance(pdf_ref, str):
                    raise ValueError("块无原图且缺少 origin.pdf，无法裁剪")
                pdf = await blobs.get(pdf_ref)
                img = await asyncio.to_thread(
                    render_pdf_regions,
                    pdf,
                    page_idx + 1,
                    page_size(page),
                    [block_bbox(b) for b in blocks],
                    selected=blocks.index(block),
                )
                ref = await blobs.put(img.data, JPEG_CONTENT_TYPE)
            source_ref = ref
            figure = _matched_molecular_figure(row, path, source_ref if original else None)
            molecular = _molecular_reference(row, figure, index, args.molecule_offset, args.limit)
            annotated = False
            if figure is not None and figure.get("molecules"):
                width, height, regions = _molecule_regions(figure, index)
                assert isinstance(source_ref, str)
                data = await asyncio.to_thread(
                    annotate_image_regions, await blobs.get(source_ref), width, height, regions
                )
                ref = await blobs.put(data, "image/png")
                annotated = True
            assert isinstance(ref, str)
            image_mime = sniff_content_type(await blobs.get(ref))
            if image_mime not in {"image/jpeg", "image/png", "image/gif", "image/webp"}:
                raise ValueError("选中区域的图像类型无效")
            molecular["annotation_status"] = "annotated" if annotated else "unavailable"
            molecular["annotation_count"] = len(figure.get("molecules") or []) if annotated and figure else 0
        except (ValueError, BlobNotFound) as exc:
            return ToolResult(ok=False, error=f"读取合并块失败：{exc}")
        assert isinstance(ref, str)
        return ToolResult(
            ok=True,
            data={
                "image": {"blob_ref": ref, "mime": image_mime},
                "context_image": True,
                "block_ref": block_ref,
                "page_number": page_idx + 1,
                "display_location": display_location(page_idx, index),
                "block_number": index,
                "page_idx": page_idx,
                "layout_blob_ref": _layout_ref(files),
                "type": block["type"],
                "bbox": block["bbox"],
                "text": _block_text(block)[:2000],
                "text_truncated": len(_block_text(block)) > 2000,
                "img_path": path,
                "blob_ref": ref,
                "source_blob_ref": source_ref,
                "molecule_annotations": annotated,
                "image_source": "molecular_annotated"
                if annotated
                else ("original" if original else "page_crop"),
                "molecular": molecular,
                "notice": "返回图像已加入下一轮上下文，应根据图像核对，不必重复load_image；有分子结果时图中框号与 molecules[].annotation_label "
                "完全一致，直接使用保存的分子index（0、1、2），不加区域前缀。图上包含该块全部检测框，结构参考分页；"
                "未识别/失败框也保留，状态颜色：红=recognized，橙=detect_only，灰=failed。"
                "已有识别结构可直接用于回答，注明机器识别来源；不要求重复识别。缺失或用户要求重做时使用原图source_blob_ref补充处理。has_more 时用 next_offset 继续读取。",
            },
            refs=list(dict.fromkeys([block_ref, ref, source_ref])),
        )

    @tool(
        "render_pages",
        "把绑定文档的原稿（origin.pdf）渲染为图片供视觉阅读。两种风格按探索深度选择："
        "style=single 用干净 origin.pdf 与 layout 绘制合并块框和编号（编号=layout的confirmed_index，从0开始），"
        "看图后按 blk:page:i 调 inspect_layout_block 选块、读取对应图像及分子参考；"
        "style=grid 渲染 2×2 拼图（最多 4 页，一次看多页概览）——文本检索效果不佳或需要参考"
        "锚点页/命中页的临近页面上下文时先用它概览；style=single 每页一张整页——"
        "从概览中发现需要细读的具体页时用它放大阅读（版面、跨页上下文、图中 caption 之外的"
        "内容：结构式、数据点、图形趋势、表格数值）。页码 page_idx 为 0 起始（与 layout 对齐）。"
        "渲染返回 blob_ref，应立即用 load_image 查看渲染页后再继续分析。",
        timeout_s=60,
        max_output_chars=16000,
        side_effect="compute",
    )
    async def render_pages(ctx: ToolContext, args: RenderPagesInput) -> ToolResult:
        loaded = await _parsed_row(db, ctx)
        if isinstance(loaded, str):
            return ToolResult(ok=False, error=loaded)
        _row, files = loaded
        suffix = "_origin.pdf"
        entry = _find_file_by_suffix(files, suffix)
        blob_ref = entry.get("blob_ref") if isinstance(entry, dict) else None
        if not isinstance(blob_ref, str):
            return ToolResult(ok=False, error=f"解析产物缺少 *{suffix}，无法渲染页面")
        blobs = blobs_for(ctx.user_id)
        try:
            pdf = await blobs.get(blob_ref)
        except BlobNotFound:
            return ToolResult(ok=False, error=f"PDF blob 不存在：{blob_ref}")
        pages_1 = [p + 1 for p in args.pages]
        out: list[dict[str, Any]] = []
        refs: list[str] = []
        try:
            if len(set(args.pages)) != len(args.pages) or any(p < 0 for p in args.pages):
                raise ValueError("页码无效或重复")
            if args.style == "single":
                layout = await _read_layout(files, blobs)
                for page_idx in args.pages:
                    page = _select_page(layout, page_idx)
                    indexed = indexed_blocks(page)
                    blocks = [b for _, b in indexed]
                    boxes = [block_bbox(block) for block in blocks]
                    img = await asyncio.to_thread(
                        render_pdf_regions,
                        pdf,
                        page_idx + 1,
                        page_size(page),
                        boxes,
                        labels=[str(i) for i, _ in indexed],
                    )
                    ref = await blobs.put(img.data, JPEG_CONTENT_TYPE)
                    # 目录有界；完整编号在图上，未列出的块同样可按编号 inspect。
                    directory = [
                        {
                            "block_ref": f"blk:{page_idx}:{i}",
                            "display_location": display_location(page_idx, i),
                            "block_number": i,
                            "type": block["type"],
                            "text": _block_text(block)[:80],
                        }
                        for i, block in indexed[:16]
                    ]
                    out.append(
                        {
                            "page_idx": page_idx,
                            "blob_ref": ref,
                            "annotated": True,
                            "layout_blob_ref": _layout_ref(files),
                            "block_count": len(blocks),
                            "blocks": directory,
                            "directory_truncated": len(blocks) > 16,
                        }
                    )
                    refs.append(ref)
            else:
                _total, sheet = await asyncio.to_thread(
                    stitch_pdf_pages, pdf, pages_1, dpi=150, jpeg_quality=85, max_side_px=1600, gap_px=8
                )
                ref = await blobs.put(sheet.data, JPEG_CONTENT_TYPE)
                out = [{"page_idx": p - 1, "blob_ref": ref} for p in sheet.pages]
                refs = [ref]
        except ValueError as exc:
            return ToolResult(ok=False, error=f"页面渲染失败：{exc}")
        return ToolResult(
            ok=True,
            data={
                "pages": out,
                "notice": "立即 load_image 查看；single 红框编号 N 对应 blk:{page_idx}:{N}，"
                "用 inspect_layout_block 选块读取原图与分子参考；目录最多16块，其余可据图中编号读取",
            },
            refs=refs,
        )

    return [search_document, lookup_figure, search_layout, list_figures, render_pages, inspect_layout_block]
