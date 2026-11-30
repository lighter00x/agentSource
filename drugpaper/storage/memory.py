"""进程内 BlobStore：用于 Skill 回放测试，不作为生产存储。

生产环境使用 `LocalFsBlobStore`；回放测试只需要按内容寻址读写少量 fixture，
因此用内存字典即可，且能保证用例不依赖磁盘路径或外部服务。
"""

from __future__ import annotations

from drugpaper.storage.base import BlobNotFound, is_valid_ref, sha256_hex


class MemoryBlobStore:
    """按 SHA-256 内容寻址的内存 BlobStore。"""

    def __init__(self) -> None:
        self._data: dict[str, bytes] = {}
        self._content_types: dict[str, str] = {}

    async def put(self, data: bytes, content_type: str = "application/octet-stream") -> str:
        ref = sha256_hex(data)
        self._data.setdefault(ref, data)
        self._content_types.setdefault(ref, content_type)
        return ref

    async def get(self, ref: str) -> bytes:
        if not is_valid_ref(ref):
            raise BlobNotFound(f"非法 blob_ref：{ref!r}")
        try:
            return self._data[ref]
        except KeyError:
            raise BlobNotFound(ref) from None

    async def exists(self, ref: str) -> bool:
        return is_valid_ref(ref) and ref in self._data

    async def delete(self, ref: str) -> bool:
        self._content_types.pop(ref, None)
        return self._data.pop(ref, None) is not None

    async def url(self, ref: str, ttl_s: int = 600) -> str:
        if not is_valid_ref(ref):
            raise BlobNotFound(f"非法 blob_ref：{ref!r}")
        return f"/api/v1/blobs/{ref}"
