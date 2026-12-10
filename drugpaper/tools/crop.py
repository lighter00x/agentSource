"""图像区域裁剪 Tool：按 bbox 列表把一张图像切分为子图并写回 BlobStore。

串起分子链路的中间一环：``detect_molecules``（图表 → 检测框）→ **本工具**
（bbox → 子图 blob_ref）→ ``recognize_molecules``（子图 → E-SMILES）。

实现只依赖 PyMuPDF 的 Pixmap（与 ``pdf_pages`` Skill 同一图像库，主依赖已有）：
按行切片 ``samples`` 裁剪（1.28 的 Pixmap 无区域裁剪构造器），非 RGB 无 alpha
的输入先统一转 RGB；子图编码为 JPEG（RGB）或 PNG（带 alpha 时保真为 PNG）。

坐标语义：``bbox`` 为 ``[x0, y0, x1, y1]`` **像素坐标**（左上原点），与
``detect_molecules`` 返回的 ``bbox_xyxy`` 同一坐标系——同为对上传原图的检测。
注意 ``bbox_xywh_normalized`` 是归一化坐标，调用方需先乘以 width/height 还原
成像素坐标再传入。
"""

from __future__ import annotations

import math
from collections.abc import Callable
from typing import Any

import pymupdf
from pydantic import BaseModel, Field

from drugpaper.storage.base import BlobNotFound, BlobStore, sniff_content_type
from drugpaper.tools.images import IMAGE_CONTENT_TYPES
from drugpaper.tools.protocol import Tool, ToolContext, ToolResult, tool

TOOL_NAME = "crop_image_regions"
MAX_REGIONS = 32
# 单个子图允许的最小边长（像素）；过小的碎片区域显式拒绝，避免产出不可用子图。
MIN_REGION_PX = 4


class CropRegion(BaseModel):
    bbox: list[float] = Field(
        min_length=4,
        max_length=4,
        description="[x0, y0, x1, y1] 像素坐标（左上原点，与 detect_molecules 的 bbox_xyxy 同坐标系）",
    )
    label: str | None = Field(
        default=None, max_length=64, description="可选标签，原样透传到输出（如分子编号、来源检测 index）"
    )


class CropImageRegionsInput(BaseModel):
    blob_ref: str = Field(
        pattern=r"^[0-9a-f]{64}$",
        description="BlobStore 中源图像的 SHA-256 内容引用（如 detect_molecules 检测的那张图表）",
    )
    regions: list[CropRegion] = Field(
        min_length=1,
        max_length=MAX_REGIONS,
        description="裁剪区域列表；bbox 为像素坐标",
    )
    format: str = Field(
        default="jpeg",
        pattern="^(jpeg|png)$",
        description="子图编码格式：jpeg（默认）或 png",
    )


class CropImageError(RuntimeError):
    """裁剪层错误；由工具内部转换为 ok=False。"""


def _finite(value: Any, what: str) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise CropImageError(f"{what} 必须是数字：{value!r}")
    result = float(value)
    if not math.isfinite(result):
        raise CropImageError(f"{what} 必须是有限数字：{value!r}")
    return result


def _clamp_bbox(raw: list[float], width: int, height: int) -> tuple[int, int, int, int]:
    """校验并夹取 bbox：非法（负 / 逆序 / 退化）显式抛错，越界部分夹到图像边界。"""
    x0 = _finite(raw[0], "bbox[0]")
    y0 = _finite(raw[1], "bbox[1]")
    x1 = _finite(raw[2], "bbox[2]")
    y1 = _finite(raw[3], "bbox[3]")
    if x1 < x0 or y1 < y0:
        raise CropImageError(f"bbox 逆序（x1/y1 小于 x0/y0）：{raw}")
    # 夹取到图像边界（允许越界的检测框，只裁交集部分）
    x0, y0 = max(x0, 0.0), max(y0, 0.0)
    x1, y1 = min(x1, float(width)), min(y1, float(height))
    xi0, yi0, xi1, yi1 = int(math.floor(x0)), int(math.floor(y0)), int(math.ceil(x1)), int(math.ceil(y1))
    if xi1 - xi0 < MIN_REGION_PX or yi1 - yi0 < MIN_REGION_PX:
        raise CropImageError(
            f"裁剪区域过小（夹取后 {xi1 - xi0}×{yi1 - yi0} 像素，最小 {MIN_REGION_PX}）：{raw}"
        )
    return xi0, yi0, xi1, yi1


def _load_rgb(data: bytes) -> pymupdf.Pixmap:
    """解码为 RGB 无 alpha 的 Pixmap；非 RGB（CMYK 等）统一转换。

    pymupdf 的 Pixmap 构造器无类型标注，调用处用行内 ignore 压制 mypy 的
    ``no-untyped-call``（其余行为不变）。
    """
    try:
        pix = pymupdf.Pixmap(data)  # type: ignore[no-untyped-call]
    except Exception as exc:
        raise CropImageError(f"图像解码失败：{exc}") from exc
    if pix.n == 3 and not pix.alpha:
        return pix
    if pix.alpha or pix.n != 3:
        # CMYK → RGB 用转换构造器；带 alpha 的重采样到无 alpha（JPEG 不支持 alpha）
        try:
            if pix.alpha:
                pix2 = pymupdf.Pixmap(pymupdf.csRGB, pix)  # type: ignore[no-untyped-call]
                # 转换可能仍带 alpha（RGBA 源），再显式去 alpha
                if pix2.alpha:
                    return pymupdf.Pixmap(  # type: ignore[no-untyped-call]
                        pymupdf.csRGB, pix2.width, pix2.height, _strip_alpha_samples(pix2), False
                    )
                return pix2
            return pymupdf.Pixmap(pymupdf.csRGB, pix)  # type: ignore[no-untyped-call]
        except CropImageError:
            raise
        except Exception as exc:
            raise CropImageError(f"图像色彩转换失败：{exc}") from exc
    return pix


def _strip_alpha_samples(pix: pymupdf.Pixmap) -> bytes:
    """把 RGBA samples 的 alpha 通道剥掉，返回 RGB 行距紧凑的样本。"""
    n, stride, w, h = pix.n, pix.stride, pix.width, pix.height
    out = bytearray(w * h * 3)
    pos = 0
    for y in range(h):
        row = pix.samples[y * stride : y * stride + w * n]
        for i in range(0, w * n, n):
            out[pos : pos + 3] = row[i : i + 3]
            pos += 3
    return bytes(out)


def _crop(pix: pymupdf.Pixmap, box: tuple[int, int, int, int], fmt: str) -> tuple[bytes, int, int, str]:
    """按整数框裁剪 samples 并重新编码；返回 (字节, 宽, 高, content_type)。"""
    xi0, yi0, xi1, yi1 = box
    cw, ch = xi1 - xi0, yi1 - yi0
    n, stride = pix.n, pix.stride
    try:
        rows = b"".join(
            pix.samples[y * stride + xi0 * n : y * stride + (xi0 + cw) * n] for y in range(yi0, yi1)
        )
    except Exception as exc:  # noqa: BLE001 - 索引/内存异常统一转显式失败
        raise CropImageError(f"像素数据访问失败：{exc}") from exc
    if len(rows) != cw * ch * n:
        raise CropImageError("裁剪后的像素数据长度不符，图像可能已损坏")
    sub = pymupdf.Pixmap(pymupdf.csRGB, cw, ch, rows, False)  # type: ignore[no-untyped-call]
    if fmt == "png":
        return sub.tobytes("png"), cw, ch, "image/png"  # type: ignore[no-untyped-call]
    try:
        return sub.tobytes("jpg"), cw, ch, "image/jpeg"  # type: ignore[no-untyped-call]
    except Exception as exc:
        raise CropImageError(f"JPEG 编码失败：{exc}") from exc


def crop_image_regions_tool(blobs_for: Callable[[str], BlobStore]) -> Tool:
    """构建绑定到 BlobStore 的 crop_image_regions 工具（纯本地计算，无外部服务）。"""

    @tool(
        TOOL_NAME,
        "按像素坐标 bbox 列表把一张图像裁剪为多个子图，写回 BlobStore 并返回子图 blob_ref 列表。"
        "bbox 为 [x0,y0,x1,y1] 像素坐标（与 detect_molecules 的 bbox_xyxy 同坐标系；"
        "bbox_xywh_normalized 需先乘宽高还原为像素）。输出子图可直接送 recognize_molecules 识别。"
        "纯本地计算，不访问外部服务。",
        timeout_s=60,
        max_output_chars=4000,
        side_effect="write_fact",
    )
    async def crop_image_regions(ctx: ToolContext, args: CropImageRegionsInput) -> ToolResult:
        blobs = blobs_for(ctx.user_id)
        try:
            data = await blobs.get(args.blob_ref)
        except BlobNotFound:
            return ToolResult(ok=False, error=f"源图像 blob 不存在：{args.blob_ref}")
        mime = sniff_content_type(data)
        if mime not in IMAGE_CONTENT_TYPES:
            return ToolResult(ok=False, error=f"blob 不是受支持的图像类型（检测到 {mime}）：{args.blob_ref}")

        try:
            pix = _load_rgb(data)
        except CropImageError as exc:
            return ToolResult(ok=False, error=str(exc))

        cropped: list[dict[str, Any]] = []
        for pos, region in enumerate(args.regions):
            try:
                box = _clamp_bbox(region.bbox, pix.width, pix.height)
                data_out, cw, ch, out_type = _crop(pix, box, args.format)
            except CropImageError as exc:
                return ToolResult(ok=False, error=f"regions[{pos}]：{exc}")
            ref = await blobs.put(data_out, out_type)
            cropped.append(
                {
                    "index": pos,
                    "bbox": [box[0], box[1], box[2], box[3]],
                    "width": cw,
                    "height": ch,
                    "blob_ref": ref,
                    "content_type": out_type,
                    "label": region.label,
                }
            )
        return ToolResult(
            ok=True,
            data={
                "source": {"blob_ref": args.blob_ref, "mime": mime, "width": pix.width, "height": pix.height},
                "format": args.format,
                "cropped_count": len(cropped),
                "regions": cropped,
                "notice": "子图已写回 BlobStore，可直接作为 recognize_molecules 的输入",
            },
            refs=[item["blob_ref"] for item in cropped],
        )

    return crop_image_regions


__all__ = [
    "MAX_REGIONS",
    "MIN_REGION_PX",
    "TOOL_NAME",
    "CropImageError",
    "CropImageRegionsInput",
    "CropRegion",
    "crop_image_regions_tool",
]
