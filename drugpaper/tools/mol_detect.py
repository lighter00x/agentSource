"""远程分子检测 Tool：单步 HTTP 协议（multipart 上传 → 同步返回检测框）。

定位与 ``mineru_parse`` 相同——只做协议适配：从 BlobStore 取图像字节，交给
YOLO 兼容的分子检测服务 ``POST /detect``，校验并透传检测结果；不解释检测
结果的业务语义（分子结构还原、框选裁剪等由调用方处理）。

典型调用链（后续编排的基础）：``lookup_figure``（PDF 版面图表 → blob_ref）→
``detect_molecules``（blob_ref → 检测框）→ 调用方基于坐标与置信度做后续工作。

真实服务（``yolo_service``，2026-12-02 核验 ``app.py`` / ``README.md``）的协议要点：
- ``POST /detect`` multipart 字段名 ``file``；可选查询参数 ``conf`` / ``iou`` / ``imgsz``；
- 服务配置 ``YOLO_API_KEY`` 时要求 ``X-API-Key`` 请求头；
- 响应 ``{width, height, detections: [...]}``，每项含 ``index`` / ``class_id`` /
  ``class_name`` / ``confidence`` / ``bbox_xyxy``（像素坐标）/
  ``bbox_xywh_normalized``（归一化 [x, y, w, h]）；
- 服务端限制：上传 10 MiB、约 2000 万像素；鉴权失败 401、图像非法 400、
  队列满 429、上传过大 413；
- ``GET /health`` 报告 ``status: starting | loading | ready``（懒加载窗口内请求会失败）。
"""

from __future__ import annotations

import math
from collections.abc import Callable
from typing import Any

import httpx2
from pydantic import BaseModel, Field

from drugpaper.storage.base import BlobNotFound, BlobStore, sniff_content_type
from drugpaper.tools.images import IMAGE_CONTENT_TYPES
from drugpaper.tools.protocol import Tool, ToolContext, ToolResult, tool

TOOL_NAME = "detect_molecules"
DEFAULT_REQUEST_TIMEOUT_S = 120.0
# 与服务端一致的上传上限（10 MiB）：超限在客户端提前显式失败，不发出请求。
# 像素上限（约 2000 万）需要解码图像才能判断，交给服务端校验（HTTP 400）。
MAX_IMAGE_BYTES = 10 * 1024 * 1024
# multipart 文件名后缀（服务用 Pillow 解码，后缀仅用于提示；嗅探出的 mime 才是权威）。
_MIME_EXT: dict[str, str] = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/gif": ".gif",
    "image/webp": ".webp",
}


class DetectMoleculesInput(BaseModel):
    blob_ref: str = Field(
        pattern=r"^[0-9a-f]{64}$",
        description="BlobStore 中图像的 SHA-256 内容引用；例如 lookup_figure 返回的 PDF 图表 blob_ref",
    )
    conf: float | None = Field(
        default=None, ge=0.0, le=1.0, description="置信度阈值，低于该值的检测被丢弃；省略用服务端默认"
    )
    iou: float | None = Field(default=None, ge=0.0, le=1.0, description="NMS 的 IoU 阈值；省略用服务端默认")
    imgsz: int | None = Field(
        default=None, ge=32, le=4096, description="推理输入尺寸（像素，宽=高）；省略用服务端默认"
    )


class MolDetectError(RuntimeError):
    """协议层错误；由工具内部转换为 ok=False，不依赖注册表的兜底转换。"""


def _finite(value: Any, what: str) -> float:
    """把 value 规约为有限浮点数；非法时显式抛错。"""
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise MolDetectError(f"{what} 必须是数字：{value!r}")
    result = float(value)
    if not math.isfinite(result):
        raise MolDetectError(f"{what} 必须是有限数字：{value!r}")
    return result


def _validate_bbox(values: Any, what: str) -> list[float]:
    if not isinstance(values, list) or len(values) != 4:
        raise MolDetectError(f"{what} 必须是 4 元数组：{values!r}")
    return [_finite(v, f"{what}[{i}]") for i, v in enumerate(values)]


def _validate_detection(item: Any, pos: int) -> dict[str, Any]:
    if not isinstance(item, dict):
        raise MolDetectError(f"detections[{pos}] 必须是对象")
    for key in ("index", "class_id"):
        value = item.get(key)
        if isinstance(value, bool) or not isinstance(value, int):
            raise MolDetectError(f"detections[{pos}].{key} 必须是整数：{value!r}")
    if not isinstance(item.get("class_name"), str):
        raise MolDetectError(f"detections[{pos}].class_name 必须是字符串")
    confidence = _finite(item.get("confidence"), f"detections[{pos}].confidence")
    if not 0.0 <= confidence <= 1.0:
        raise MolDetectError(f"detections[{pos}].confidence 超出 [0, 1]：{confidence}")
    xyxy = _validate_bbox(item.get("bbox_xyxy"), f"detections[{pos}].bbox_xyxy")
    if xyxy[2] < xyxy[0] or xyxy[3] < xyxy[1]:
        raise MolDetectError(f"detections[{pos}].bbox_xyxy 的 x2/y2 小于 x1/y1：{xyxy}")
    normalized = _validate_bbox(item.get("bbox_xywh_normalized"), f"detections[{pos}].bbox_xywh_normalized")
    for i, value in enumerate(normalized):
        if not 0.0 <= value <= 1.0:
            raise MolDetectError(f"detections[{pos}].bbox_xywh_normalized[{i}] 超出 [0, 1]：{value}")
    return item


def _positive_int(value: Any, what: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise MolDetectError(f"{what} 必须是正整数：{value!r}")
    return value


def _validate_payload(payload: Any) -> tuple[int, int, list[dict[str, Any]]]:
    """校验服务响应结构；任何不合法都显式抛错，不静默降级。"""
    if not isinstance(payload, dict):
        raise MolDetectError("检测响应必须是 JSON 对象")
    width = _positive_int(payload.get("width"), "检测响应的 width")
    height = _positive_int(payload.get("height"), "检测响应的 height")
    detections_raw = payload.get("detections")
    if not isinstance(detections_raw, list):
        raise MolDetectError("检测响应的 detections 必须是数组")
    detections = [_validate_detection(item, pos) for pos, item in enumerate(detections_raw)]
    return width, height, detections


def _error_detail(response: httpx2.Response) -> str:
    try:
        payload: Any = response.json()
    except ValueError:
        payload = None
    detail = payload.get("detail") if isinstance(payload, dict) else None
    if isinstance(detail, str):
        return detail[:200]
    return response.text[:200]


def molecule_detect_tool(
    blobs_for: Callable[[str], BlobStore],
    base_url: str,
    *,
    api_key: str | None = None,
    timeout_s: float = DEFAULT_REQUEST_TIMEOUT_S,
    transport: httpx2.AsyncBaseTransport | None = None,
) -> Tool:
    """构建绑定到 BlobStore 与服务地址的 detect_molecules 工具。

    ``blobs_for`` 按 ``user_id`` 返回对应的 BlobStore（图像与产物在同一用户存储下，
    ``lookup_figure`` / 版面图表的 blob_ref 可直接传入）；``api_key`` 在服务启用鉴权时
    必填；``transport`` 仅供测试注入。未配置地址时拒绝构建，让引用方显式失败。
    """
    if not base_url:
        raise ValueError("yolo_base_url 未配置，无法构建 detect_molecules 工具")

    @tool(
        TOOL_NAME,
        "对一张图像（按 blob_ref）执行分子结构检测，返回检测框列表：每项含类别 class_name、"
        "置信度 confidence、像素坐标 bbox_xyxy 与归一化坐标 bbox_xywh_normalized。"
        "典型用法：先用 lookup_figure 取得 PDF 图表区域的 blob_ref，再送入本工具检测。"
        "检测框是模型原始输出而非结论；结果不写入存储。会访问外部 HTTP 推理服务。",
        timeout_s=timeout_s + 10.0,  # 外层超时覆盖 HTTP 超时，避免 wait_for 提前终止丢失错误信息
        max_output_chars=8000,
        side_effect="external_model",
    )
    async def detect_molecules(ctx: ToolContext, args: DetectMoleculesInput) -> ToolResult:
        blobs = blobs_for(ctx.user_id)
        try:
            image = await blobs.get(args.blob_ref)
        except BlobNotFound:
            return ToolResult(ok=False, error=f"图像 blob 不存在：{args.blob_ref}")
        mime = sniff_content_type(image)
        if mime not in IMAGE_CONTENT_TYPES:
            return ToolResult(ok=False, error=f"blob 不是受支持的图像类型（检测到 {mime}）：{args.blob_ref}")
        if len(image) > MAX_IMAGE_BYTES:
            return ToolResult(
                ok=False,
                error=f"图像超过 {MAX_IMAGE_BYTES} 字节上限（实际 {len(image)} 字节）：{args.blob_ref}",
            )

        params: dict[str, float | int] = {
            name: value
            for name, value in (("conf", args.conf), ("iou", args.iou), ("imgsz", args.imgsz))
            if value is not None
        }
        filename = f"image{_MIME_EXT.get(mime, '.bin')}"
        headers = {"X-API-Key": api_key} if api_key else {}
        try:
            async with httpx2.AsyncClient(
                base_url=base_url.rstrip("/"),
                headers=headers,
                transport=transport,
                trust_env=False,
                timeout=timeout_s,
            ) as client:
                response = await client.post(
                    "/detect", files={"file": (filename, image, mime)}, params=params
                )
        except httpx2.RequestError as exc:  # 含 TimeoutException：网络层错误统一显式失败
            return ToolResult(ok=False, error=f"检测服务请求失败：{type(exc).__name__}: {exc}")
        if response.status_code >= 400:
            return ToolResult(
                ok=False,
                error=f"检测服务返回 HTTP {response.status_code}：{_error_detail(response)}",
            )
        try:
            payload: Any = response.json()
        except ValueError:
            return ToolResult(ok=False, error="检测服务返回的不是合法 JSON")
        try:
            width, height, detections = _validate_payload(payload)
        except MolDetectError as exc:
            return ToolResult(ok=False, error=str(exc))
        return ToolResult(
            ok=True,
            data={
                "source": {"blob_ref": args.blob_ref, "mime": mime, "bytes": len(image)},
                "width": width,
                "height": height,
                "detection_count": len(detections),
                "detections": detections,
                "notice": "检测框是模型原始输出而非结论；引用时用 blob_ref 与 bbox 坐标定位",
            },
            refs=[args.blob_ref],
        )

    return detect_molecules


__all__ = [
    "MAX_IMAGE_BYTES",
    "TOOL_NAME",
    "DetectMoleculesInput",
    "MolDetectError",
    "molecule_detect_tool",
]
