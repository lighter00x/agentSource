"""S3 兼容对象存储上的 BlobStore 实现（MinIO / AWS S3 等）。

键布局：``blobs/{user_id}/{ref}``。``ref`` 是内容的 SHA-256，天然幂等去重；
``user_id`` 作为前缀实现隔离。对象存储没有真正的目录，控制台按 ``/`` 分割显示为树。
"""

from __future__ import annotations

import asyncio
from io import BytesIO
from urllib.parse import urlsplit

from minio import Minio
from minio.error import MinioException, S3Error

from drugpaper.storage.base import BlobNotFound, is_valid_ref, sha256_hex

BLOB_PREFIX = "blobs"
# 单次上传的对象上限；超过时显式失败而不是静默截断。
MAX_OBJECT_BYTES = 1 * 1024 * 1024 * 1024


class ObjectStoreError(RuntimeError):
    """对象存储层错误；由调用方决定是否转为业务失败。"""


def translate_exception(exc: Exception, what: str) -> Exception:
    """把 minio-py 的异常翻译为框架异常；NoSuchKey/NoSuchObject 视为不存在。"""
    if isinstance(exc, S3Error):
        if exc.code in ("NoSuchKey", "NoSuchObject", "NoSuchBucket"):
            return BlobNotFound(what)
        return ObjectStoreError(f"{what}：{exc.code} {exc.message}")
    if isinstance(exc, MinioException):
        return ObjectStoreError(f"{what}：{exc}")
    return exc


def make_client(*, endpoint_url: str, access_key_id: str, secret_access_key: str, region: str) -> Minio:
    if not endpoint_url:
        raise ValueError("S3_ENDPOINT_URL 为空，无法使用对象存储")
    if not access_key_id or not secret_access_key:
        raise ValueError("S3_ACCESS_KEY_ID / S3_SECRET_ACCESS_KEY 为空，无法使用对象存储")
    # minio-py 只接受 host[:port]，不接受带 scheme 的 URL；S3_ENDPOINT_URL 沿用
    # boto3 风格（http://host:port），这里解析出 scheme 决定 secure，其余作为 endpoint。
    parsed = urlsplit(endpoint_url if "://" in endpoint_url else f"http://{endpoint_url}")
    endpoint = parsed.netloc
    if not endpoint or parsed.path not in ("", "/"):
        raise ValueError(f"S3_ENDPOINT_URL 非法（只允许 scheme://host[:port]）：{endpoint_url}")
    return Minio(
        endpoint,
        access_key=access_key_id,
        secret_key=secret_access_key,
        region=region,
        secure=parsed.scheme == "https",
    )


class S3BlobStore:
    """按 ``user_id`` 绑定的 S3 BlobStore；同一客户端可被多个 user_id 实例共享。"""

    def __init__(self, client: Minio, bucket: str, user_id: str) -> None:
        if not user_id or "/" in user_id or "\\" in user_id or user_id in (".", ".."):
            raise ValueError(f"非法 user_id：{user_id!r}")
        if not bucket:
            raise ValueError("S3 bucket 不能为空")
        self.client = client
        self.bucket = bucket
        self.user_id = user_id

    def key_for(self, ref: str) -> str:
        if not is_valid_ref(ref):
            raise BlobNotFound(f"非法 blob_ref：{ref!r}")
        return f"{BLOB_PREFIX}/{self.user_id}/{ref}"

    async def put(self, data: bytes, content_type: str = "application/octet-stream") -> str:
        if len(data) > MAX_OBJECT_BYTES:
            raise ObjectStoreError(f"对象超过 {MAX_OBJECT_BYTES} 字节上限")
        ref = sha256_hex(data)
        key = self.key_for(ref)
        # 内容寻址：已存在则不重传
        if await self.exists(ref):
            return ref
        try:
            await asyncio.to_thread(
                self.client.put_object, self.bucket, key, BytesIO(data), len(data), content_type=content_type
            )
        except Exception as exc:
            raise translate_exception(exc, f"写入对象失败：{key}") from exc
        return ref

    async def get(self, ref: str) -> bytes:
        key = self.key_for(ref)
        try:
            response = await asyncio.to_thread(self.client.get_object, self.bucket, key)
        except Exception as exc:
            raise translate_exception(exc, f"对象不存在：{ref}") from exc
        try:
            # minio-py 的 get_object 返回的流必须读完并释放，否则连接泄漏
            return await asyncio.to_thread(response.read)
        finally:
            await asyncio.to_thread(response.close)
            await asyncio.to_thread(response.release_conn)

    async def exists(self, ref: str) -> bool:
        try:
            key = self.key_for(ref)
        except BlobNotFound:
            return False
        try:
            await asyncio.to_thread(self.client.stat_object, self.bucket, key)
            return True
        except Exception as exc:
            translated = translate_exception(exc, ref)
            if isinstance(translated, BlobNotFound):
                return False
            raise translated from exc

    async def delete(self, ref: str) -> bool:
        try:
            key = self.key_for(ref)
        except BlobNotFound:
            return False
        try:
            await asyncio.to_thread(self.client.remove_object, self.bucket, key)
            return True
        except Exception as exc:
            translated = translate_exception(exc, ref)
            if isinstance(translated, BlobNotFound):
                return False
            raise translated from exc

    async def url(self, ref: str, ttl_s: int = 600) -> str:
        # 私有 bucket 不暴露直链；统一走 API 代理下载
        return f"/api/v1/blobs/{ref}"
