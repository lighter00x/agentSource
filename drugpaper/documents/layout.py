"""layout 合并块身份：与 web/lib/layout.ts 的过滤和编号契约保持一致。"""

from __future__ import annotations

import math
from typing import Any


def content_blocks(page: dict[str, Any]) -> list[dict[str, Any]]:
    """只取有效的顶层合并块，不展开子元素；空文本块也保留。"""
    result: list[dict[str, Any]] = []
    for block in page.get("para_blocks") or []:
        if not isinstance(block, dict) or not isinstance(block.get("type"), str):
            continue
        # 合并前元素仍保存在para_blocks中，但confirmed_index=null并以belong_to指向合并区域。
        if ("confirmed_index" in block and block["confirmed_index"] is None) or block.get(
            "belong_to"
        ) is not None:
            continue
        bbox = block.get("bbox")
        if not (
            isinstance(bbox, list)
            and len(bbox) == 4
            and all(
                isinstance(v, (float, int)) and not isinstance(v, bool) and math.isfinite(v) for v in bbox
            )
        ):
            continue
        result.append(block)
    return result


def image_path(block: dict[str, Any]) -> str | None:
    for key in ("merged_img_path", "img_path"):
        path = block.get(key)
        if isinstance(path, str) and path:
            return path
    return None


def page_size(page: dict[str, Any]) -> tuple[float, float]:
    size = page.get("page_size")
    if not (
        isinstance(size, list)
        and len(size) == 2
        and all(
            isinstance(v, (float, int)) and not isinstance(v, bool) and math.isfinite(v) and v > 0
            for v in size
        )
    ):
        raise ValueError("layout 页缺少有效 page_size，不能对齐区域")
    return float(size[0]), float(size[1])


def block_bbox(block: dict[str, Any]) -> tuple[float, float, float, float]:
    values = block["bbox"]
    return float(values[0]), float(values[1]), float(values[2]), float(values[3])


def display_location(page_idx: int, block_index: int) -> str:
    """用户页码1-based，区域号为原始0-based合并编号。"""
    return f"第 {page_idx + 1} 页 · 区域 {block_index}"


def indexed_blocks(page: dict[str, Any]) -> list[tuple[int, dict[str, Any]]]:
    result: list[tuple[int, dict[str, Any]]] = []
    seen: set[int] = set()
    valid = {id(b) for b in content_blocks(page)}
    for fallback, block in enumerate(page.get("para_blocks") or []):
        if id(block) not in valid:
            continue
        index = block.get("confirmed_index", fallback)
        if not isinstance(index, int) or isinstance(index, bool) or index < 0 or index in seen:
            raise ValueError("合并块 confirmed_index 无效或重复")
        seen.add(index)
        result.append((index, block))
    return result
