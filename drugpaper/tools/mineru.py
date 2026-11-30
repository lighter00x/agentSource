"""远程文档解析 Tool：MinerU 兼容三步协议（提交 → 轮询 → 取结果）。

本模块只负责协议适配：把 BlobStore 中的 PDF 交给远程服务，取回产物并写回
BlobStore，返回 ``path → blob_ref`` 索引。它不解释任何产物的内容；版面结构、
块类型等语义由调用它的 Skill 处理。

真实服务（``/openapi.json``）确认的协议要点：
- ``POST /api/v1/tasks`` multipart 字段名 ``file``，返回 202 ``{task_id, status, ...}``；
- ``GET /api/v1/tasks/{id}`` 的 ``result`` 在成功时含 ``doc_out`` 与 ``files[{path, size_bytes}]``；
- ``GET /api/v1/tasks/{id}/result`` 默认即带内容（``include_content`` 不影响）：
  文本/JSON 用 ``content``，二进制用 ``content_base64``，``path`` 相对于 ``doc_out``。
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import re
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

import httpx2
import orjson
from pydantic import BaseModel, Field

from drugpaper.storage.base import BlobNotFound, BlobStore, sniff_content_type
from drugpaper.storage.documents import DocumentStore
from drugpaper.tools.protocol import Tool, ToolContext, ToolResult, tool

DEFAULT_POLL_TIMEOUT_S = 1200.0
DEFAULT_POLL_INTERVAL_S = 5.0
DEFAULT_SUBMIT_TIMEOUT_S = 60.0
DEFAULT_STATUS_TIMEOUT_S = 30.0
DEFAULT_RESULT_TIMEOUT_S = 120.0
# 单个产物的解码上限；服务端返回超大文件时显式失败，不静默吞掉。
MAX_FILE_BYTES = 256 * 1024 * 1024
# 产物相对路径允许的字符；含中文的路径会被拒绝，需要时再放宽。
# 产物路径中不允许出现的字符：控制字符（文件系统不允许，\x00 会截断 C 字符串）、
# 反斜杠（Windows 分隔符，跨平台歧义）、冒号（Windows 盘符，拼 URL 也有歧义）、
# Windows 保留字符（跨平台落盘会失败）。其余 Unicode 字符（含中文、日文等）一律放行。
_PATH_FORBIDDEN = re.compile(r"[\x00-\x1f\x7f\\:*?\"<>|]")


@dataclass(frozen=True)
class MineruTimeouts:
    """协议各阶段超时（秒）；``poll`` 是等待远端完成的总上限。"""

    poll: float = DEFAULT_POLL_TIMEOUT_S
    interval: float = DEFAULT_POLL_INTERVAL_S
    submit: float = DEFAULT_SUBMIT_TIMEOUT_S
    status: float = DEFAULT_STATUS_TIMEOUT_S
    result: float = DEFAULT_RESULT_TIMEOUT_S

    @property
    def wall(self) -> float:
        """Tool 外层总超时：覆盖最坏情况下的各阶段之和，避免轮询未结束就被 wait_for 终止。"""
        return self.poll + self.submit + self.result + 30.0


class MineruParseInput(BaseModel):
    pdf_blob_ref: str = Field(
        pattern=r"^[0-9a-f]{64}$", description="BlobStore 中 PDF 文件的 SHA-256 内容引用"
    )
    filename: str = Field(default="document.pdf", min_length=1, max_length=255, pattern=r".*\.pdf$")
    timeout_s: float | None = Field(
        default=None, ge=1.0, le=7200.0, description="轮询等待上限（秒）；省略时用服务配置"
    )


class MineruError(RuntimeError):
    """协议层错误；由 ToolRegistry 统一转换为 ok=False。"""


@asynccontextmanager
async def _open_client(
    base_url: str, transport: httpx2.AsyncBaseTransport | None
) -> AsyncIterator[httpx2.AsyncClient]:
    async with httpx2.AsyncClient(base_url=base_url, transport=transport, trust_env=False) as client:
        yield client


def _validate_path(path: Any) -> str:
    """校验服务端返回的产物路径：必须是干净的相对路径，防止拼进 /download URL 或落盘时穿越。

    拒绝：绝对路径、空段 / ``.`` / ``..`` 段，以及控制字符、反斜杠、冒号和 Windows 保留字符
    （见 ``_PATH_FORBIDDEN``）。其余 Unicode 字符（中文、日文、空格、括号等）一律放行。
    """
    if not isinstance(path, str) or not path:
        raise MineruError(f"files[] 元素缺少合法 path：{path!r}")
    if path.startswith("/") or _PATH_FORBIDDEN.search(path):
        raise MineruError(f"files[] 含非法 path：{path!r}")
    if any(seg in ("", ".", "..") for seg in path.split("/")):
        raise MineruError(f"files[] 含非法 path：{path!r}")
    return path


def _decode_file_entry(entry: dict[str, Any]) -> tuple[bytes | None, bool]:
    """按三种格式之一把 files[] 元素解码为字节。

    返回 ``(数据, 字节数可校验)``；数据为 None 表示要走 /download。
    ``content`` 给的是解析后的 JSON 对象而非原始字节，重新序列化后长度必然与服务端
    磁盘文件不同，因此只有 ``content_base64`` 路径可以按 ``size_bytes`` 校验。
    """
    if "content" in entry:
        content = entry["content"]
        if isinstance(content, dict | list):
            return orjson.dumps(content), False
        return str(content).encode("utf-8"), False
    if "content_base64" in entry:
        encoded = entry["content_base64"]
        if not isinstance(encoded, str):
            raise MineruError("files[] 的 content_base64 必须是字符串")
        try:
            return base64.b64decode(encoded, validate=True), True
        except (binascii.Error, ValueError) as exc:
            raise MineruError(f"产物 {entry.get('path')!r} 的 base64 解码失败：{exc}") from exc
    return None, False


def _content_type_for(path: str, data: bytes) -> str:
    lower = path.lower()
    if lower.endswith(".md"):
        return "text/markdown"
    if lower.endswith(".json"):
        return "application/json"
    if lower.endswith(".html") or lower.endswith(".htm"):
        return "text/html"
    return sniff_content_type(data)


async def _submit(client: httpx2.AsyncClient, pdf: bytes, filename: str, *, timeout_s: float) -> str:
    response = await client.post(
        "/api/v1/tasks",
        files={"file": (filename, pdf, "application/pdf")},
        timeout=timeout_s,
    )
    if response.status_code not in (200, 202):
        raise MineruError(f"提交失败 [{response.status_code}]：{response.text[:300]}")
    try:
        task_id: str = response.json()["task_id"]
    except (ValueError, KeyError, TypeError) as exc:
        raise MineruError("提交响应缺少 task_id") from exc
    if not isinstance(task_id, str) or not task_id:
        raise MineruError("提交响应的 task_id 非法")
    return task_id


async def _wait(
    client: httpx2.AsyncClient,
    task_id: str,
    *,
    timeout_s: float,
    interval_s: float,
    status_timeout_s: float,
) -> dict[str, Any]:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout_s
    while True:
        response = await client.get(f"/api/v1/tasks/{task_id}", timeout=status_timeout_s)
        if response.status_code != 200:
            raise MineruError(f"查询任务状态失败 [{response.status_code}]：{response.text[:300]}")
        try:
            data: dict[str, Any] = response.json()
            status = data["status"]
        except (ValueError, KeyError, TypeError) as exc:
            raise MineruError("任务状态响应无法解析") from exc
        if status == "succeeded":
            if not isinstance(data.get("result"), dict):
                raise MineruError("任务成功但响应缺少 result 对象")
            return data
        if status == "failed":
            raise MineruError(f"任务失败：{data.get('error') or '服务端未给出原因'}")
        if loop.time() >= deadline:
            # 不抛 TimeoutError：它会被 ToolRegistry 的 wait_for 混同为外层超时，丢失任务上下文。
            raise MineruError(f"任务 {task_id} 在 {timeout_s:.0f}s 内未完成（当前状态 {status}）")
        await asyncio.sleep(interval_s)


async def _download(client: httpx2.AsyncClient, task_id: str, rel_path: str, *, timeout_s: float) -> bytes:
    # 每一段单独 quote（safe=""），保留 / 作为分隔符；中文、空格等会被百分号编码
    encoded = "/".join(quote(seg, safe="") for seg in rel_path.split("/"))
    response = await client.get(f"/api/v1/tasks/{task_id}/download/{encoded}", timeout=timeout_s)
    if response.status_code != 200:
        raise MineruError(f"下载产物失败 [{response.status_code}]：{rel_path}")
    return response.content


async def _ingest(
    client: httpx2.AsyncClient,
    task_id: str,
    entries: list[Any],
    blobs: BlobStore,
    *,
    download_timeout_s: float,
    documents: DocumentStore | None = None,
    doc_id: str = "",
) -> tuple[list[dict[str, Any]], list[str]]:
    """把产物写回 BlobStore（权威），并可选地按原始层级写一份目录视图。

    返回 ``(索引, warnings)``。目录写入失败不中断：目录只是视图，BlobStore 已有完整数据。
    """
    ingested: list[dict[str, Any]] = []
    warnings: list[str] = []
    seen: set[str] = set()
    for entry in entries:
        if not isinstance(entry, dict):
            raise MineruError("files[] 元素必须是对象")
        path = _validate_path(entry.get("path"))
        if path in seen:
            raise MineruError(f"files[] 中 path 重复：{path!r}")
        seen.add(path)
        data, exact_size = _decode_file_entry(entry)
        if data is None:
            data = await _download(client, task_id, path, timeout_s=download_timeout_s)
            exact_size = True
        if len(data) > MAX_FILE_BYTES:
            raise MineruError(f"产物 {path!r} 超过 {MAX_FILE_BYTES} 字节上限")
        # 二进制路径的字节数可精确校验，防止 base64 截断等静默损坏。
        declared = entry.get("size_bytes")
        if (
            exact_size
            and isinstance(declared, int)
            and not isinstance(declared, bool)
            and declared != len(data)
        ):
            raise MineruError(f"产物 {path!r} 大小不符：服务端声明 {declared}，实际解码 {len(data)} 字节")
        content_type = _content_type_for(path, data)
        ref = await blobs.put(data, content_type)
        item: dict[str, Any] = {
            "path": path,
            "blob_ref": ref,
            "bytes": len(data),
            "content_type": content_type,
        }
        if documents is not None:
            try:
                item["local_path"] = await documents.write(doc_id, path, data)
            except Exception as exc:  # noqa: BLE001 - 目录是视图，失败只记 warning
                warnings.append(f"目录视图写入失败（BlobStore 已有完整数据）：{path}：{exc}")
        ingested.append(item)
    return ingested, warnings


def mineru_parse_tool(
    blobs_for: Callable[[str], BlobStore],
    base_url: str,
    *,
    documents_for: Callable[[str], DocumentStore | None] | None = None,
    timeouts: MineruTimeouts | None = None,
    transport: httpx2.AsyncBaseTransport | None = None,
) -> Tool:
    """构建绑定到 BlobStore 与服务地址的 mineru_parse 工具。

    ``blobs_for`` 按 ``user_id`` 返回对应的 BlobStore；``documents_for`` 可选，按 ``user_id``
    返回目录视图（未配置时返回 None）；``transport`` 仅供测试注入。
    """
    if not base_url:
        raise ValueError("mineru_base_url 未配置，无法构建 mineru_parse 工具")
    t = timeouts or MineruTimeouts()

    @tool(
        "mineru_parse",
        "把 BlobStore 中的 PDF 提交给远程文档解析服务（MinerU 兼容），轮询至完成后把全部产物写回 "
        "BlobStore 并返回 path → blob_ref 索引；配置了目录视图时同时按原始层级存放。"
        "会访问外部 HTTP 服务并写入存储；不解释产物内容。",
        timeout_s=t.wall,
        max_output_chars=20000,
        side_effect="external_model",
    )
    async def mineru_parse(ctx: ToolContext, args: MineruParseInput) -> ToolResult:
        blobs = blobs_for(ctx.user_id)
        try:
            pdf = await blobs.get(args.pdf_blob_ref)
        except BlobNotFound:
            return ToolResult(ok=False, error=f"PDF blob 不存在：{args.pdf_blob_ref}")
        if not pdf.startswith(b"%PDF-"):
            return ToolResult(ok=False, error=f"blob 不是 PDF 文件：{args.pdf_blob_ref}")

        # 目录按 PDF 内容哈希分：同一篇 PDF 多次解析落到同一处，自然幂等。
        documents = documents_for(ctx.user_id) if documents_for is not None else None
        doc_id = args.pdf_blob_ref[:16]
        poll_timeout = args.timeout_s if args.timeout_s is not None else t.poll
        base = base_url.rstrip("/")
        warnings: list[str] = []
        async with _open_client(base, transport) as client:
            task_id = await _submit(client, pdf, args.filename, timeout_s=t.submit)
            data = await _wait(
                client,
                task_id,
                timeout_s=poll_timeout,
                interval_s=t.interval,
                status_timeout_s=t.status,
            )
            response = await client.get(f"/api/v1/tasks/{task_id}/result", timeout=t.result)
            if response.status_code != 200:
                raise MineruError(f"获取任务结果失败 [{response.status_code}]：{response.text[:300]}")
            try:
                body: dict[str, Any] = response.json()
            except ValueError as exc:
                raise MineruError("任务结果响应不是合法 JSON") from exc
            files = body.get("files", [])
            if not isinstance(files, list):
                raise MineruError("任务结果的 files 字段必须是数组")
            ingested, warnings = await _ingest(
                client,
                task_id,
                files,
                blobs,
                download_timeout_s=t.result,
                documents=documents,
                doc_id=doc_id,
            )

        doc_out = body.get("doc_out") or data["result"].get("doc_out")
        result: dict[str, Any] = {
            "task_id": task_id,
            # /result 顶层 doc_out 比 result.doc_out 更可靠；两者都缺时为 None
            "doc_out": doc_out,
            "source": {"pdf_blob_ref": args.pdf_blob_ref, "filename": args.filename},
            "files": ingested,
        }
        if documents is not None:
            record = {
                "task_id": task_id,
                "doc_out": doc_out,
                "source": {"pdf_blob_ref": args.pdf_blob_ref, "filename": args.filename},
                "files": ingested,
            }
            try:
                await documents.append_index(doc_id, record)
                result["local_dir"] = documents.describe(doc_id)
            except Exception as exc:  # noqa: BLE001 - 目录是视图，失败只记 warning
                warnings.append(f"index.json 写入失败：{exc}")
        if warnings:
            result["warnings"] = warnings
        return ToolResult(
            ok=True,
            data=result,
            refs=[item["blob_ref"] for item in ingested],
        )

    return mineru_parse
