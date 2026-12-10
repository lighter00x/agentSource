"""按原图像素坐标绘制带标签的区域，不执行检测或识别。"""

from __future__ import annotations

import math
from dataclasses import dataclass

import pymupdf


@dataclass(frozen=True)
class ImageRegion:
    bbox: tuple[float, float, float, float]
    label: str
    color: tuple[float, float, float]


def annotate_image_regions(data: bytes, width: int, height: int, regions: list[ImageRegion]) -> bytes:
    """输出与原图同尺寸 PNG；尺寸或坐标不符时明确失败，不猜配。"""
    if width <= 0 or height <= 0:
        raise ValueError("标注图尺寸无效")
    try:
        source = pymupdf.Pixmap(data)  # type: ignore[no-untyped-call]
    except Exception as exc:
        raise ValueError("无法解析标注原图") from exc
    if (source.width, source.height) != (width, height):
        raise ValueError("分子检测尺寸与原图尺寸不一致")
    labels: set[str] = set()
    for region in regions:
        x0, y0, x1, y1 = region.bbox
        if not all(math.isfinite(v) for v in region.bbox) or not (
            0 <= x0 < x1 <= width and 0 <= y0 < y1 <= height
        ):
            raise ValueError("分子 bbox 越界或无效")
        if not region.label or region.label in labels:
            raise ValueError("标注编号为空或重复")
        labels.add(region.label)
    with pymupdf.open() as doc:  # type: ignore[no-untyped-call]
        page = doc.new_page(width=width, height=height)
        page.insert_image(page.rect, stream=data)
        for region in regions:
            rect = pymupdf.Rect(region.bbox)  # type: ignore[no-untyped-call]
            page.draw_rect(rect, color=region.color, width=1.5)
            # 尽量把标签放在框外，贴近边缘时放回图内，避免遮挡结构主体。
            fontsize = min(12.0, height / 3, width / max(1, len(region.label)))
            label_width = pymupdf.get_text_length(region.label, fontsize=fontsize) + 4
            label_height = fontsize + 4
            x = max(0.0, min(rect.x0, width - label_width))
            y = rect.y0 - label_height if rect.y0 >= label_height else rect.y0
            y = max(0.0, min(y, height - label_height))
            page.draw_rect(
                pymupdf.Rect(x, y, min(width, x + label_width), y + label_height),  # type: ignore[no-untyped-call]
                color=region.color,
                fill=(1, 1, 1),
            )
            page.insert_text((x + 2, y + fontsize), region.label, fontsize=fontsize, color=region.color)
        return bytes(page.get_pixmap(alpha=False).tobytes("png"))
