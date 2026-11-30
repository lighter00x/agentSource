"""mineru_parse Tool：三步协议、产物入 BlobStore、索引返回与显式失败路径。

全部用 httpx2.MockTransport 模拟远端服务，不访问真实端点。
"""

from __future__ import annotations

import asyncio
import base64
import json
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import httpx2
import pytest

from drugpaper.api.app import create_app
from drugpaper.config.settings import Settings
from drugpaper.gateway.base import ToolCall
from drugpaper.services import Services
from drugpaper.storage.documents import LocalDocumentStore
from drugpaper.storage.memory import MemoryBlobStore
from drugpaper.tools.mineru import MineruTimeouts, mineru_parse_tool
from drugpaper.tools.protocol import ToolContext
from drugpaper.tools.registry import ToolRegistry

ROOT = Path(__file__).resolve().parents[2]
SKILLS_ROOT = ROOT / "skills"
PDF_BYTES = b"%PDF-1.4\n%fake pdf for tests\n%%EOF\n"
MD_CONTENT = "# Title\n\nSome paragraph.\n"
LAYOUT_JSON = {"pdf_info": [{"page_idx": 0, "para_blocks": [{"type": "image", "bbox": [1, 2, 3, 4]}]}]}
IMAGE_BYTES = b"\xff\xd8\xff\xe0" + b"\x00" * 28


class FakeMineru:
    """按 MinerU 三步协议响应的可脚本化假服务。"""

    def __init__(
        self, *, statuses: list[str] | None = None, files: list[dict[str, Any]] | None = None
    ) -> None:
        self.statuses = statuses if statuses is not None else ["pending", "running", "succeeded"]
        self.files = files if files is not None else self.default_files()
        self.submitted: list[tuple[str, bytes]] = []
        self.downloads: list[str] = []
        self.submit_status = 202
        self.result_status_body: dict[str, Any] | None = None

    @staticmethod
    def default_files() -> list[dict[str, Any]]:
        return [
            {"path": "docA.pdf/auto/full.md", "content": MD_CONTENT},
            {"path": "docA.pdf/auto/layout.json", "content": LAYOUT_JSON},
            {
                "path": "docA.pdf/auto/images/fig_1.jpg",
                "content_base64": base64.b64encode(IMAGE_BYTES).decode(),
            },
        ]

    def transport(self) -> httpx2.MockTransport:
        # 每次新任务（POST）重置状态序列：同一个 transport 可被多次解析复用，每个任务独立轮询
        status_polls: Any = iter(self.statuses)

        def handler(request: httpx2.Request) -> httpx2.Response:
            nonlocal status_polls
            path = request.url.path
            if request.method == "POST" and path == "/api/v1/tasks":
                self.submitted.append(("uploaded", request.content))
                status_polls = iter(self.statuses)
                if self.submit_status not in (200, 202):
                    return httpx2.Response(self.submit_status, text="queue full")
                return httpx2.Response(self.submit_status, json={"task_id": "task-1"})
            if request.method == "GET" and path == "/api/v1/tasks/task-1":
                if self.result_status_body is not None:
                    return httpx2.Response(200, json=self.result_status_body)
                status = next(status_polls, "running")
                body: dict[str, Any] = {"status": status}
                if status == "succeeded":
                    body["result"] = {"doc_out": "/srv/out/docA.pdf/auto"}
                elif status == "failed":
                    body["error"] = "GPU OOM"
                return httpx2.Response(200, json=body)
            if request.method == "GET" and path == "/api/v1/tasks/task-1/result":
                return httpx2.Response(200, json={"files": self.files})
            if request.method == "GET" and path.startswith("/api/v1/tasks/task-1/download/"):
                self.downloads.append(path)
                return httpx2.Response(200, content=IMAGE_BYTES)
            return httpx2.Response(404, text="not found")

        return httpx2.MockTransport(handler)


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        database_url=f"sqlite:///{tmp_path / 'db.sqlite'}",
        blob_root=tmp_path / "blobs",
        documents_root=tmp_path / "documents",
        # 单元测试不连真实 MinIO：显式关掉，覆盖 .env 里的 S3_ENDPOINT_URL
        s3_endpoint_url="",
        runs_dir=tmp_path / "runs",
        skills_root=SKILLS_ROOT,
        skills_watch_enabled=False,
        redis_url="",
        trace_jsonl=False,
        models_config_path=ROOT / "config/models.yaml",
    )


def _local_docs(root: Path) -> LocalDocumentStore:
    return LocalDocumentStore(root, "default")


async def _invoke(registry: ToolRegistry, args: dict[str, Any], *, allowed: set[str] | None = None) -> Any:
    call = ToolCall(id="call_1", name="mineru_parse", arguments=args)
    return await registry.invoke(
        ToolContext(run_id="run_mineru", trace_id="trace_mineru"),
        call,
        allowed={"mineru_parse"} if allowed is None else allowed,
    )


def _registry(fake: FakeMineru, blobs: MemoryBlobStore, **kw: Any) -> ToolRegistry:
    tool = mineru_parse_tool(
        lambda _user_id: blobs,
        "http://mineru.test:8001/",
        timeouts=MineruTimeouts(interval=0.01),
        transport=fake.transport(),
        **kw,
    )
    return ToolRegistry([tool])


async def test_size_bytes_mismatch_fails_explicitly() -> None:
    """二进制路径（content_base64 / download）的字节数必须与 size_bytes 一致，不能静默入库。"""
    blobs = MemoryBlobStore()
    pdf_ref = await blobs.put(PDF_BYTES)
    b64 = base64.b64encode(IMAGE_BYTES).decode()
    tampered = FakeMineru(
        files=[{"path": "doc/auto/images/a.jpg", "content_base64": b64, "size_bytes": 9999}]
    )
    result = await _invoke(_registry(tampered, blobs), {"pdf_blob_ref": pdf_ref})
    assert result.ok is False
    assert "大小不符" in (result.error or "")
    assert "9999" in (result.error or "")


async def test_size_bytes_not_checked_for_inline_content() -> None:
    """content 给的是解析后的 JSON 对象，重新序列化后长度必然与服务端磁盘文件不同，不做校验。

    真实服务验证：content_list.json 声明 124354 字节，解析后重序列化为 121718 字节。
    """
    blobs = MemoryBlobStore()
    pdf_ref = await blobs.put(PDF_BYTES)
    inline = FakeMineru(files=[{"path": "doc/auto/x.json", "content": LAYOUT_JSON, "size_bytes": 124354}])
    result = await _invoke(_registry(inline, blobs), {"pdf_blob_ref": pdf_ref})
    assert result.ok is True, result.error
    assert result.data is not None
    stored = json.loads(await blobs.get(result.data["files"][0]["blob_ref"]))
    assert stored == LAYOUT_JSON


CTX = ToolContext(run_id="run_mineru", trace_id="trace_mineru")


async def test_happy_path_ingests_files_and_returns_index(tmp_path: Path) -> None:
    blobs = MemoryBlobStore()
    pdf_ref = await blobs.put(PDF_BYTES, "application/pdf")
    fake = FakeMineru()
    registry = _registry(fake, blobs)

    result = await _invoke(registry, {"pdf_blob_ref": pdf_ref, "filename": "paper.pdf"})
    assert result.ok, result.error
    assert result.data is not None
    assert result.data["task_id"] == "task-1"
    assert result.data["doc_out"] == "/srv/out/docA.pdf/auto"
    assert result.data["source"] == {"pdf_blob_ref": pdf_ref, "filename": "paper.pdf"}

    files = {item["path"]: item for item in result.data["files"]}
    assert set(files) == {
        "docA.pdf/auto/full.md",
        "docA.pdf/auto/layout.json",
        "docA.pdf/auto/images/fig_1.jpg",
    }
    # 每个产物都能从 BlobStore 取回，且内容与服务端一致
    assert await blobs.get(files["docA.pdf/auto/full.md"]["blob_ref"]) == MD_CONTENT.encode()
    assert files["docA.pdf/auto/full.md"]["content_type"] == "text/markdown"
    layout = json.loads(await blobs.get(files["docA.pdf/auto/layout.json"]["blob_ref"]))
    assert layout == LAYOUT_JSON
    assert files["docA.pdf/auto/layout.json"]["content_type"] == "application/json"
    image = files["docA.pdf/auto/images/fig_1.jpg"]
    assert await blobs.get(image["blob_ref"]) == IMAGE_BYTES
    assert image["content_type"] == "image/jpeg"
    assert image["bytes"] == len(IMAGE_BYTES)
    # refs 只包含真实存在的 blob_ref
    assert sorted(result.refs) == sorted(item["blob_ref"] for item in result.data["files"])
    for ref in result.refs:
        assert await blobs.exists(ref)
    # 上传的是 PDF 原始字节
    assert fake.submitted[0][1] is not None
    assert b"%PDF-1.4" in fake.submitted[0][1]
    assert b"paper.pdf" in fake.submitted[0][1]


async def test_download_fallback_when_entry_has_no_inline_content() -> None:
    blobs = MemoryBlobStore()
    pdf_ref = await blobs.put(PDF_BYTES)
    fake = FakeMineru(files=[{"path": "docA.pdf/auto/images/big.jpg"}])
    registry = _registry(fake, blobs)

    result = await _invoke(registry, {"pdf_blob_ref": pdf_ref})
    assert result.ok, result.error
    assert result.data is not None
    assert fake.downloads == ["/api/v1/tasks/task-1/download/docA.pdf/auto/images/big.jpg"]
    assert result.data["files"][0]["blob_ref"] == await blobs.put(IMAGE_BYTES)


async def test_missing_pdf_blob_fails_explicitly() -> None:
    blobs = MemoryBlobStore()
    registry = _registry(FakeMineru(), blobs)

    result = await _invoke(registry, {"pdf_blob_ref": "0" * 64})
    assert result.ok is False
    assert "不存在" in (result.error or "")


async def test_non_pdf_blob_is_rejected() -> None:
    blobs = MemoryBlobStore()
    ref = await blobs.put(b"just text, not a pdf")
    registry = _registry(FakeMineru(), blobs)

    result = await _invoke(registry, {"pdf_blob_ref": ref})
    assert result.ok is False
    assert "不是 PDF" in (result.error or "")


async def test_argument_schema_rejects_bad_input() -> None:
    blobs = MemoryBlobStore()
    registry = _registry(FakeMineru(), blobs)

    bad_ref = await _invoke(registry, {"pdf_blob_ref": "not-a-sha"})
    assert bad_ref.ok is False
    assert "参数校验失败" in (bad_ref.error or "")

    bad_name = await _invoke(registry, {"pdf_blob_ref": "0" * 64, "filename": "paper.txt"})
    assert bad_name.ok is False
    assert "filename" in (bad_name.error or "")


async def test_whitelist_denies_unlisted_tool() -> None:
    blobs = MemoryBlobStore()
    registry = _registry(FakeMineru(), blobs)

    result = await _invoke(registry, {"pdf_blob_ref": "0" * 64}, allowed={"other_tool"})
    assert result.ok is False
    assert result.error == "capability not loaded: mineru_parse"


async def test_submit_rejection_is_explicit() -> None:
    blobs = MemoryBlobStore()
    pdf_ref = await blobs.put(PDF_BYTES)
    fake = FakeMineru()
    fake.submit_status = 429
    registry = _registry(fake, blobs)

    result = await _invoke(registry, {"pdf_blob_ref": pdf_ref})
    assert result.ok is False
    assert "提交失败 [429]" in (result.error or "")
    assert "queue full" in (result.error or "")


async def test_remote_task_failure_is_explicit() -> None:
    blobs = MemoryBlobStore()
    pdf_ref = await blobs.put(PDF_BYTES)
    fake = FakeMineru(statuses=["running", "failed"])
    registry = _registry(fake, blobs)

    result = await _invoke(registry, {"pdf_blob_ref": pdf_ref})
    assert result.ok is False
    assert "GPU OOM" in (result.error or "")


async def test_poll_timeout_is_explicit() -> None:
    blobs = MemoryBlobStore()
    pdf_ref = await blobs.put(PDF_BYTES)
    fake = FakeMineru(statuses=[])
    registry = _registry(fake, blobs)

    # Schema 下限是 1s；假服务一直返回 running，轮询间隔 0.01s，约 1s 后超时
    result = await _invoke(registry, {"pdf_blob_ref": pdf_ref, "timeout_s": 1})
    assert result.ok is False
    assert "未完成" in (result.error or "")
    assert "running" in (result.error or "")


@pytest.mark.parametrize(
    "body",
    [
        {"status": "succeeded"},  # 缺 result
    ],
)
async def test_malformed_status_body_is_explicit(body: dict[str, Any]) -> None:
    blobs = MemoryBlobStore()
    pdf_ref = await blobs.put(PDF_BYTES)
    fake = FakeMineru()
    fake.result_status_body = body
    registry = _registry(fake, blobs)

    result = await _invoke(registry, {"pdf_blob_ref": pdf_ref, "timeout_s": 1})
    assert result.ok is False
    assert "缺少 result" in (result.error or "")


async def test_unknown_status_is_not_treated_as_success() -> None:
    blobs = MemoryBlobStore()
    pdf_ref = await blobs.put(PDF_BYTES)
    fake = FakeMineru()
    fake.result_status_body = {"status": "weird"}
    registry = _registry(fake, blobs)

    result = await _invoke(registry, {"pdf_blob_ref": pdf_ref, "timeout_s": 1})
    assert result.ok is False
    assert "未完成" in (result.error or "")
    assert "weird" in (result.error or "")


async def test_bad_base64_and_bad_path_fail_explicitly() -> None:
    blobs = MemoryBlobStore()
    pdf_ref = await blobs.put(PDF_BYTES)
    bad_b64 = FakeMineru(files=[{"path": "x.jpg", "content_base64": "%%%not-base64%%%"}])
    result = await _invoke(_registry(bad_b64, blobs), {"pdf_blob_ref": pdf_ref})
    assert result.ok is False
    assert "base64 解码失败" in (result.error or "")

    traversal = FakeMineru(files=[{"path": "../../etc/passwd", "content": "x"}])
    result = await _invoke(_registry(traversal, blobs), {"pdf_blob_ref": pdf_ref})
    assert result.ok is False
    assert "path" in (result.error or "")


@pytest.mark.parametrize(
    "path",
    [
        "/etc/passwd",  # 绝对路径
        "a//b.jpg",  # 空段
        "a/./b.jpg",  # . 段
        "a\\b.jpg",  # 反斜杠
        "C:/x.jpg",  # 冒号（盘符）
        "a\x00b.jpg",  # 控制字符
        'a"b.jpg',  # Windows 保留字符
        "a|b.jpg",
    ],
)
async def test_dangerous_paths_are_still_rejected(path: str) -> None:
    blobs = MemoryBlobStore()
    pdf_ref = await blobs.put(PDF_BYTES)
    fake = FakeMineru(files=[{"path": path, "content": "x"}])
    result = await _invoke(_registry(fake, blobs), {"pdf_blob_ref": pdf_ref})
    assert result.ok is False, path
    assert "非法 path" in (result.error or ""), path


async def test_unicode_paths_are_accepted(tmp_path: Path) -> None:
    """中文、日文、空格、括号、括号内的数字等都是合法文件名，必须放行并正确落盘。"""
    blobs = MemoryBlobStore()
    pdf_ref = await blobs.put(PDF_BYTES)
    docs = tmp_path / "docs"
    paths = [
        "论文/auto/全文.md",
        "論文/auto/images/図 1 (表 2).jpg",
        "rapport/auto/images/figure№3 & notes.jpg",
    ]
    files = [
        {"path": paths[0], "content": "# 中文标题"},
        {"path": paths[1], "content": "x"},
        {"path": paths[2], "content": "y"},
    ]
    tool = mineru_parse_tool(
        lambda _u: blobs,
        "http://mineru.test:8001",
        documents_for=lambda _u: _local_docs(docs),
        timeouts=MineruTimeouts(interval=0.01),
        transport=FakeMineru(files=files).transport(),
    )
    result = await _invoke(ToolRegistry([tool]), {"pdf_blob_ref": pdf_ref})
    assert result.ok, result.error
    assert result.data is not None
    by_path = {f["path"]: f for f in result.data["files"]}
    assert set(by_path) == set(paths)
    doc_dir = docs / "default" / pdf_ref[:16]
    for p in paths:
        local = Path(by_path[p]["local_path"])
        assert local == doc_dir / p
        assert await asyncio.to_thread(local.exists)
    assert await asyncio.to_thread((doc_dir / paths[0]).read_bytes) == "# 中文标题".encode()


async def test_unicode_path_download_is_percent_encoded() -> None:
    """/download 兜底路径：中文和空格必须百分号编码后再拼 URL。"""
    blobs = MemoryBlobStore()
    pdf_ref = await blobs.put(PDF_BYTES)
    seen: list[str] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        path = request.url.path
        if path == "/api/v1/tasks" and request.method == "POST":
            return httpx2.Response(202, json={"task_id": "task-1"})
        if path == "/api/v1/tasks/task-1":
            return httpx2.Response(200, json={"status": "succeeded", "result": {"doc_out": "/x/auto"}})
        if path == "/api/v1/tasks/task-1/result":
            return httpx2.Response(200, json={"files": [{"path": "论文/auto/图 1.jpg"}]})
        if path.startswith("/api/v1/tasks/task-1/download/"):
            seen.append(request.url.raw_path.decode())
            return httpx2.Response(200, content=IMAGE_BYTES)
        return httpx2.Response(404)

    tool = mineru_parse_tool(
        lambda _u: blobs,
        "http://mineru.test:8001",
        timeouts=MineruTimeouts(interval=0.01),
        transport=httpx2.MockTransport(handler),
    )
    result = await _invoke(ToolRegistry([tool]), {"pdf_blob_ref": pdf_ref})
    assert result.ok, result.error
    # raw_path 是真正发出的编码形式：中文和空格被百分号编码，/ 保留为分隔符
    assert len(seen) == 1
    assert seen[0].startswith("/api/v1/tasks/task-1/download/")
    encoded_tail = seen[0].rsplit("/", 1)[1]
    assert "%" in encoded_tail, seen[0]
    assert "图" not in seen[0] and " " not in seen[0]
    assert unquote(encoded_tail) == "图 1.jpg"
    assert result.refs and await blobs.get(result.refs[0]) == IMAGE_BYTES


async def test_unconfigured_base_url_refuses_to_build() -> None:
    with pytest.raises(ValueError, match="mineru_base_url"):
        mineru_parse_tool(lambda _u: MemoryBlobStore(), "")


async def test_bootstrap_registers_tool_only_when_configured(tmp_path: Path) -> None:
    # 显式设置字段，不依赖运行环境 .env 里是否配置了 MINERU_URL
    unconfigured = Services.from_settings(_settings(tmp_path))
    unconfigured.settings.mineru_base_url = ""
    await unconfigured.db.create_all()
    try:
        bundle = await unconfigured.skills()
        assert "mineru_parse" not in bundle.tools
    finally:
        await unconfigured.aclose()

    configured = Services.from_settings(_settings(tmp_path / "configured"))
    configured.settings.mineru_base_url = "http://mineru.test:8001"
    await configured.db.create_all()
    try:
        bundle = await configured.skills()
        assert "mineru_parse" in bundle.tools
        spec = bundle.tools.get("mineru_parse").spec
        assert spec.side_effect == "external_model"
        # 外层超时覆盖轮询上限 + 各阶段超时
        assert spec.timeout_s > configured.settings.mineru_timeout_s
    finally:
        await configured.aclose()


# ---------------------------------------------------------------- 目录视图（双写）


async def test_documents_view_keeps_hierarchy_and_writes_index(tmp_path: Path) -> None:
    """配置目录视图时：产物按原始层级落盘，index.json 把 path / blob_ref / 本地路径连起来。"""
    blobs = MemoryBlobStore()
    pdf_ref = await blobs.put(PDF_BYTES)
    docs = tmp_path / "docs"
    registry = mineru_parse_tool(
        lambda _u: blobs,
        "http://mineru.test:8001",
        documents_for=lambda _u: _local_docs(docs),
        timeouts=MineruTimeouts(interval=0.01),
        transport=FakeMineru().transport(),
    )
    result = await _invoke(ToolRegistry([registry]), {"pdf_blob_ref": pdf_ref, "filename": "paper.pdf"})
    assert result.ok, result.error
    assert result.data is not None
    doc_dir = docs / "default" / pdf_ref[:16]
    assert result.data["local_dir"] == str(doc_dir)

    # 原始层级保留：子目录 images/ 存在，内容与 BlobStore 一致
    by_path = {f["path"]: f for f in result.data["files"]}
    for path, item in by_path.items():
        local = Path(item["local_path"])
        assert local == doc_dir / path
        assert await asyncio.to_thread(local.exists)
        assert await asyncio.to_thread(local.read_bytes) == await blobs.get(item["blob_ref"])
    assert await asyncio.to_thread((doc_dir / "docA.pdf" / "auto" / "images" / "fig_1.jpg").exists)

    # index.json 记录本次解析
    index = json.loads(await asyncio.to_thread((doc_dir / "index.json").read_bytes))
    assert len(index) == 1
    assert index[0]["task_id"] == "task-1"
    assert {f["path"] for f in index[0]["files"]} == set(by_path)


async def test_documents_view_index_appends_across_parses(tmp_path: Path) -> None:
    """同一 PDF 再解析一次：目录幂等（内容相同不重写），index.json 追加第二条。"""
    blobs = MemoryBlobStore()
    pdf_ref = await blobs.put(PDF_BYTES)
    docs = tmp_path / "docs"
    tool = mineru_parse_tool(
        lambda _u: blobs,
        "http://mineru.test:8001",
        documents_for=lambda _u: _local_docs(docs),
        timeouts=MineruTimeouts(interval=0.01),
        transport=FakeMineru().transport(),
    )
    registry = ToolRegistry([tool])
    await _invoke(registry, {"pdf_blob_ref": pdf_ref})
    await _invoke(registry, {"pdf_blob_ref": pdf_ref})
    doc_dir = docs / "default" / pdf_ref[:16]
    index = json.loads(await asyncio.to_thread((doc_dir / "index.json").read_bytes))
    assert len(index) == 2
    # 没有 .tmp- 残留
    assert not list(doc_dir.rglob(".tmp-*"))


async def test_documents_view_write_failure_is_warning_not_error(tmp_path: Path) -> None:
    """目录写入失败只记 warning：目录是视图，BlobStore 已有完整数据，Tool 仍然成功。"""
    blobs = MemoryBlobStore()
    pdf_ref = await blobs.put(PDF_BYTES)
    # 用一个文件占住目录位置，mkdir 会失败
    docs = tmp_path / "docs"
    docs.write_text("not a dir")
    tool = mineru_parse_tool(
        lambda _u: blobs,
        "http://mineru.test:8001",
        documents_for=lambda _u: _local_docs(docs),
        timeouts=MineruTimeouts(interval=0.01),
        transport=FakeMineru().transport(),
    )
    result = await _invoke(ToolRegistry([tool]), {"pdf_blob_ref": pdf_ref})
    assert result.ok, result.error
    assert result.data is not None
    assert result.data["warnings"], "目录写失败必须出现在 warnings 里"
    assert all("目录视图写入失败" in w or "index.json 写入失败" in w for w in result.data["warnings"])
    # 没有 local_path，但 blob_ref 都在
    assert all("local_path" not in f for f in result.data["files"])
    assert len(result.refs) == len(result.data["files"])


async def test_no_documents_view_when_unconfigured(tmp_path: Path) -> None:
    blobs = MemoryBlobStore()
    pdf_ref = await blobs.put(PDF_BYTES)
    registry = _registry(FakeMineru(), blobs)  # 未传 documents_for
    result = await _invoke(registry, {"pdf_blob_ref": pdf_ref})
    assert result.ok, result.error
    assert result.data is not None
    assert "local_dir" not in result.data
    assert all("local_path" not in f for f in result.data["files"])


# ---------------------------------------------------------------- 上传入口


async def test_upload_blob_endpoint(tmp_path: Path) -> None:
    services = Services.from_settings(_settings(tmp_path))
    await services.db.create_all()
    app = create_app(services)
    try:
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), base_url="http://test"
        ) as http:
            ok = await http.post("/api/v1/blobs", content=PDF_BYTES)
            assert ok.status_code == 201, ok.text
            body = ok.json()
            assert body["content_type"] == "application/pdf"
            assert body["bytes"] == len(PDF_BYTES)
            assert services.store_for("default").path_for(body["blob_ref"]).exists()

            # 幂等：同内容再传一次得到同一个 ref
            again = await http.post("/api/v1/blobs", content=PDF_BYTES)
            assert again.json()["blob_ref"] == body["blob_ref"]

            # GET 取回一致
            fetched = await http.get(body["url"])
            assert fetched.status_code == 200
            assert fetched.content == PDF_BYTES
            assert fetched.headers["content-type"].startswith("application/pdf")

            empty = await http.post("/api/v1/blobs", content=b"")
            assert empty.status_code == 400

            unsupported = await http.post("/api/v1/blobs", content=b"\x00\x01\x02random")
            assert unsupported.status_code == 415
    finally:
        await services.aclose()
