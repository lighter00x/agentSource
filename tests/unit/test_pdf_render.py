"""tools/pdf_render.py：渲染与拼接共享实现（从 pdf_pages Skill 移植，AGENTS.md §11 工具验收）。"""

from __future__ import annotations

import pymupdf
import pytest

from drugpaper.tools.pdf_render import render_pdf_pages, stitch_pdf_pages


def _make_pdf(pages: int = 3) -> bytes:
    with pymupdf.open() as doc:
        for _ in range(pages):
            doc.new_page(width=200, height=100)
        return doc.tobytes()


def _render(pdf: bytes, pages: list[int]) -> list[bytes]:
    _total, images = render_pdf_pages(pdf, pages, dpi=72, jpeg_quality=85, max_side_px=800)
    return [img.data for img in images]


async def test_render_single_pages_as_jpeg() -> None:
    images = _render(_make_pdf(3), [1, 3])
    assert len(images) == 2
    assert all(data.startswith(b"\xff\xd8") for data in images)  # JPEG 魔数


async def test_render_rejects_invalid_pages() -> None:
    pdf = _make_pdf(2)
    with pytest.raises(ValueError, match="页码超出范围"):
        _render(pdf, [3])
    with pytest.raises(ValueError, match="重复"):
        _render(pdf, [1, 1])
    with pytest.raises(ValueError, match="不能为空"):
        _render(pdf, [])
    with pytest.raises(ValueError, match="最多支持"):
        _render(_make_pdf(33), list(range(1, 34)))


async def test_render_rejects_non_pdf() -> None:
    with pytest.raises(ValueError, match="不是 PDF"):
        _render(b"not a pdf", [1])


async def test_stitch_grid_layout() -> None:
    _total, sheet = stitch_pdf_pages(
        _make_pdf(3), [1, 2, 3], dpi=72, jpeg_quality=85, max_side_px=800, gap_px=8
    )
    assert sheet.data.startswith(b"\xff\xd8")
    assert sheet.columns == 2 and sheet.rows == 2  # 3 页 → 2×2 网格
    assert sheet.pages == [1, 2, 3]


async def test_stitch_rejects_more_than_four_pages() -> None:
    with pytest.raises(ValueError, match="最多支持 4 页"):
        stitch_pdf_pages(_make_pdf(5), [1, 2, 3, 4, 5], dpi=72, jpeg_quality=85, max_side_px=800, gap_px=8)


def test_region_coordinates_scale_rotation_and_clean_crop() -> None:
    from drugpaper.tools.pdf_render import render_pdf_regions

    with pymupdf.open() as doc:
        page = doc.new_page(width=100, height=200)
        page.set_rotation(90)
        pdf = doc.tobytes()
    # layout 在旋转后的视觉坐标系中为 200x100；bbox 原点位于左上。
    boxes = [(10.0, 10.0, 100.0, 60.0)]
    marked = render_pdf_regions(pdf, 1, (200, 100), boxes)
    crop = render_pdf_regions(pdf, 1, (200, 100), boxes, selected=0)
    assert marked.width > crop.width > 0
    assert marked.height > crop.height > 0
    # 裁剪从未标注底图生成，不会将红框/编号再次写进细读图。
    with pymupdf.open(stream=crop.data, filetype="jpeg") as doc:
        pix = doc[0].get_pixmap(alpha=False)
        samples = pix.samples
        assert not any(
            r > g * 1.5 and r > b * 1.5
            for r, g, b in zip(samples[::3], samples[1::3], samples[2::3], strict=True)
        )
    for bad_boxes in ([(-1.0, 0.0, 10.0, 10.0)], [(1.0, 1.0, 1.0, 20.0)]):
        with pytest.raises(ValueError, match="bbox"):
            render_pdf_regions(pdf, 1, (200, 100), bad_boxes)
