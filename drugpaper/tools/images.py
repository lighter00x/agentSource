"""图像加载工具：按 blob_ref 从 BlobStore 读取图像，交给运行时注入到下一轮模型输入。

OpenAI 协议下 role=tool 的内容只能是字符串，图像无法放在工具结果里。因此这个工具返回
``blob_ref`` 等元数据，运行时（``AgentRuntime._execute_tools``）看到成功结果后，
追加一条带 ``ImagePart(blob_ref=...)`` 的 user 消息。字节只在发请求前由 ImageResolver 取出。
"""

from __future__ import annotations

from collections.abc import Callable

from pydantic import BaseModel, Field

from drugpaper.gateway.base import ImagePart
from drugpaper.storage.base import BlobNotFound, BlobStore, is_valid_ref, sniff_content_type
from drugpaper.tools.protocol import Tool, ToolContext, ToolResult, tool

TOOL_NAME = "load_image"
IMAGE_CONTENT_TYPES = frozenset({"image/jpeg", "image/png", "image/gif", "image/webp"})
RESULT_KEY = "image"


class LoadImageInput(BaseModel):
    blob_ref: str = Field(pattern=r"^[0-9a-f]{64}$", description="BlobStore 中图像的 SHA-256 内容引用")


def image_from_tool_result(name: str, result: ToolResult) -> ImagePart | None:
    """从 load_image 或显式 context_image 工具结果取图像；显式契约无效时失败。

    只接受 64 位十六进制 ``blob_ref`` 和已知图像 MIME，防止工具结果被篡改后注入任意内容。
    """
    if not result.ok or not result.data:
        return None
    explicit = result.data.get("context_image") is True
    if name != TOOL_NAME and not explicit:
        return None
    image = result.data.get(RESULT_KEY)
    if not isinstance(image, dict):
        if explicit:
            raise ValueError("context_image 工具结果缺少 image 描述")
        return None
    ref = image.get("blob_ref")
    mime = image.get("mime")
    if not isinstance(ref, str) or not is_valid_ref(ref) or mime not in IMAGE_CONTENT_TYPES:
        if explicit:
            raise ValueError("context_image 工具结果的图像引用或 MIME 无效")
        return None
    if explicit and ref not in result.refs:
        raise ValueError("context_image 图像必须包含在本次工具结果 refs 中")
    return ImagePart(blob_ref=ref, mime=mime)


def load_image_tool(blobs_for: Callable[[str], BlobStore]) -> Tool:
    """构建绑定到 BlobStore 的 load_image 工具；``blobs_for`` 按 ``user_id`` 返回存储。"""

    @tool(
        TOOL_NAME,
        "把一张图像（按 blob_ref）加入下一轮对话上下文，供视觉模型查看。"
        "返回图像元数据；图像本身会作为附件出现在随后的消息里。只能读取已存在于 BlobStore 的图像。",
        timeout_s=30,
        max_output_chars=2000,
        side_effect="read",
    )
    async def load_image(ctx: ToolContext, args: LoadImageInput) -> ToolResult:
        blobs = blobs_for(ctx.user_id)
        try:
            data = await blobs.get(args.blob_ref)
        except BlobNotFound:
            return ToolResult(ok=False, error=f"图像 blob 不存在：{args.blob_ref}")
        mime = sniff_content_type(data)
        if mime not in IMAGE_CONTENT_TYPES:
            return ToolResult(ok=False, error=f"blob 不是受支持的图像类型（检测到 {mime}）：{args.blob_ref}")
        return ToolResult(
            ok=True,
            data={RESULT_KEY: {"blob_ref": args.blob_ref, "mime": mime}, "blob_ref": args.blob_ref},
            refs=[args.blob_ref],
        )

    return load_image


__all__ = ["TOOL_NAME", "image_from_tool_result", "load_image_tool"]
