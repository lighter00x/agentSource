"""文档 API 与服务：上传登记、去重、触发解析、状态流转、隔离。

用 SQLite + 本地 BlobStore + 假 mineru_parse 工具，不访问 MinIO / MinerU。
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import httpx2
import pytest
from pydantic import BaseModel

from drugpaper.api.app import create_app
from drugpaper.config.settings import Settings
from drugpaper.documents.service import (
    STATUS_FAILED,
    STATUS_PARSED,
    STATUS_PARSING,
    STATUS_UPLOADED,
    DocumentError,
    validate_pdf,
)
from drugpaper.services import Services
from drugpaper.tools.protocol import ToolContext, ToolResult, tool
from drugpaper.tools.registry import ToolRegistry

ROOT = Path(__file__).resolve().parents[2]
SKILLS_ROOT = ROOT / "skills"
PDF = b"%PDF-1.4\n%unit test pdf\n%%EOF\n"
PDF2 = b"%PDF-1.4\n%another pdf\n%%EOF\n"


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        database_url=f"sqlite:///{tmp_path / 'db.sqlite'}",
        blob_root=tmp_path / "blobs",
        documents_root=None,
        s3_endpoint_url="",
        s3_access_key_id="",
        s3_secret_access_key="",
        runs_dir=tmp_path / "runs",
        skills_root=SKILLS_ROOT,
        skills_watch_enabled=False,
        redis_url="",
        trace_jsonl=False,
        models_config_path=ROOT / "config/models.yaml",
    )


class ParseArgs(BaseModel):
    pdf_blob_ref: str
    filename: str = "document.pdf"
    timeout_s: float | None = None


class FakeParseTool:
    """可脚本化的 mineru_parse 替身：记录调用，按脚本返回 / 延迟 / 抛错。"""

    def __init__(self, *, delay: float = 0, fail: bool = False, raise_exc: bool = False) -> None:
        self.delay = delay
        self.fail = fail
        self.raise_exc = raise_exc
        self.calls: list[dict[str, Any]] = []
        self.registry = ToolRegistry([])

        @tool("mineru_parse", "fake", timeout_s=10)
        async def _run(ctx: ToolContext, args: ParseArgs) -> ToolResult:
            self.calls.append(args.model_dump(exclude_none=True))
            if self.delay:
                await asyncio.sleep(self.delay)
            if self.raise_exc:
                raise RuntimeError("mineru unreachable")
            if self.fail:
                return ToolResult(ok=False, error="任务失败：GPU OOM")
            return ToolResult(
                ok=True,
                data={
                    "task_id": "task-fake",
                    "doc_out": "/x/auto",
                    "source": {"pdf_blob_ref": args.pdf_blob_ref, "filename": args.filename},
                    "files": [
                        {
                            "path": "auto/full.md",
                            "blob_ref": "0" * 64,
                            "bytes": 1,
                            "content_type": "text/markdown",
                        }
                    ],
                },
                refs=["0" * 64],
            )

        self.tool = _run
        self.registry.register(_run)


async def _services(tmp_path: Path, fake: FakeParseTool) -> Services:
    sv = Services.from_settings(_settings(tmp_path))
    await sv.db.create_all()

    class _Models:
        async def aclose(self) -> None:
            return None

    sv._skills = type("Bundle", (), {"tools": fake.registry, "models": _Models()})()  # type: ignore[assignment]
    return sv


async def _upload(http: httpx2.AsyncClient, data: bytes = PDF, name: str = "paper.pdf") -> httpx2.Response:
    return await http.post("/api/v1/documents", files={"file": (name, data, "application/pdf")})


async def _wait_status(http: httpx2.AsyncClient, doc_id: str, max_wait_s: float = 5.0) -> dict[str, Any]:
    for _ in range(int(max_wait_s / 0.02)):
        body = (await http.get(f"/api/v1/documents/{doc_id}")).json()
        if body["status"] in (STATUS_PARSED, STATUS_FAILED):
            return body
        await asyncio.sleep(0.02)
    raise AssertionError(f"文档未在 {max_wait_s}s 内结束解析，最后状态：{body['status']}")


# ---------------------------------------------------------------- 校验


@pytest.mark.parametrize(
    "data, code",
    [(b"", "EMPTY_BODY"), (b"not a pdf at all", "UNSUPPORTED_TYPE"), (b"\x00\x01\x02", "UNSUPPORTED_TYPE")],
)
def test_validate_pdf_rejects(data: bytes, code: str) -> None:
    with pytest.raises(DocumentError) as exc:
        validate_pdf(data)
    assert exc.value.code == code


def test_validate_pdf_accepts_pdf() -> None:
    validate_pdf(PDF)


# ---------------------------------------------------------------- 上传


async def test_upload_registers_document(tmp_path: Path) -> None:
    sv = await _services(tmp_path, FakeParseTool())
    try:
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=create_app(sv)), base_url="http://t"
        ) as http:
            r = await _upload(http)
            assert r.status_code == 201, r.text
            body = r.json()
            assert body["created"] is True
            assert body["status"] == STATUS_UPLOADED
            assert body["filename"] == "paper.pdf"
            assert body["bytes"] == len(PDF)
            assert len(body["sha256"]) == 64
            # blob 已写入
            assert await sv.store_for("default").get(body["sha256"]) == PDF
    finally:
        await sv.aclose()


async def test_upload_same_content_twice_is_idempotent(tmp_path: Path) -> None:
    sv = await _services(tmp_path, FakeParseTool())
    try:
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=create_app(sv)), base_url="http://t"
        ) as http:
            first = (await _upload(http)).json()
            again = await _upload(http, name="renamed.pdf")
            assert again.status_code == 201
            body = again.json()
            assert body["created"] is False
            assert body["id"] == first["id"]
            # 文件名保留第一次的
            assert body["filename"] == "paper.pdf"
    finally:
        await sv.aclose()


async def test_upload_rejects_non_pdf(tmp_path: Path) -> None:
    sv = await _services(tmp_path, FakeParseTool())
    try:
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=create_app(sv)), base_url="http://t"
        ) as http:
            r = await _upload(http, data=b"hello world", name="x.txt")
            assert r.status_code == 415
            assert r.json()["error"]["code"] == "UNSUPPORTED_TYPE"
    finally:
        await sv.aclose()


async def test_list_and_get_are_user_isolated(tmp_path: Path) -> None:
    """所有查询按 user_id 过滤：另一个用户看不到，也拿不到详情。"""
    sv = await _services(tmp_path, FakeParseTool())
    try:
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=create_app(sv)), base_url="http://t"
        ) as http:
            a = (await _upload(http)).json()
            # 用 services 直接以 alice 身份登记另一份
            b_row, _ = await sv.documents().upload(PDF2, "b.pdf", user_id="alice")
            listing = (await http.get("/api/v1/documents")).json()
            assert [d["id"] for d in listing["documents"]] == [a["id"]]
            assert b_row.id not in [d["id"] for d in listing["documents"]]
            # default 用户拿 alice 的文档 → 404
            r = await http.get(f"/api/v1/documents/{b_row.id}")
            assert r.status_code == 404
    finally:
        await sv.aclose()


async def test_get_missing_is_404(tmp_path: Path) -> None:
    sv = await _services(tmp_path, FakeParseTool())
    try:
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=create_app(sv)), base_url="http://t"
        ) as http:
            assert (await http.get("/api/v1/documents/nope")).status_code == 404
    finally:
        await sv.aclose()


# ---------------------------------------------------------------- 解析


async def test_parse_runs_in_background_and_records_result(tmp_path: Path) -> None:
    fake = FakeParseTool(delay=0.05)
    sv = await _services(tmp_path, fake)
    try:
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=create_app(sv)), base_url="http://t"
        ) as http:
            doc = (await _upload(http)).json()
            r = await http.post(f"/api/v1/documents/{doc['id']}/parse")
            assert r.status_code == 202, r.text
            assert r.json()["status"] == STATUS_PARSING

            final = await _wait_status(http, doc["id"])
            assert final["status"] == STATUS_PARSED
            assert final["parse_task_id"] == "task-fake"
            assert final["parse_result"]["files"][0]["path"] == "auto/full.md"
            assert final["parsed_at"] is not None
            # 工具收到的是文档的 blob_ref 和文件名
            assert fake.calls == [{"pdf_blob_ref": doc["sha256"], "filename": "paper.pdf"}]
    finally:
        await sv.aclose()


async def test_parse_twice_while_running_is_409(tmp_path: Path) -> None:
    fake = FakeParseTool(delay=0.3)
    sv = await _services(tmp_path, fake)
    try:
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=create_app(sv)), base_url="http://t"
        ) as http:
            doc = (await _upload(http)).json()
            assert (await http.post(f"/api/v1/documents/{doc['id']}/parse")).status_code == 202
            r = await http.post(f"/api/v1/documents/{doc['id']}/parse")
            assert r.status_code == 409
            assert r.json()["error"]["code"] == "ALREADY_PARSING"
            await _wait_status(http, doc["id"])
            assert len(fake.calls) == 1
    finally:
        await sv.aclose()


async def test_reparse_after_done_is_allowed(tmp_path: Path) -> None:
    """解析完成后可以重新触发（覆盖结果）。"""
    fake = FakeParseTool()
    sv = await _services(tmp_path, fake)
    try:
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=create_app(sv)), base_url="http://t"
        ) as http:
            doc = (await _upload(http)).json()
            await http.post(f"/api/v1/documents/{doc['id']}/parse")
            await _wait_status(http, doc["id"])
            r = await http.post(f"/api/v1/documents/{doc['id']}/parse")
            assert r.status_code == 202
            await _wait_status(http, doc["id"])
            assert len(fake.calls) == 2
    finally:
        await sv.aclose()


async def test_tool_failure_becomes_failed_status(tmp_path: Path) -> None:
    fake = FakeParseTool(fail=True)
    sv = await _services(tmp_path, fake)
    try:
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=create_app(sv)), base_url="http://t"
        ) as http:
            doc = (await _upload(http)).json()
            await http.post(f"/api/v1/documents/{doc['id']}/parse")
            final = await _wait_status(http, doc["id"])
            assert final["status"] == STATUS_FAILED
            assert "GPU OOM" in (final["parse_error"] or "")
            assert final["parse_result"] is None
    finally:
        await sv.aclose()


async def test_tool_exception_becomes_failed_status(tmp_path: Path) -> None:
    """后台任务抛异常也必须落到状态里，不能让文档卡在 parsing。"""
    fake = FakeParseTool(raise_exc=True)
    sv = await _services(tmp_path, fake)
    try:
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=create_app(sv)), base_url="http://t"
        ) as http:
            doc = (await _upload(http)).json()
            await http.post(f"/api/v1/documents/{doc['id']}/parse")
            final = await _wait_status(http, doc["id"])
            assert final["status"] == STATUS_FAILED
            assert "RuntimeError" in (final["parse_error"] or "")
    finally:
        await sv.aclose()


async def test_parse_missing_or_foreign_document(tmp_path: Path) -> None:
    sv = await _services(tmp_path, FakeParseTool())
    try:
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=create_app(sv)), base_url="http://t"
        ) as http:
            assert (await http.post("/api/v1/documents/nope/parse")).status_code == 404
            other, _ = await sv.documents().upload(PDF2, "o.pdf", user_id="bob")
            assert (await http.post(f"/api/v1/documents/{other}/parse")).status_code == 404
    finally:
        await sv.aclose()


# ---------------------------------------------------------------- 删除


async def test_delete_document_removes_blobs_record_and_view(tmp_path: Path) -> None:
    """删文档：PDF blob、产物 blob、目录视图、documents 记录全部删除。"""
    fake = FakeParseTool()
    sv = await _services(tmp_path, fake)
    # 让目录视图落本地，验证也被清掉
    sv.settings.documents_root = tmp_path / "docs"
    try:
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=create_app(sv)), base_url="http://t"
        ) as http:
            doc = (await _upload(http)).json()
            await http.post(f"/api/v1/documents/{doc['id']}/parse")
            await _wait_status(http, doc["id"])
            store = sv.store_for("default")
            # 假工具不写 blob；把 parse_result 里的假引用改指向一个真实 blob，让删除有东西可删。
            # 整体重赋值（而不是原地改字典），否则 SQLAlchemy 检测不到 JSON 列变化。
            artifact_ref = await store.put(b"artifact", "text/markdown")
            async with sv.db.session("default") as s:
                from drugpaper.persistence.models import DocumentRow

                row = await s.get(DocumentRow, doc["id"])
                assert row is not None and row.parse_result is not None
                pr = dict(row.parse_result)
                pr["files"] = [{"path": "auto/full.md", "blob_ref": artifact_ref}]
                row.parse_result = pr
            assert await store.exists(doc["sha256"])
            assert await store.exists(artifact_ref)

            removed = await sv.documents().delete(doc["id"], user_id="default")
            assert removed == 2  # PDF + 产物
            assert not await store.exists(doc["sha256"])
            assert not await store.exists(artifact_ref)
            # 记录没了
            assert (await http.get(f"/api/v1/documents/{doc['id']}")).status_code == 404
            # 目录视图被清
            assert not (tmp_path / "docs" / "default" / doc["sha256"][:16]).exists()
    finally:
        await sv.aclose()


async def test_delete_document_keeps_blob_shared_with_other_document(tmp_path: Path) -> None:
    """blob 是内容寻址的：被其他文档引用的 blob 不能删。"""
    sv = await _services(tmp_path, FakeParseTool())
    try:
        store = sv.store_for("default")
        a, _ = await sv.documents().upload(PDF, "a.pdf", user_id="default")
        # 用户上传的图片 blob 恰好和 a 的 PDF 相同内容（极端情况，但验证保护逻辑）
        img_ref = await store.put(PDF, "application/octet-stream")
        assert img_ref == a.sha256
        b, _ = await sv.documents().upload(PDF2, "b.pdf", user_id="default")
        # b 的 parse_result 引用了 a 的 blob
        async with sv.db.session("default") as s:
            from sqlalchemy import select as sa_select

            from drugpaper.persistence.models import DocumentRow

            row = (await s.execute(sa_select(DocumentRow).where(DocumentRow.id == b.id))).scalar_one()
            row.parse_result = {"files": [{"path": "x", "blob_ref": img_ref}]}
        await sv.documents().delete(a.id, user_id="default")
        # a 的 blob 被 b 引用，还在
        assert await store.exists(img_ref)
        # 删 b 后没人引用了，才删
        removed = await sv.documents().delete(b.id, user_id="default")
        assert removed == 2  # b 的 PDF + 共享 blob
        assert not await store.exists(img_ref)
    finally:
        await sv.aclose()


async def test_delete_document_missing_or_foreign_is_404(tmp_path: Path) -> None:
    sv = await _services(tmp_path, FakeParseTool())
    try:
        with pytest.raises(DocumentError) as exc:
            await sv.documents().delete("nope", user_id="default")
        assert exc.value.status == 404
        other, _ = await sv.documents().upload(PDF, "o.pdf", user_id="bob")
        with pytest.raises(DocumentError) as exc:
            await sv.documents().delete(other.id, user_id="default")
        assert exc.value.status == 404
    finally:
        await sv.aclose()
