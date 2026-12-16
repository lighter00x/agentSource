"""S3BlobStore / S3DocumentStore：用假 Minio 客户端验证协议实现，不访问真实服务。"""

from __future__ import annotations

import asyncio
from io import BytesIO
from pathlib import Path
from typing import Any

import pytest
from minio.error import S3Error

from drugpaper.storage.base import BlobNotFound
from drugpaper.storage.documents import (
    LocalDocumentStore,
    S3DocumentStore,
    TeeDocumentStore,
    write_figure_result,
)
from drugpaper.storage.s3 import ObjectStoreError, S3BlobStore, make_client


class ByteStream:
    """模拟 minio-py get_object 返回的 urllib3 流。"""

    def __init__(self, data: bytes) -> None:
        self._buf = BytesIO(data)
        self.closed = False
        self.released = False

    def read(self) -> bytes:
        return self._buf.read()

    def close(self) -> None:
        self.closed = True

    def release_conn(self) -> None:
        self.released = True


class FakeMinio:
    """内存版 Minio：记录 put，按 key 返回数据；可脚本化故障。"""

    def __init__(self) -> None:
        self.objects: dict[str, tuple[bytes, str]] = {}
        self.fail_put: Exception | None = None
        self.fail_get: Exception | None = None
        self.put_calls: list[tuple[str, int]] = []

    def put_object(self, bucket: str, key: str, data: Any, length: int, content_type: str = "") -> None:
        if self.fail_put is not None:
            raise self.fail_put
        self.put_calls.append((key, length))
        self.objects[key] = (data.read(), content_type)

    def get_object(self, bucket: str, key: str) -> ByteStream:
        if self.fail_get is not None:
            raise self.fail_get
        if key not in self.objects:
            raise S3Error(None, "NoSuchKey", "not found", key, None, None)
        return ByteStream(self.objects[key][0])

    def stat_object(self, bucket: str, key: str) -> Any:
        if key not in self.objects:
            raise S3Error(None, "NoSuchKey", "not found", key, None, None)
        return object()

    def list_objects(self, bucket: str, prefix: str = "", recursive: bool = False) -> list[Any]:
        return []

    def bucket_exists(self, bucket: str) -> bool:
        return True


@pytest.fixture
def fake() -> FakeMinio:
    return FakeMinio()


async def test_blob_put_get_roundtrip(fake: FakeMinio) -> None:
    store = S3BlobStore(fake, "drugpaper", "default")
    ref = await store.put(b"hello", "text/plain")
    assert ref == "2cf24dba5fb0a30e26e83b2ac5b9e29e1b161e5c1fa7425e73043362938b9824"
    assert fake.put_calls == [("blobs/default/" + ref, 5)]
    assert fake.objects["blobs/default/" + ref] == (b"hello", "text/plain")
    assert await store.get(ref) == b"hello"
    assert await store.exists(ref) is True


async def test_blob_put_is_idempotent(fake: FakeMinio) -> None:
    store = S3BlobStore(fake, "drugpaper", "default")
    a = await store.put(b"same", "text/plain")
    b = await store.put(b"same", "text/plain")
    assert a == b
    # 第二次 stat 命中，不再 put
    assert len(fake.put_calls) == 1


async def test_blob_missing(fake: FakeMinio) -> None:
    store = S3BlobStore(fake, "drugpaper", "default")
    missing = "0" * 64
    assert await store.exists(missing) is False
    with pytest.raises(BlobNotFound):
        await store.get(missing)


async def test_blob_invalid_ref_rejected(fake: FakeMinio) -> None:
    store = S3BlobStore(fake, "drugpaper", "default")
    assert await store.exists("not-a-sha") is False
    with pytest.raises(BlobNotFound):
        await store.get("not-a-sha")


async def test_blob_user_isolation(fake: FakeMinio) -> None:
    a = S3BlobStore(fake, "drugpaper", "alice")
    b = S3BlobStore(fake, "drugpaper", "bob")
    ref = await a.put(b"x", "text/plain")
    assert fake.put_calls[0][0] == f"blobs/alice/{ref}"
    assert await b.exists(ref) is False


@pytest.mark.parametrize("user_id", ["", "a/b", "a\\b", ".", ".."])
def test_blob_rejects_bad_user_id(fake: FakeMinio, user_id: str) -> None:
    with pytest.raises(ValueError):
        S3BlobStore(fake, "drugpaper", user_id)


async def test_blob_other_s3_error_is_wrapped(fake: FakeMinio) -> None:
    fake.fail_put = S3Error(None, "AccessDenied", "denied", "k", None, None)
    store = S3BlobStore(fake, "drugpaper", "default")
    with pytest.raises(ObjectStoreError, match="AccessDenied"):
        await store.put(b"x", "text/plain")


async def test_blob_stream_is_released(fake: FakeMinio) -> None:
    """minio-py 的响应流必须 close + release_conn，否则连接泄漏。"""
    store = S3BlobStore(fake, "drugpaper", "default")
    ref = await store.put(b"x", "text/plain")
    fake.fail_get = None
    # 取出流对象检查：通过 patch get_object 拿到引用
    stream_holder: dict[str, ByteStream] = {}
    original = fake.get_object

    def spy(bucket: str, key: str) -> ByteStream:
        s = original(bucket, key)
        stream_holder["s"] = s
        return s

    fake.get_object = spy  # type: ignore[method-assign]
    await store.get(ref)
    assert stream_holder["s"].closed and stream_holder["s"].released


async def test_blob_url_is_api_proxy(fake: FakeMinio) -> None:
    store = S3BlobStore(fake, "drugpaper", "default")
    assert await store.url("0" * 64) == "/api/v1/blobs/" + "0" * 64


# ---------------------------------------------------------------- documents


async def test_document_store_writes_hierarchy_and_index(fake: FakeMinio) -> None:
    docs = S3DocumentStore(fake, "drugpaper", "default")
    loc = await docs.write("doc123", "images/a.jpg", b"\xff\xd8")
    assert loc == "s3://drugpaper/documents/default/doc123/images/a.jpg"
    assert "documents/default/doc123/images/a.jpg" in fake.objects
    assert docs.describe("doc123") == "s3://drugpaper/documents/default/doc123/"

    await docs.append_index("doc123", {"task_id": "t1"})
    await docs.append_index("doc123", {"task_id": "t2"})
    import json

    index = json.loads(fake.objects["documents/default/doc123/index.json"][0])
    assert [r["task_id"] for r in index] == ["t1", "t2"]


async def test_document_store_rejects_bad_paths(fake: FakeMinio) -> None:
    docs = S3DocumentStore(fake, "drugpaper", "default")
    for bad in ("../x", "/abs", "a/../b", "a//b", "a/./b"):
        with pytest.raises(ValueError):
            await docs.write("doc123", bad, b"x")
    for bad_doc in ("", "a/b", ".."):
        with pytest.raises(ValueError):
            await docs.write(bad_doc, "x", b"x")


async def test_document_store_write_error_is_wrapped(fake: FakeMinio) -> None:
    fake.fail_put = S3Error(None, "AccessDenied", "denied", "k", None, None)
    docs = S3DocumentStore(fake, "drugpaper", "default")
    with pytest.raises(ObjectStoreError):
        await docs.write("doc123", "x", b"x")


async def test_figure_result_mirrors_files_and_reports_partial_failure(
    fake: FakeMinio, tmp_path: Path
) -> None:
    targets = (S3DocumentStore(fake, "drugpaper", "default"), LocalDocumentStore(tmp_path, "default"))
    files = {"markdown.md": b"table", "content_list.json": b"{}"}
    relative = "figure_results/page-4-region-0/art_sample"
    local = tmp_path / "default" / "doc123" / relative
    fake.fail_put = S3Error(None, "AccessDenied", "denied", "k", None, None)
    with pytest.raises(OSError, match=f"s3://drugpaper/documents/default/doc123/{relative}"):
        await write_figure_result(
            targets, "doc123", page_number=4, region_number=0, artifact_id="art_sample", files=files
        )
    assert await asyncio.to_thread((local / "markdown.md").read_bytes) == files["markdown.md"]
    fake.fail_put = None
    result = await write_figure_result(
        targets, "doc123", page_number=4, region_number=0, artifact_id="art_sample", files=files
    )
    assert result == (f"s3://drugpaper/documents/default/doc123/{relative}", str(local))
    for name, data in files.items():
        assert fake.objects[f"documents/default/doc123/{relative}/{name}"][0] == data
        assert await asyncio.to_thread((local / name).read_bytes) == data


# ---------------------------------------------------------------- client


def test_make_client_parses_url() -> None:
    # minio-py 只接受 host:port；S3_ENDPOINT_URL 允许带 scheme
    c = make_client(
        endpoint_url="http://127.0.0.1:19000", access_key_id="a", secret_access_key="s", region="r"
    )
    assert c._base_url.host == "127.0.0.1:19000"  # type: ignore[attr-defined]
    assert c._base_url.is_https is False  # type: ignore[attr-defined]
    c2 = make_client(
        endpoint_url="https://s3.example.com", access_key_id="a", secret_access_key="s", region="r"
    )
    assert c2._base_url.is_https is True  # type: ignore[attr-defined]


def test_make_client_rejects_bad_config() -> None:
    with pytest.raises(ValueError, match="S3_ENDPOINT_URL"):
        make_client(endpoint_url="", access_key_id="a", secret_access_key="s", region="r")
    with pytest.raises(ValueError, match="ACCESS_KEY"):
        make_client(endpoint_url="http://h", access_key_id="", secret_access_key="s", region="r")
    with pytest.raises(ValueError, match="非法"):
        make_client(endpoint_url="http://h/path", access_key_id="a", secret_access_key="s", region="r")


# ---------------------------------------------------------------- Services 切换


async def test_services_switches_to_s3_when_configured(tmp_path: Any) -> None:
    from drugpaper.config.settings import Settings
    from drugpaper.services import Services
    from drugpaper.storage.localfs import LocalFsBlobStore

    s = Settings(
        database_url=f"sqlite:///{tmp_path / 'db.sqlite'}",
        blob_root=tmp_path / "blobs",
        s3_endpoint_url="http://127.0.0.1:1",  # 不连接，只验证类型
        s3_access_key_id="a",
        s3_secret_access_key="s",
        documents_root=None,  # 显式隔离 .env 里的 DOCUMENTS_ROOT：只配 S3 时是单后端
        models_config_path=tmp_path / "none.yaml",
    )
    sv = Services.from_settings(s)
    assert sv.uses_s3 is True
    assert type(sv.store_for("default")).__name__ == "S3BlobStore"
    assert type(sv.documents_for("default")).__name__ == "S3DocumentStore"
    await sv.db.dispose()

    s2 = Settings(
        database_url=f"sqlite:///{tmp_path / 'db2.sqlite'}",
        blob_root=tmp_path / "blobs2",
        s3_endpoint_url="",
        documents_root=tmp_path / "docs",
        models_config_path=tmp_path / "none.yaml",
    )
    sv2 = Services.from_settings(s2)
    assert sv2.uses_s3 is False
    assert isinstance(sv2.store_for("default"), LocalFsBlobStore)
    assert type(sv2.documents_for("default")).__name__ == "LocalDocumentStore"
    await sv2.db.dispose()

    # S3 + documents_root 都配：双写，MinIO 在前（describe 以它为准）
    s3 = Settings(
        database_url=f"sqlite:///{tmp_path / 'db3.sqlite'}",
        blob_root=tmp_path / "blobs3",
        s3_endpoint_url="http://127.0.0.1:1",
        s3_access_key_id="a",
        s3_secret_access_key="s",
        documents_root=tmp_path / "docs3",
        models_config_path=tmp_path / "none.yaml",
    )
    sv3 = Services.from_settings(s3)
    docs = sv3.documents_for("default")
    assert type(docs).__name__ == "TeeDocumentStore"
    assert [type(t).__name__ for t in docs.targets] == ["S3DocumentStore", "LocalDocumentStore"]  # type: ignore[attr-defined]
    await sv3.db.dispose()


# ---------------------------------------------------------------- TeeDocumentStore


class RecordingStore:
    def __init__(self, name: str, fail: bool = False) -> None:
        self.name = name
        self.fail = fail
        self.written: list[tuple[str, str]] = []
        self.indexes: list[dict[str, Any]] = []

    def describe(self, doc_id: str) -> str:
        return f"{self.name}://{doc_id}/"

    async def write(self, doc_id: str, rel_path: str, data: bytes) -> str:
        if self.fail:
            raise OSError(f"{self.name} down")
        self.written.append((doc_id, rel_path))
        return f"{self.name}://{doc_id}/{rel_path}"

    async def append_index(self, doc_id: str, record: dict[str, Any]) -> None:
        if self.fail:
            raise OSError(f"{self.name} down")
        self.indexes.append(record)


async def test_tee_writes_all_backends_and_returns_first_location() -> None:
    a, b = RecordingStore("s3"), RecordingStore("local")
    tee = TeeDocumentStore(a, b)
    assert tee.describe("d1") == "s3://d1/"
    loc = await tee.write("d1", "x/y.json", b"{}")
    assert loc == "s3://d1/x/y.json"
    assert a.written == [("d1", "x/y.json")] and b.written == [("d1", "x/y.json")]
    await tee.append_index("d1", {"task_id": "t"})
    assert a.indexes == [{"task_id": "t"}] and b.indexes == [{"task_id": "t"}]


async def test_tee_one_backend_failing_does_not_block_other() -> None:
    """本地目录写失败不影响 MinIO；反之亦然。Tool 仍然成功。"""
    a, b = RecordingStore("s3"), RecordingStore("local", fail=True)
    tee = TeeDocumentStore(a, b)
    loc = await tee.write("d1", "x", b"")
    assert loc == "s3://d1/x"
    assert b.written == []
    await tee.append_index("d1", {"t": 1})
    assert a.indexes == [{"t": 1}]

    a2, b2 = RecordingStore("s3", fail=True), RecordingStore("local")
    tee2 = TeeDocumentStore(a2, b2)
    assert await tee2.write("d1", "x", b"") == "local://d1/x"


async def test_tee_all_backends_failing_raises() -> None:
    tee = TeeDocumentStore(RecordingStore("s3", fail=True), RecordingStore("local", fail=True))
    with pytest.raises(OSError):
        await tee.write("d1", "x", b"")
    with pytest.raises(OSError):
        await tee.append_index("d1", {})


def test_tee_requires_at_least_one_backend() -> None:
    with pytest.raises(ValueError):
        TeeDocumentStore()
