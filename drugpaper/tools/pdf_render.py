"""PDF 页面渲染与拼接的共享实现：只依赖 PyMuPDF，不含框架或业务语义。

来源：``skills/pdf_pages/scripts/pdf_ops.py``（P0 复制移植，Skill 冻结快照不动；
P1 统一共源）。页码约定：本模块内部一律 **1 起始**；``render_pages`` Tool 层
负责把 layout 的 0 起始 ``page_idx`` 转换为 1 起始。
"""

from __future__ import annotations

from dataclasses import dataclass

import pymupdf

MAX_RENDER_PAGES = 32
MAX_STITCH_PAGES = 4
JPEG_CONTENT_TYPE = "image/jpeg"


@dataclass(frozen=True)
class RenderedImage:
    page: int
    data: bytes
    width: int
    height: int


@dataclass(frozen=True)
class StitchedSheet:
    pages: list[int]
    data: bytes
    width: int
    height: int
    columns: int
    rows: int


def _open_document(pdf: bytes) -> pymupdf.Document:
    if not pdf.startswith(b"%PDF-"):
        raise ValueError("输入不是 PDF 文件")
    try:
        doc = pymupdf.open(stream=pdf, filetype="pdf")
    except Exception as exc:  # PyMuPDF 的异常类型随版本变化，统一转为显式输入错误
        raise ValueError(f"无法解析 PDF：{exc}") from exc
    if doc.needs_pass:
        doc.close()
        raise ValueError("PDF 已加密，无法渲染")
    if doc.page_count < 1:
        doc.close()
        raise ValueError("PDF 没有页面")
    return doc


def _validate_pages(pages: list[int], page_count: int, *, max_pages: int, operation: str) -> None:
    if not pages:
        raise ValueError("pages 不能为空")
    if len(pages) > max_pages:
        raise ValueError(f"{operation} 最多支持 {max_pages} 页，收到 {len(pages)} 页")
    if len(set(pages)) != len(pages):
        raise ValueError("pages 不能包含重复页码")
    invalid = sorted(page for page in pages if page < 1 or page > page_count)
    if invalid:
        raise ValueError(f"页码超出范围（共 {page_count} 页）：{invalid}")


def _zoom(dpi: int, max_side_px: int, longest_pt: float) -> float:
    return min(dpi / 72.0, max_side_px / longest_pt)


def _page_longest_pt(page: pymupdf.Page) -> float:
    return max(float(page.rect.width), float(page.rect.height))


def _jpeg(pix: pymupdf.Pixmap, quality: int) -> bytes:
    return pix.tobytes("jpeg", jpg_quality=quality)


def render_pdf_pages(
    pdf: bytes,
    pages: list[int],
    *,
    dpi: int,
    jpeg_quality: int,
    max_side_px: int,
) -> tuple[int, list[RenderedImage]]:
    """按 1 起始页码渲染为独立 JPEG，返回 (PDF 页数, 图像列表)。"""
    doc = _open_document(pdf)
    try:
        _validate_pages(pages, doc.page_count, max_pages=MAX_RENDER_PAGES, operation="render")
        images: list[RenderedImage] = []
        for page_number in pages:
            page = doc[page_number - 1]
            zoom = _zoom(dpi, max_side_px, _page_longest_pt(page))
            pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False)
            images.append(
                RenderedImage(
                    page=page_number,
                    data=_jpeg(pix, jpeg_quality),
                    width=pix.width,
                    height=pix.height,
                )
            )
        return doc.page_count, images
    finally:
        doc.close()


def stitch_pdf_pages(
    pdf: bytes,
    pages: list[int],
    *,
    dpi: int,
    jpeg_quality: int,
    max_side_px: int,
    gap_px: int,
) -> tuple[int, StitchedSheet]:
    """把 1–4 页按最多 2×2 网格拼成一张 JPEG 缩略图。"""
    doc = _open_document(pdf)
    try:
        _validate_pages(pages, doc.page_count, max_pages=MAX_STITCH_PAGES, operation="拼接")
        # 统一缩放比例，让不同页面尺寸在缩略图中保持相对大小。
        longest_pt = max(_page_longest_pt(doc[page_number - 1]) for page_number in pages)
        zoom = _zoom(dpi, max_side_px, longest_pt)

        rendered: list[tuple[int, int, bytes]] = []
        for page_number in pages:
            pix = doc[page_number - 1].get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False)
            rendered.append((pix.width, pix.height, pix.tobytes("png")))

        columns = 1 if len(pages) == 1 else 2
        rows = (len(pages) + columns - 1) // columns
        cell_width = max(width for width, _, _ in rendered)
        cell_height = max(height for _, height, _ in rendered)
        width = columns * cell_width + (columns + 1) * gap_px
        height = rows * cell_height + (rows + 1) * gap_px

        with pymupdf.open() as sheet_doc:
            sheet_page = sheet_doc.new_page(width=width, height=height)
            for index, (image_width, image_height, data) in enumerate(rendered):
                row, column = divmod(index, columns)
                x0 = gap_px + column * (cell_width + gap_px) + (cell_width - image_width) / 2
                y0 = gap_px + row * (cell_height + gap_px) + (cell_height - image_height) / 2
                sheet_page.insert_image(
                    pymupdf.Rect(x0, y0, x0 + image_width, y0 + image_height), stream=data
                )
            pix = sheet_page.get_pixmap(alpha=False)
            return doc.page_count, StitchedSheet(
                pages=list(pages),
                data=_jpeg(pix, jpeg_quality),
                width=pix.width,
                height=pix.height,
                columns=columns,
                rows=rows,
            )
    finally:
        doc.close()


def render_pdf_regions(
    pdf: bytes,
    page_number: int,
    source_size: tuple[float, float],
    boxes: list[tuple[float, float, float, float]],
    *,
    selected: int | None = None,
    labels: list[str] | None = None,
) -> RenderedImage:
    """在页面视觉坐标中标号，或裁取指定区域（索引 0-based）。不修改源 PDF。"""
    import math

    width, height = source_size
    if not all(math.isfinite(v) and v > 0 for v in source_size):
        raise ValueError("区域坐标源尺寸无效")
    doc = _open_document(pdf)
    try:
        _validate_pages([page_number], doc.page_count, max_pages=1, operation="区域渲染")
        page = doc[page_number - 1]
        # layout 与 PDF 显示坐标必须具有相同比例，禁止将原稿坐标猜配到重排版面。
        if abs((page.rect.width / page.rect.height) / (width / height) - 1) > 0.01:
            raise ValueError("layout 与 PDF 页面比例不一致，不能对齐区域")
        for box in boxes:
            if not all(math.isfinite(v) for v in box):
                raise ValueError("区域 bbox 包含非有限坐标")
            x0, y0, x1, y1 = box
            if not (0 <= x0 < x1 <= width and 0 <= y0 < y1 <= height):
                raise ValueError("区域 bbox 超出 layout 页范围或面积无效")
        if selected is not None and not 0 <= selected < len(boxes):
            raise ValueError("区域索引不存在")
        if labels is not None and len(labels) != len(boxes):
            raise ValueError("区域编号与框数量不一致")
        zoom = _zoom(150, 1600, _page_longest_pt(page))
        pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False)
        with pymupdf.open() as canvas:
            target = canvas.new_page(width=pix.width, height=pix.height)
            target.insert_image(target.rect, stream=pix.tobytes("png"))
            sx, sy = pix.width / width, pix.height / height
            rects = [pymupdf.Rect(x0 * sx, y0 * sy, x1 * sx, y1 * sy) for x0, y0, x1, y1 in boxes]
            if selected is None:
                for number, rect in enumerate(rects):
                    target.draw_rect(rect, color=(1, 0, 0), width=1)
                    # 标签放在块内，保持边缘块编号可见。
                    label = labels[number] if labels is not None else str(number)
                    label_width = pymupdf.get_text_length(label, fontsize=12) + 4
                    x = min(rect.x0, max(0, pix.width - label_width))
                    y = min(rect.y0, max(0, pix.height - 16))
                    target.draw_rect(
                        pymupdf.Rect(x, y, x + label_width, y + 16), fill=(1, 1, 1), color=(1, 0, 0)
                    )
                    target.insert_text((x + 2, y + 12), label, fontsize=12, color=(1, 0, 0))
                output = target.get_pixmap(alpha=False)
            else:
                output = target.get_pixmap(clip=rects[selected], alpha=False)
            return RenderedImage(
                page=page_number, data=_jpeg(output, 85), width=output.width, height=output.height
            )
    finally:
        doc.close()
