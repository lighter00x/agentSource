"""pdf_pages Skill 入口：读取 PDF Blob，渲染页面或拼接缩略图，并持久化输出图片。"""

from __future__ import annotations

import asyncio
from typing import Any

from drugpaper.skills.protocol import ArtifactDraft, SkillContext, SkillResult
from drugpaper.storage.base import BlobNotFound, is_valid_ref

from .pdf_ops import (
    JPEG_CONTENT_TYPE,
    MAX_RENDER_PAGES,
    MAX_STITCH_PAGES,
    render_pages,
    stitch_pages,
)

ARTIFACT_TYPE = "pdf_page_images"


def _int_param(inputs: dict[str, Any], key: str, default: int, *, low: int, high: int) -> int:
    value = inputs.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{key} 必须是整数")
    if not low <= value <= high:
        raise ValueError(f"{key} 必须在 {low}..{high} 之间，收到 {value}")
    return value


def _pages(inputs: dict[str, Any], maximum: int) -> list[int]:
    raw = inputs.get("pages")
    if not isinstance(raw, list) or not raw:
        raise ValueError("pages 必须是非空数组")
    if len(raw) > maximum:
        raise ValueError(f"pages 最多 {maximum} 页，收到 {len(raw)} 页")
    pages: list[int] = []
    for item in raw:
        if isinstance(item, bool) or not isinstance(item, int) or item < 1:
            raise ValueError(f"pages 只能包含 1 起始的整数页码，收到 {item!r}")
        pages.append(item)
    if len(set(pages)) != len(pages):
        raise ValueError("pages 不能包含重复页码")
    return pages


async def run(inputs: dict[str, Any], ctx: SkillContext) -> SkillResult:
    if ctx.blobs is None:
        raise RuntimeError("当前运行环境没有 BlobStore，无法读取或写入 PDF 图片")

    pdf_blob_ref = inputs.get("pdf_blob_ref")
    if not isinstance(pdf_blob_ref, str) or not is_valid_ref(pdf_blob_ref):
        raise ValueError("pdf_blob_ref 必须是 64 位十六进制 SHA-256")
    operation = inputs.get("operation")
    if operation not in {"render_pages", "stitch_pages"}:
        raise ValueError(f"不支持的 operation：{operation!r}")

    try:
        pdf = await ctx.blobs.get(pdf_blob_ref)
    except BlobNotFound as exc:
        raise ValueError(f"PDF blob 不存在：{pdf_blob_ref}") from exc

    dpi = _int_param(inputs, "dpi", 150, low=36, high=300)
    jpeg_quality = _int_param(inputs, "jpeg_quality", 85, low=40, high=95)
    max_side_px = _int_param(inputs, "max_side_px", 1600, low=64, high=4096)

    if operation == "render_pages":
        pages = _pages(inputs, MAX_RENDER_PAGES)
        page_count, images = await asyncio.to_thread(
            render_pages,
            pdf,
            pages,
            dpi=dpi,
            jpeg_quality=jpeg_quality,
            max_side_px=max_side_px,
        )
        rendered: list[dict[str, Any]] = []
        for image in images:
            blob_ref = await ctx.blobs.put(image.data, JPEG_CONTENT_TYPE)
            rendered.append(
                {
                    "page": image.page,
                    "blob_ref": blob_ref,
                    "content_type": JPEG_CONTENT_TYPE,
                    "width": image.width,
                    "height": image.height,
                    "bytes": len(image.data),
                }
            )
        payload = {
            "operation": operation,
            "source": {"pdf_blob_ref": pdf_blob_ref, "page_count": page_count},
            "pages": rendered,
        }
    else:
        pages = _pages(inputs, MAX_STITCH_PAGES)
        gap_px = _int_param(inputs, "gap_px", 8, low=0, high=64)
        page_count, sheet = await asyncio.to_thread(
            stitch_pages,
            pdf,
            pages,
            dpi=dpi,
            jpeg_quality=jpeg_quality,
            max_side_px=max_side_px,
            gap_px=gap_px,
        )
        sheet_ref = await ctx.blobs.put(sheet.data, JPEG_CONTENT_TYPE)
        payload = {
            "operation": operation,
            "source": {"pdf_blob_ref": pdf_blob_ref, "page_count": page_count},
            "sheet": {
                "pages": sheet.pages,
                "blob_ref": sheet_ref,
                "content_type": JPEG_CONTENT_TYPE,
                "width": sheet.width,
                "height": sheet.height,
                "bytes": len(sheet.data),
                "columns": sheet.columns,
                "rows": sheet.rows,
            },
        }

    return SkillResult(artifacts=[ArtifactDraft(artifact_type=ARTIFACT_TYPE, payload=payload)])
