"""ImageResolver 的默认实现：按 ``blob_ref`` 从 BlobStore 取字节，转为 ``data_b64``。

字节只在发请求前取一次；checkpoint 和消息里始终只存 ``blob_ref``。
"""

from __future__ import annotations

import base64
from collections.abc import Callable

from drugpaper.agent.state import AgentState
from drugpaper.gateway.base import ImagePart
from drugpaper.storage.base import BlobStore, sniff_content_type


class BlobStoreImageResolver:
    """``blobs_for(user_id)`` 返回对应 BlobStore；``user_id`` 取自运行上下文。"""

    def __init__(self, blobs_for: Callable[[str], BlobStore]) -> None:
        self.blobs_for = blobs_for

    async def resolve(self, part: ImagePart, state: AgentState) -> ImagePart:
        if part.data_b64:
            return part
        if not part.blob_ref:
            raise ValueError("ImagePart 既无 data_b64 也无 blob_ref")
        user_id = str(state.get("ctx", {}).get("user_id", "default"))
        data = await self.blobs_for(user_id).get(part.blob_ref)
        # 类型以实际字节为准：调用方给的 mime 可能是占位值
        return part.model_copy(
            update={"data_b64": base64.b64encode(data).decode("ascii"), "mime": sniff_content_type(data)}
        )


__all__ = ["BlobStoreImageResolver"]
