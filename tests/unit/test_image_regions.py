"""标注使用原图像素坐标，不缩放、不猜配检测结果。"""

from __future__ import annotations

import pymupdf
import pytest

from drugpaper.tools.image_regions import ImageRegion, annotate_image_regions


def _image() -> bytes:
    with pymupdf.open() as doc:
        page = doc.new_page(width=160, height=100)
        return page.get_pixmap(alpha=False).tobytes("png")


def test_annotation_pixels_and_source_preserved() -> None:
    source = _image()
    regions = [
        ImageRegion((10, 30, 60, 80), "2:0", (1, 0, 0)),
        ImageRegion((90, 30, 150, 80), "2:1", (1, 0.5, 0)),
    ]
    output = annotate_image_regions(source, 160, 100, regions)
    image = pymupdf.Pixmap(output)
    assert (image.width, image.height) == (160, 100)
    red, green, blue = image.pixel(10, 55)
    assert red == 255 and green < 100 and blue < 100
    r, g, b = image.pixel(90, 55)
    assert r == 255 and 100 <= g <= 180 and b < 100
    assert image.pixel(75, 55) == (255, 255, 255)
    assert pymupdf.Pixmap(source).pixel(10, 55) == (255, 255, 255)
    assert output == annotate_image_regions(source, 160, 100, regions)


@pytest.mark.parametrize(
    ("width", "regions", "message"),
    [
        (80, [ImageRegion((10, 10, 20, 20), "2:0", (1, 0, 0))], "尺寸"),
        (160, [ImageRegion((-1, 10, 20, 20), "2:0", (1, 0, 0))], "bbox"),
        (160, [ImageRegion((10, 10, float("nan"), 20), "2:0", (1, 0, 0))], "bbox"),
        (160, [ImageRegion((10, 10, 20, 20), "2:0", (1, 0, 0))] * 2, "重复"),
    ],
)
def test_annotation_rejects_invalid_sources(width: int, regions: list[ImageRegion], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        annotate_image_regions(_image(), width, 100, regions)
