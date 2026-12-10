"""远程分子识别 Tool：MolParser 兼容单步协议（multipart 上传 → 同步返回识别结果）。

定位与 ``mineru_parse`` / ``detect_molecules`` 相同——只做协议适配：从 BlobStore 取
图像字节，提交 ``POST /recognize``，校验并透传识别结果；不解释结果的业务语义
（Markush 替换、分子拼接由调用方处理）。

典型调用链（后续编排的基础）：``detect_molecules``（图表 blob_ref → 检测框）→
本工具（整图或裁剪子图 blob_ref → E-SMILES）→ 调用方基于 ``esmi`` 做拼接与展开。

真实服务客户端（``molparser/client.py``，2026-12-02 核验）的协议要点：
- ``POST /recognize``：multipart 字段名 ``files``（可多张），表单字段
  ``rec_only``（``"true"``/``"false"``；true 仅整图识别每图 1 条结果，false 先
  MolDet 检测再逐框识别，一图可出多条带 ``bbox``/``confidence`` 的结果）；
- 响应 ``{results: [...]}``，每项字段：``source`` / ``input_index`` / ``page_index`` /
  ``bbox`` / ``confidence`` / ``raw_caption`` / ``caption`` / ``smi`` / ``esmi`` /
  ``cxsmiles`` / ``markush`` / ``sru`` / ``groups``；
- ★ ``esmi`` 是 E-SMILES（``"<SMILES><sep><标注>"``，含 Markush 变量），是后续
  ``substitute_markush`` 分子拼接的原料；提取回退链（与服务端一致）：
  ``esmi`` 非空 → ``caption`` → ``raw_caption``；
- ``GET /health`` 报告 GPU / 队列 / 批处理统计（本工具不依赖）。
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import httpx2
from pydantic import BaseModel, Field

from drugpaper.storage.base import BlobNotFound, BlobStore, sniff_content_type
from drugpaper.tools.images import IMAGE_CONTENT_TYPES
from drugpaper.tools.protocol import Tool, ToolContext, ToolResult, tool

TOOL_NAME = "recognize_molecules"
DEFAULT_REQUEST_TIMEOUT_S = 60.0
# 与 detect_molecules 一致的单图上限；MolParser 服务端未见明示限制，客户端预检超限
# 显式失败，避免发出注定被拒/超时的请求。
MAX_IMAGE_BYTES = 10 * 1024 * 1024
# multipart 字段名（与 molparser/client.py 的 recognize_files 一致：files）
_MIME_EXT: dict[str, str] = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/gif": ".gif",
    "image/webp": ".webp",
}


class RecognizeMoleculesInput(BaseModel):
    blob_refs: list[str] = Field(
        min_length=1,
        max_length=16,
        description="BlobStore 中图像的 SHA-256 内容引用列表（如 detect_molecules 检出的图表/子图区域）；最多 16 张",
    )
    rec_only: bool = Field(
        default=True,
        description="True 仅整图识别（每图 1 条结果，无 bbox）；False 先检测分子框再逐框识别（一图可出多条带 bbox/confidence 的结果）",
    )


class MolRecognizeError(RuntimeError):
    """协议层错误；由工具内部转换为 ok=False，不依赖注册表的兜底转换。"""


def _extract_esmi(record: dict[str, Any], where: str) -> str:
    """按服务端一致的回退链取 E-SMILES：esmi → caption → raw_caption。

    三者全空时显式抛错——识别结果拿不到任何结构文本属于必须暴露的失败，
    不能静默丢条目或降级为空串。
    """
    for field in ("esmi", "caption", "raw_caption"):
        value = record.get(field)
        if isinstance(value, str) and value.strip():
            return value.strip()
    raise MolRecognizeError(f"{where} 的 esmi/caption/raw_caption 全为空，无法提取 E-SMILES")


def _validate_record(item: Any, pos: int) -> dict[str, Any]:
    if not isinstance(item, dict):
        raise MolRecognizeError(f"results[{pos}] 必须是对象")
    # esmi 回退链存在性校验（值本身的语义由调用方解释）
    _extract_esmi(item, f"results[{pos}]")
    index = item.get("input_index")
    if isinstance(index, bool) or not isinstance(index, int) or index < 0:
        raise MolRecognizeError(f"results[{pos}].input_index 必须是非负整数：{index!r}")
    for key in ("smi", "cxsmiles", "caption", "raw_caption", "esmi", "groups"):
        value = item.get(key)
        if value is not None and not isinstance(value, str):
            raise MolRecognizeError(f"results[{pos}].{key} 必须是字符串或 null：{value!r}")
    for key in ("markush", "sru"):
        value = item.get(key)
        if value is not None and not isinstance(value, bool):
            raise MolRecognizeError(f"results[{pos}].{key} 必须是布尔或 null：{value!r}")
    bbox = item.get("bbox")
    if bbox is not None and (not isinstance(bbox, list) or len(bbox) != 4):
        raise MolRecognizeError(f"results[{pos}].bbox 必须是 4 元数组或 null：{bbox!r}")
    return item


def _validate_payload(payload: Any) -> list[dict[str, Any]]:
    if not isinstance(payload, dict):
        raise MolRecognizeError("识别响应必须是 JSON 对象")
    results = payload.get("results")
    if not isinstance(results, list):
        raise MolRecognizeError("识别响应的 results 必须是数组")
    if not results:
        raise MolRecognizeError("识别响应的 results 为空：服务未返回任何识别结果")
    return [_validate_record(item, pos) for pos, item in enumerate(results)]


def _error_detail(response: httpx2.Response) -> str:
    try:
        payload: Any = response.json()
    except ValueError:
        payload = None
    detail = payload.get("detail") if isinstance(payload, dict) else None
    if isinstance(detail, str):
        return detail[:200]
    return response.text[:200]


def molecule_recognize_tool(
    blobs_for: Callable[[str], BlobStore],
    base_url: str,
    *,
    timeout_s: float = DEFAULT_REQUEST_TIMEOUT_S,
    transport: httpx2.AsyncBaseTransport | None = None,
) -> Tool:
    """构建绑定到 BlobStore 与服务地址的 recognize_molecules 工具。

    ``blobs_for`` 按 ``user_id`` 返回对应的 BlobStore（图像与检测产物在同一用户
    存储下，``detect_molecules`` 场景的裁剪子图 / 整图 blob_ref 可直接传入）；
    ``transport`` 仅供测试注入。未配置地址时拒绝构建，让引用方显式失败。
    """
    if not base_url:
        raise ValueError("molparser_base_url 未配置，无法构建 recognize_molecules 工具")

    @tool(
        TOOL_NAME,
        "识别图像中的分子结构并返回结构化表示：每条结果含标准 SMILES（smi）、"
        "E-SMILES（esmi，'骨架<sep>Markush 标注'，含 R 基团变量，是后续分子拼接的原料）、"
        "CXSMILES（cxsmiles）、是否 Markush 通式/重复单元（markush/sru）与标注（groups）。"
        "输入为图像 blob_ref 列表（与 detect_molecules 衔接）；rec_only=false 时先检测分子框"
        "再逐框识别，结果带 bbox/confidence。识别结果由模型输出，非人工确认的事实。",
        timeout_s=timeout_s + 10.0,  # 外层超时覆盖 HTTP 超时，避免 wait_for 提前终止丢失错误信息
        max_output_chars=12000,
        side_effect="external_model",
    )
    async def recognize_molecules(ctx: ToolContext, args: RecognizeMoleculesInput) -> ToolResult:
        blobs = blobs_for(ctx.user_id)
        images: list[tuple[str, bytes, str]] = []
        seen: dict[str, int] = {}  # blob_ref → input_index（重复引用合并上传一次）
        for ref in args.blob_refs:
            if ref in seen:
                continue
            try:
                image = await blobs.get(ref)
            except BlobNotFound:
                return ToolResult(ok=False, error=f"图像 blob 不存在：{ref}")
            mime = sniff_content_type(image)
            if mime not in IMAGE_CONTENT_TYPES:
                return ToolResult(ok=False, error=f"blob 不是受支持的图像类型（检测到 {mime}）：{ref}")
            if len(image) > MAX_IMAGE_BYTES:
                return ToolResult(
                    ok=False,
                    error=f"图像超过 {MAX_IMAGE_BYTES} 字节上限（实际 {len(image)} 字节）：{ref}",
                )
            seen[ref] = len(seen)
            images.append((f"image{_MIME_EXT.get(mime, '.bin')}", image, mime))

        files = [("files", part) for part in images]
        data = {"rec_only": "true" if args.rec_only else "false"}
        try:
            async with httpx2.AsyncClient(
                base_url=base_url.rstrip("/"),
                transport=transport,
                trust_env=False,
                timeout=timeout_s,
            ) as client:
                response = await client.post("/recognize", files=files, data=data)
        except httpx2.RequestError as exc:  # 含 TimeoutException：网络层错误统一显式失败
            return ToolResult(ok=False, error=f"识别服务请求失败：{type(exc).__name__}: {exc}")
        if response.status_code >= 400:
            return ToolResult(
                ok=False,
                error=f"识别服务返回 HTTP {response.status_code}：{_error_detail(response)}",
            )
        try:
            payload: Any = response.json()
        except ValueError:
            return ToolResult(ok=False, error="识别服务返回的不是合法 JSON")
        try:
            results = _validate_payload(payload)
        except MolRecognizeError as exc:
            return ToolResult(ok=False, error=str(exc))

        esmiles = [_extract_esmi(r, "results") for r in results]
        return ToolResult(
            ok=True,
            data={
                "source": {
                    "blob_refs": list(args.blob_refs),
                    "unique_uploaded": len(images),
                    "rec_only": args.rec_only,
                },
                "result_count": len(results),
                "results": results,
                "esmiles": esmiles,
                "notice": "识别结果由模型输出而非事实；esmi 是 Markush 拼接原料（骨架<sep>标注）",
            },
            refs=list(seen),  # refs 与实际上传的图像一一对应（重复引用只报一次）
        )

    return recognize_molecules


__all__ = [
    "MAX_IMAGE_BYTES",
    "TOOL_NAME",
    "MolRecognizeError",
    "RecognizeMoleculesInput",
    "molecule_recognize_tool",
]
