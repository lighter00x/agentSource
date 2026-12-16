"""文档目录视图：按原始目录层级存放解析产物，供人工检查。

它不是权威数据源（权威数据在 BlobStore），可随时删除重建。两种实现：
- ``S3DocumentStore``：对象存储前缀 ``documents/{user_id}/{doc_id}/``，控制台按 ``/`` 显示为树；
- ``LocalDocumentStore``：本地目录 ``documents_root/{user_id}/{doc_id}/``。

两者共用 ``LocalDocumentStore`` 的原子写与 ``index.json`` 追加语义。
"""

from __future__ import annotations

import asyncio
import logging
import os
import shutil
import tempfile
from collections.abc import Mapping
from io import BytesIO
from pathlib import Path
from typing import Any, Protocol

import orjson
from minio import Minio

from drugpaper.storage.base import BlobNotFound
from drugpaper.storage.s3 import translate_exception

INDEX_NAME = "index.json"
logger = logging.getLogger(__name__)


class DocumentStore(Protocol):
    """按 ``rel_path`` 写入一个产物；返回可直接展示给人类的定位标识。"""

    def describe(self, doc_id: str) -> str:
        """目录视图的根定位（本地绝对路径或对象存储前缀），供 Tool 输出 ``local_dir``。"""
        ...

    async def write(self, doc_id: str, rel_path: str, data: bytes) -> str:
        """写入一个产物，返回它的定位标识。"""
        ...

    async def append_index(self, doc_id: str, record: dict[str, Any]) -> None:
        """把一次解析记录追加到 ``index.json``。"""
        ...

    async def delete_doc(self, doc_id: str) -> int:
        """删除该文档的整个目录视图；返回删除的对象/文件数。不存在时返回 0。"""
        ...


async def write_figure_result(
    targets: tuple[DocumentStore, ...],
    doc_id: str,
    *,
    page_number: int,
    region_number: int,
    artifact_id: str,
    files: Mapping[str, bytes],
) -> tuple[str, ...]:
    """Write the same version to each destination, reporting partial failures."""
    folder = f"figure_results/page-{page_number}-region-{region_number}/{_validate_doc_id(artifact_id)}"
    locations = []
    failures = []
    for target in targets:
        location = f"{target.describe(doc_id).rstrip('/')}/{folder}"
        try:
            for name, data in files.items():
                await target.write(doc_id, f"{folder}/{name}", data)
        except Exception as exc:  # noqa: BLE001 - 继续写入其他目标，失败交给调用方记录和重试
            failures.append(f"{location}: {exc}")
        else:
            locations.append(location)
    if failures:
        raise OSError("图表结果写入失败：" + "；".join(failures))
    return tuple(locations)


class TeeDocumentStore:
    """同时写多个目录视图后端；任一后端失败只记 warning，不影响其他后端和 Tool 成功。

    用于“对象存储 + 本地目录”双写：MinIO 是后端存储，本地留一份可直接打开的层级视图。
    ``describe`` 以第一个后端为准；``local_path`` 用第一个返回的定位标识。
    """

    def __init__(self, *targets: DocumentStore) -> None:
        if not targets:
            raise ValueError("TeeDocumentStore 至少需要一个后端")
        self.targets = targets

    def describe(self, doc_id: str) -> str:
        return self.targets[0].describe(doc_id)

    async def write(self, doc_id: str, rel_path: str, data: bytes) -> str:
        """所有后端都写；返回第一个成功后端的定位标识。全部失败时抛最后一个异常。"""
        first: str | None = None
        last_exc: Exception | None = None
        for t in self.targets:
            try:
                loc = await t.write(doc_id, rel_path, data)
                if first is None:
                    first = loc
            except Exception as exc:  # noqa: BLE001 - 目录是视图，一个后端失败不影响其他
                last_exc = exc
        if first is None:
            assert last_exc is not None
            raise last_exc
        return first

    async def append_index(self, doc_id: str, record: dict[str, Any]) -> None:
        errors: list[Exception] = []
        for t in self.targets:
            try:
                await t.append_index(doc_id, record)
            except Exception as exc:  # noqa: BLE001 - 目录是视图
                errors.append(exc)
        if errors and len(errors) == len(self.targets):
            raise errors[0]

    async def delete_doc(self, doc_id: str) -> int:
        """所有后端都尝试删除；返回删掉的总数。单个后端失败只记日志，不阻断其他后端。"""
        total = 0
        for t in self.targets:
            try:
                total += await t.delete_doc(doc_id)
            except Exception:  # noqa: BLE001 - 目录是视图，删除失败不阻断
                logger.warning("目录视图删除失败（%s）：%s", type(t).__name__, doc_id, exc_info=True)
        return total


def _validate_doc_id(doc_id: str) -> str:
    if not doc_id or "/" in doc_id or "\\" in doc_id or doc_id in (".", ".."):
        raise ValueError(f"非法 doc_id：{doc_id!r}")
    return doc_id


def _validate_rel_path(rel_path: str) -> str:
    if not rel_path or rel_path.startswith("/") or "\\" in rel_path:
        raise ValueError(f"非法相对路径：{rel_path!r}")
    if any(seg in ("", ".", "..") for seg in rel_path.split("/")):
        raise ValueError(f"非法相对路径：{rel_path!r}")
    return rel_path


def _write_atomic(target: Path, data: bytes) -> None:
    """原子写：先写临时文件再 rename，避免半截文件；内容相同则跳过。"""
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists() and target.stat().st_size == len(data) and target.read_bytes() == data:
        return
    fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=".tmp-")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, target)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _merge_index(existing: bytes | None, record: dict[str, Any]) -> bytes:
    records: list[dict[str, Any]] = []
    if existing:
        try:
            loaded = orjson.loads(existing)
            if isinstance(loaded, list):
                records = [r for r in loaded if isinstance(r, dict)]
        except ValueError:
            records = []
    records.append(record)
    return orjson.dumps(records, option=orjson.OPT_INDENT_2)


class LocalDocumentStore:
    def __init__(self, root: Path, user_id: str) -> None:
        if not user_id or "/" in user_id or "\\" in user_id or user_id in (".", ".."):
            raise ValueError(f"非法 user_id：{user_id!r}")
        self.root = Path(root)
        self.user_id = user_id

    def dir_for(self, doc_id: str) -> Path:
        return self.root / self.user_id / _validate_doc_id(doc_id)

    def describe(self, doc_id: str) -> str:
        return str(self.dir_for(doc_id))

    async def write(self, doc_id: str, rel_path: str, data: bytes) -> str:
        target = self.dir_for(doc_id) / _validate_rel_path(rel_path)
        await asyncio.to_thread(_write_atomic, target, data)
        return str(target)

    async def append_index(self, doc_id: str, record: dict[str, Any]) -> None:
        index_path = self.dir_for(doc_id) / INDEX_NAME
        existing = await asyncio.to_thread(index_path.read_bytes) if index_path.exists() else None
        await asyncio.to_thread(_write_atomic, index_path, _merge_index(existing, record))

    async def delete_doc(self, doc_id: str) -> int:
        target = self.dir_for(doc_id)
        if not target.exists():
            return 0
        count = sum(1 for p in target.rglob("*") if p.is_file())
        await asyncio.to_thread(shutil.rmtree, target)
        return count


class S3DocumentStore:
    """对象存储上的目录视图：``documents/{user_id}/{doc_id}/{rel_path}``。"""

    prefix = "documents"

    def __init__(self, client: Minio, bucket: str, user_id: str) -> None:
        if not user_id or "/" in user_id or "\\" in user_id or user_id in (".", ".."):
            raise ValueError(f"非法 user_id：{user_id!r}")
        if not bucket:
            raise ValueError("S3 bucket 不能为空")
        self.client = client
        self.bucket = bucket
        self.user_id = user_id

    def prefix_for(self, doc_id: str) -> str:
        return f"{self.prefix}/{self.user_id}/{_validate_doc_id(doc_id)}"

    def describe(self, doc_id: str) -> str:
        return f"s3://{self.bucket}/{self.prefix_for(doc_id)}/"

    async def write(self, doc_id: str, rel_path: str, data: bytes) -> str:
        key = f"{self.prefix_for(doc_id)}/{_validate_rel_path(rel_path)}"
        try:
            await asyncio.to_thread(self.client.put_object, self.bucket, key, BytesIO(data), len(data))
        except Exception as exc:
            raise translate_exception(exc, f"写入对象失败：{key}") from exc
        return f"s3://{self.bucket}/{key}"

    async def _read(self, key: str) -> bytes | None:
        try:
            response = await asyncio.to_thread(self.client.get_object, self.bucket, key)
        except Exception as exc:
            translated = translate_exception(exc, key)
            if isinstance(translated, BlobNotFound):
                return None
            raise translated from exc
        try:
            return await asyncio.to_thread(response.read)
        finally:
            await asyncio.to_thread(response.close)
            await asyncio.to_thread(response.release_conn)

    async def append_index(self, doc_id: str, record: dict[str, Any]) -> None:
        key = f"{self.prefix_for(doc_id)}/{INDEX_NAME}"
        existing = await self._read(key)
        merged = _merge_index(existing, record)
        try:
            await asyncio.to_thread(self.client.put_object, self.bucket, key, BytesIO(merged), len(merged))
        except Exception as exc:
            raise translate_exception(exc, f"写入 index 失败：{key}") from exc

    async def delete_doc(self, doc_id: str) -> int:
        prefix = self.prefix_for(doc_id) + "/"
        try:
            objs = await asyncio.to_thread(
                lambda: list(self.client.list_objects(self.bucket, prefix=prefix, recursive=True))
            )
            for o in objs:
                await asyncio.to_thread(self.client.remove_object, self.bucket, o.object_name)
        except Exception as exc:
            raise translate_exception(exc, f"删除目录视图失败：{prefix}") from exc
        return len(objs)
