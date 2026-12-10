"""lookup_figure 路径匹配：精确 → merged_images/images 前缀 → 文件名兜底（唯一命中）。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from test_conversations import _settings

from drugpaper.domain.ids import new_id
from drugpaper.persistence.models import DocumentRow
from drugpaper.services import Services
from drugpaper.storage.base import sha256_hex
from drugpaper.tools.protocol import ToolContext, ToolResult

PDF = b"%PDF-1.4\n%lookup test\n%%EOF\n"


async def _run(lookup: Any, ctx: ToolContext, raw: dict[str, Any]) -> ToolResult:
    """按协议校验参数后调用（Tool.run 要求 Pydantic 模型实例）。"""
    args = lookup.spec.input_model.model_validate(raw)
    return await lookup.run(ctx, args)


MERGED_A = "merged_images/aaaa1111aaaa1111aaaa1111.jpg"
MERGED_B = "merged_images/bbbb2222bbbb2222bbbb2222bbbb2222.jpg"
IMAGES_C = "images/cccc3333cccc3333cccc3333cccc3333.jpg"


async def _doc_with_files(tmp_path: Path, files: list[dict[str, Any]]) -> tuple[Services, ToolContext, Any]:
    """建带 parse_result 的文档，返回 (services, ctx, lookup_figure 工具)。"""
    from drugpaper.documents.tools import document_tools

    sv = Services.from_settings(_settings(tmp_path))
    await sv.db.create_all()
    sha = sha256_hex(PDF)
    doc_id = new_id("doc")
    async with sv.db.session("default") as s:
        s.add(
            DocumentRow(
                id=doc_id,
                user_id="default",
                filename="t.pdf",
                pdf_blob_ref=sha,
                sha256=sha,
                bytes=len(PDF),
                status="parsed",
                parse_result={"files": files},
            )
        )
    lookup = next(t for t in document_tools(sv.db, sv.store_for) if t.spec.name == "lookup_figure")
    return sv, ToolContext(run_id="r", trace_id="t", user_id="default", scope_id=doc_id), lookup


_FILES = [
    {"path": MERGED_A, "blob_ref": "a" * 64, "content_type": "image/jpeg", "bytes": 1},
    {"path": MERGED_B, "blob_ref": "b" * 64, "content_type": "image/jpeg", "bytes": 1},
    {"path": IMAGES_C, "blob_ref": "c" * 64, "content_type": "image/jpeg", "bytes": 1},
]


async def test_lookup_exact_path(tmp_path: Path) -> None:
    """完整路径精确匹配（merged.md 里的引用即此形态，两种目录都支持）。"""
    sv, ctx, lookup = await _doc_with_files(tmp_path, _FILES)
    try:
        r: ToolResult = await _run(lookup, ctx, {"path": MERGED_A})  # type: ignore[arg-type]
        assert r.ok and r.data["blob_ref"] == "a" * 64  # type: ignore[index]
        r2 = await _run(lookup, ctx, {"path": IMAGES_C})  # type: ignore[arg-type]
        assert r2.ok and r2.data["blob_ref"] == "c" * 64  # type: ignore[index]
        # 不存在
        r3 = await _run(lookup, ctx, {"path": "merged_images/nope.jpg"})  # type: ignore[arg-type]
        assert r3.ok is False and "未找到" in (r3.error or "")
    finally:
        await sv.aclose()


async def test_lookup_bare_filename_matches_by_prefixes(tmp_path: Path) -> None:
    """模型只传文件名时：merged_images/ 与 images/ 前缀候选都能命中。"""
    sv, ctx, lookup = await _doc_with_files(tmp_path, _FILES)
    try:
        bare_merged = MERGED_A.split("/", 1)[1]
        r = await _run(lookup, ctx, {"path": bare_merged})  # type: ignore[arg-type]
        assert r.ok and r.data["path"] == MERGED_A  # type: ignore[index]
        bare_images = IMAGES_C.split("/", 1)[1]
        r2 = await _run(lookup, ctx, {"path": bare_images})  # type: ignore[arg-type]
        assert r2.ok and r2.data["path"] == IMAGES_C  # type: ignore[index]
    finally:
        await sv.aclose()


async def test_lookup_basename_fallback_on_mangled_dir(tmp_path: Path) -> None:
    """模型把目录写错（如 merged_image/）：文件名唯一命中时兜底。"""
    sv, ctx, lookup = await _doc_with_files(tmp_path, _FILES)
    try:
        wrong_dir = "merged_image/" + MERGED_A.split("/", 1)[1]  # 少了个 s
        r = await _run(lookup, ctx, {"path": wrong_dir})  # type: ignore[arg-type]
        assert r.ok and r.data["path"] == MERGED_A  # type: ignore[index]
    finally:
        await sv.aclose()


async def test_lookup_ambiguous_basename_rejected(tmp_path: Path) -> None:
    """文件名多处命中（歧义）时拒绝，不静默取第一个。"""
    dup = "same_name.jpg"
    files = [
        {"path": f"dir_one/{dup}", "blob_ref": "a" * 64, "content_type": "image/jpeg"},
        {"path": f"dir_two/{dup}", "blob_ref": "b" * 64, "content_type": "image/jpeg"},
    ]
    sv, ctx, lookup = await _doc_with_files(tmp_path, files)
    try:
        # 目录写错 + 文件名两处命中 → 拒绝
        r = await _run(lookup, ctx, {"path": f"dir_x/{dup}"})  # type: ignore[arg-type]
        assert r.ok is False and "未找到" in (r.error or "")
        # 带正确目录的精确匹配不受影响
        r2 = await _run(lookup, ctx, {"path": f"dir_one/{dup}"})  # type: ignore[arg-type]
        assert r2.ok and r2.data["blob_ref"] == "a" * 64  # type: ignore[index]
    finally:
        await sv.aclose()


async def test_search_returns_neighbor_image_paths(tmp_path: Path) -> None:
    """search_document 命中段附带相邻段（ord±1）的图片路径：模型据此调 lookup_figure，不再瞎猜。"""
    md = (
        "# INTRODUCTION\n\nFigure 1. Structures of positive allosteric modulators.\n\n"
        "![](merged_images/aaaa1111aaaa1111.jpg)\n\n"
        "# RESULTS\n\ndiscussion of the modulators follows.\n"
    )
    sv = Services.from_settings(_settings(tmp_path))
    await sv.db.create_all()
    sha = sha256_hex(PDF)
    from drugpaper.domain.ids import new_id
    from drugpaper.persistence.models import DocumentRow

    doc_id = new_id("doc")
    merged_ref = await sv.store_for("default").put(md.encode(), "text/markdown")
    async with sv.db.session("default") as s:
        s.add(
            DocumentRow(
                id=doc_id,
                user_id="default",
                filename="t.pdf",
                pdf_blob_ref=sha,
                sha256=sha,
                bytes=len(PDF),
                status="parsed",
                parse_result={
                    "files": [
                        {"path": "t_merged.md", "blob_ref": merged_ref, "content_type": "text/markdown"},
                        {
                            "path": "merged_images/aaaa1111aaaa1111.jpg",
                            "blob_ref": "a" * 64,
                            "content_type": "image/jpeg",
                        },
                    ]
                },
            )
        )
    try:
        from drugpaper.documents.tools import document_tools

        tools = {t.spec.name: t for t in document_tools(sv.db, sv.store_for)}
        ctx = ToolContext(run_id="r", trace_id="t", user_id="default", scope_id=doc_id)
        r = await _run(tools["search_document"], ctx, {"query": "Figure 1 modulators", "limit": 3})
        assert r.ok and r.data is not None
        segs = r.data["segments"]
        hit = next(sg for sg in segs if "Figure 1" in sg["content"])
        # caption 段自身无图片链接，但相邻段（图片行）的路径被附带
        assert hit["images"] == ["merged_images/aaaa1111aaaa1111.jpg"]
        # 用该路径 lookup 能闭环
        r2 = await _run(tools["lookup_figure"], ctx, {"path": hit["images"][0]})
        assert r2.ok and r2.data["blob_ref"] == "a" * 64  # type: ignore[index]
    finally:
        await sv.aclose()
