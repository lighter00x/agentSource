"""crop_image_regions Tool：bbox 裁剪、子图写回 BlobStore、显式失败路径。

用 pymupdf 构造确定性测试图像（不读磁盘 fixture），断言裁剪像素内容的正确性。
"""

from __future__ import annotations

import pymupdf
import pytest

from drugpaper.gateway.base import ToolCall
from drugpaper.storage.memory import MemoryBlobStore
from drugpaper.tools.crop import crop_image_regions_tool
from drugpaper.tools.protocol import ToolContext
from drugpaper.tools.registry import ToolRegistry

# 32×16 RGB 测试图：每行填充不同灰度值，用于验证裁剪内容与位置
W, H = 32, 16
JPEG_BYTES = b"\xff\xd8\xff\xe0" + b"\x00" * 64
PDF_BYTES = b"%PDF-1.4\n%fake pdf for tests\n%%EOF\n"


def _test_image_jpeg() -> bytes:
    """构造确定性测试图：上 8 行 0 灰度、下 8 行 128 灰度，编码 JPEG。"""
    samples = bytearray()
    for y in range(H):
        gray = (y // 8) * 128  # y<8→0, y≥8→128
        samples += bytes((min(gray, 255),) * 3) * W
    pix = pymupdf.Pixmap(pymupdf.csRGB, W, H, bytes(samples), False)
    return pix.tobytes("jpg")


def _test_image_png() -> bytes:
    samples = bytearray()
    for y in range(H):
        gray = (y // 8) * 128
        samples += bytes((min(gray, 255),) * 3) * W
    pix = pymupdf.Pixmap(pymupdf.csRGB, W, H, bytes(samples), False)
    return pix.tobytes("png")


def _invoke(registry: ToolRegistry, args: dict) -> object:
    call = ToolCall(id="call_1", name="crop_image_regions", arguments=args)
    return registry.invoke(
        ToolContext(run_id="run_crop", trace_id="trace_crop"),
        call,
        allowed={"crop_image_regions"},
    )


def _registry(blobs: MemoryBlobStore) -> ToolRegistry:
    return ToolRegistry([crop_image_regions_tool(lambda _u: blobs)])


# ---------------------------------------------------------------- 正常路径


async def test_happy_path_crops_and_stores() -> None:
    blobs = MemoryBlobStore()
    ref = await blobs.put(_test_image_jpeg())
    result = await _invoke(
        _registry(blobs),
        {
            "blob_ref": ref,
            "regions": [
                {"bbox": [0, 0, 32, 8], "label": "molecule-0"},
                {"bbox": [0, 8, 32, 16], "label": "molecule-1"},
            ],
        },
    )
    assert result.ok is True, result.error
    data = result.data
    assert data["source"]["blob_ref"] == ref
    assert data["source"]["width"] == W and data["source"]["height"] == H
    assert data["cropped_count"] == 2
    r0, r1 = data["regions"]
    assert r0["width"] == 32 and r0["height"] == 8
    assert r0["label"] == "molecule-0"
    assert r0["content_type"] == "image/jpeg"
    # 两个子图内容不同（上黑下灰）
    d0 = await blobs.get(r0["blob_ref"])
    d1 = await blobs.get(r1["blob_ref"])
    assert d0 != d1
    assert pymupdf.Pixmap(d0).width == 32
    # refs 与子图一一对应
    assert result.refs == [r0["blob_ref"], r1["blob_ref"]]


async def test_png_format_output() -> None:
    blobs = MemoryBlobStore()
    ref = await blobs.put(_test_image_png())
    result = await _invoke(
        _registry(blobs),
        {"blob_ref": ref, "regions": [{"bbox": [0, 0, 16, 16]}], "format": "png"},
    )
    assert result.ok is True, result.error
    region = result.data["regions"][0]
    assert region["content_type"] == "image/png"
    # PNG 无损：裁剪内容可精确读回像素
    sub = pymupdf.Pixmap(await blobs.get(region["blob_ref"]))
    assert sub.width == 16 and sub.height == 16
    # 上半 0 灰度、下半 128：行 0 全黑、行 15 全 128
    n, stride = sub.n, sub.stride
    row0 = sub.samples[0:16]
    row15 = sub.samples[15 * stride : 15 * stride + 16 * n]
    assert row0[0] == 0
    assert row15[0] == 128


async def test_rgba_png_source_strips_alpha() -> None:
    """带 alpha 的 PNG 输入（RGBA）能正常裁剪并输出 JPEG/PNG（alpha 被剥离）。"""
    blobs = MemoryBlobStore()
    rgba = pymupdf.Pixmap(pymupdf.csRGB, 20, 20, bytes(20 * 20 * 4), True)
    ref = await blobs.put(rgba.tobytes("png"))
    result = await _invoke(
        _registry(blobs),
        {"blob_ref": ref, "regions": [{"bbox": [0, 0, 10, 10]}], "format": "png"},
    )
    assert result.ok is True, result.error
    region = result.data["regions"][0]
    sub = pymupdf.Pixmap(await blobs.get(region["blob_ref"]))
    assert sub.width == 10 and sub.height == 10


async def test_bbox_clamped_to_image_bounds() -> None:
    """越界 bbox 被夹取到图像边界的交集（不报错，检测框轻微越界是常态）。"""
    blobs = MemoryBlobStore()
    ref = await blobs.put(_test_image_png())
    result = await _invoke(
        _registry(blobs),
        {"blob_ref": ref, "regions": [{"bbox": [-10, -10, 999, 999]}]},
    )
    assert result.ok is True, result.error
    region = result.data["regions"][0]
    assert region["bbox"] == [0, 0, 32, 16]
    assert region["width"] == 32 and region["height"] == 16


# ---------------------------------------------------------------- 显式失败


async def test_missing_blob_fails_explicitly() -> None:
    blobs = MemoryBlobStore()
    result = await _invoke(_registry(blobs), {"blob_ref": "0" * 64, "regions": [{"bbox": [0, 0, 8, 8]}]})
    assert result.ok is False
    assert "不存在" in (result.error or "")


async def test_non_image_blob_is_rejected() -> None:
    blobs = MemoryBlobStore()
    ref = await blobs.put(PDF_BYTES)
    result = await _invoke(_registry(blobs), {"blob_ref": ref, "regions": [{"bbox": [0, 0, 8, 8]}]})
    assert result.ok is False
    assert "图像" in (result.error or "")


async def test_reversed_bbox_fails_explicitly() -> None:
    blobs = MemoryBlobStore()
    ref = await blobs.put(_test_image_png())
    result = await _invoke(
        _registry(blobs),
        {"blob_ref": ref, "regions": [{"bbox": [10, 10, 0, 8]}]},
    )
    assert result.ok is False
    assert "逆序" in (result.error or "")


async def test_degenerate_and_oversize_regions_fail() -> None:
    blobs = MemoryBlobStore()
    ref = await blobs.put(_test_image_png())
    # 夹取后区域过小
    result = await _invoke(
        _registry(blobs),
        {"blob_ref": ref, "regions": [{"bbox": [0, 0, 2, 2]}]},
    )
    assert result.ok is False
    assert "过小" in (result.error or "")
    # 完全在图外
    result = await _invoke(
        _registry(blobs),
        {"blob_ref": ref, "regions": [{"bbox": [100, 100, 110, 110]}]},
    )
    assert result.ok is False


@pytest.mark.parametrize(
    "bbox",
    [
        [0, 0, "abc", 8],  # 无法 coerce 的字符串 → Schema 拒绝
        [0, 0, 8],  # 长度不符 → Schema 拒绝
    ],
)
async def test_bad_bbox_values_fail_explicitly(bbox: list) -> None:
    blobs = MemoryBlobStore()
    ref = await blobs.put(_test_image_png())
    result = await _invoke(_registry(blobs), {"blob_ref": ref, "regions": [{"bbox": bbox}]})
    assert result.ok is False
    assert result.error


async def test_nan_bbox_fails_via_direct_construction() -> None:
    """NaN/Inf 不可经 JSON 表达，直接以模型实例构造绕过 Schema，验证 _finite 守卫。"""
    from drugpaper.tools.crop import CropImageRegionsInput, CropRegion

    blobs = MemoryBlobStore()
    ref = await blobs.put(_test_image_png())
    args = CropImageRegionsInput(
        blob_ref=ref,
        regions=[CropRegion(bbox=[0.0, 0.0, float("nan"), 8.0])],
    )
    tool_obj = crop_image_regions_tool(lambda _u: blobs)
    result = await tool_obj.run(ToolContext(run_id="run_crop", trace_id="trace_crop"), args)
    assert result.ok is False
    assert "有限数字" in (result.error or "")


async def test_empty_regions_list_rejected_by_schema() -> None:
    blobs = MemoryBlobStore()
    ref = await blobs.put(_test_image_png())
    result = await _invoke(_registry(blobs), {"blob_ref": ref, "regions": []})
    assert result.ok is False


async def test_too_many_regions_rejected_by_schema() -> None:
    blobs = MemoryBlobStore()
    ref = await blobs.put(_test_image_png())
    result = await _invoke(
        _registry(blobs),
        {"blob_ref": ref, "regions": [{"bbox": [0, 0, 8, 8]}] * 33},
    )
    assert result.ok is False


async def test_partial_failure_keeps_prior_uploads_explicit() -> None:
    """第 2 个区域非法时整次失败并显式报错（第 1 个已写回的子图留在存储中是幂等副作用）。"""
    blobs = MemoryBlobStore()
    ref = await blobs.put(_test_image_png())
    result = await _invoke(
        _registry(blobs),
        {
            "blob_ref": ref,
            "regions": [
                {"bbox": [0, 0, 8, 8]},
                {"bbox": [10, 10, 5, 8]},  # 逆序
            ],
        },
    )
    assert result.ok is False
    assert "regions[1]" in (result.error or "")
    assert "逆序" in (result.error or "")


async def test_whitelist_denies_unlisted_tool() -> None:
    blobs = MemoryBlobStore()
    ref = await blobs.put(_test_image_png())
    call = ToolCall(
        id="call_1",
        name="crop_image_regions",
        arguments={"blob_ref": ref, "regions": [{"bbox": [0, 0, 8, 8]}]},
    )
    registry = _registry(blobs)
    result = await registry.invoke(
        ToolContext(run_id="run_crop", trace_id="trace_crop"),
        call,
        allowed={"other_tool"},
    )
    assert result.ok is False
