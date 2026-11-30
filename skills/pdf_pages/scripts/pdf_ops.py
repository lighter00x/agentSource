"""PDF 页面渲染与缩略图拼接；只依赖 PyMuPDF，不含框架或业务语义。"""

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


def render_pages(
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
        _validate_pages(pages, doc.page_count, max_pages=MAX_RENDER_PAGES, operation="render_pages")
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


def stitch_pages(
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
        _validate_pages(pages, doc.page_count, max_pages=MAX_STITCH_PAGES, operation="stitch_pages")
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
