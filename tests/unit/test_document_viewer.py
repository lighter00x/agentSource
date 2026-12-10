"""文档查看器清单与图像上下文注入链路（docs/design/pdf-viewer-backend.md §8）。

- 第 1–8 项：``GET /documents/{id}/viewer`` 契约、assets 收集规则、错误语义、``page_count`` 回填；
- 第 9–10 项：查看器「右键添加图像/表格块到会话上下文」——复用既有 ``POST /messages``
  的 ``image_blob_refs`` 管道（后端零生产代码改动），此处做回归验证。

用 SQLite + 本地 BlobStore + 假 parse_result / 假模型，不访问 MinerU / 真实模型。
"""

from __future__ import annotations

import asyncio
import base64
import logging
from pathlib import Path
from typing import Any

import httpx2
import orjson
import pytest
from pydantic import BaseModel
from sqlalchemy import select as sa_select

from drugpaper.api.app import create_app
from drugpaper.config.settings import Settings
from drugpaper.documents.service import STATUS_FAILED, STATUS_PARSED, STATUS_PARSING, STATUS_UPLOADED
from drugpaper.gateway.base import ChatRequest, ChatResponse, ImagePart, ToolCall, Usage
from drugpaper.persistence.models import DocumentRow, MessageRow
from drugpaper.services import Services
from drugpaper.tools.protocol import ToolContext, ToolResult, tool
from drugpaper.tools.registry import ToolRegistry

ROOT = Path(__file__).resolve().parents[2]
SKILLS_ROOT = ROOT / "skills"
PDF = b"%PDF-1.4\n%unit test pdf\n%%EOF\n"
# 1x1 PNG（与 test_images.py 相同）：供 image_blob_refs 解析链路使用
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
)
# 内部存储布局探针：绝不能出现在查看器响应里
LEAK = "s3://leak/documents/"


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


# ---------------------------------------------------------------- 假产物夹具

# 缩微 layout.json（结构与真实样例一致）：3 页；图像/表格块的引用覆盖两种形态——
# 有 merged_img_path（成图，img_path 同指成图目录）与仅 img_path（停留在 images/ 中间产物）。
LAYOUT: list[dict[str, Any]] = [
    {
        "page_idx": 0,
        "page_size": [607.408, 800.901],
        "para_blocks": [
            {"type": "title", "bbox": [1.0, 2.0, 3.0, 4.0], "page_idx": 0, "text": "Title"},
            {
                "type": "image_body",
                "bbox": [5.0, 6.0, 7.0, 8.0],
                "page_idx": 0,
                "img_path": "merged_images/m01.jpg",
                "merged_img_path": "merged_images/m01.jpg",
                "caption_text": "Figure 1",
            },
            {
                "type": "image_body",
                "bbox": [9.0, 10.0, 11.0, 12.0],
                "page_idx": 0,
                "img_path": "images/i01.jpg",
            },
        ],
    },
    {
        "page_idx": 1,
        "page_size": [607.408, 800.901],
        "para_blocks": [
            {
                "type": "table_body",
                "bbox": [1.0, 1.0, 2.0, 2.0],
                "page_idx": 1,
                "img_path": "merged_images/m02.jpg",
                "merged_img_path": "merged_images/m02.jpg",
                "caption_text": "Table 1",
                "sub_blocks": [
                    {"type": "table_caption", "bbox": [1.0, 0.5, 2.0, 1.0], "text": "Table 1", "page_idx": 1}
                ],
            }
        ],
    },
    {
        "page_idx": 2,
        "page_size": [607.408, 800.901],
        "para_blocks": [{"type": "text", "bbox": [0.0, 0.0, 1.0, 1.0], "page_idx": 2, "text": "body"}],
    },
]


def _block_image_paths(layout: list[dict[str, Any]]) -> list[str]:
    """镜像前端弹窗解析规则：图像/表格块 merged_img_path 优先，无则回退 img_path。"""
    out: list[str] = []
    for page in layout:
        for block in page.get("para_blocks", []):
            if block.get("type") not in ("image_body", "table_body"):
                continue
            p = block.get("merged_img_path") or block.get("img_path")
            if isinstance(p, str):
                out.append(p)
    return out


async def _put(sv: Services, data: bytes, content_type: str) -> str:
    return await sv.store_for("default").put(data, content_type)


async def _fake_viewer_files(sv: Services) -> list[dict[str, Any]]:
    """仿真实样例结构的假产物全集：必需源、可选源、图片资产（两前缀）、应被过滤的条目。

    每个条目带 ``local_path`` / ``doc_out`` 泄漏探针（真实数据含这些键，查看器响应不得透出）。
    """
    md = await _put(sv, b"# md", "text/markdown")
    jpg = await _put(sv, b"\xff\xd8\xff\xe0jpeg-a", "image/jpeg")
    jpg2 = await _put(sv, b"\xff\xd8\xff\xe0jpeg-b", "image/jpeg")
    merged_pdf = await _put(sv, b"%PDF-merged", "application/pdf")
    origin_pdf = await _put(sv, b"%PDF-origin", "application/pdf")
    layout_json = await _put(sv, orjson.dumps(LAYOUT), "application/json")
    return [
        {
            "path": "auto/full.md",
            "blob_ref": md,
            "bytes": 4,
            "content_type": "text/markdown",
            "local_path": LEAK,
        },
        {
            "path": "auto_content_list.json",
            "blob_ref": md,
            "bytes": 4,
            "content_type": "application/json",
            "local_path": LEAK,
        },
        {
            "path": "debug_spans/auto_spans.pdf",
            "blob_ref": merged_pdf,
            "bytes": 11,
            "content_type": "application/pdf",
            "local_path": LEAK,
        },
        {
            "path": "auto_origin.pdf",
            "blob_ref": origin_pdf,
            "bytes": 11,
            "content_type": "application/pdf",
            "local_path": LEAK,
        },
        {
            "path": "auto_merged.pdf",
            "blob_ref": merged_pdf,
            "bytes": 11,
            "content_type": "application/pdf",
            "local_path": LEAK,
        },
        {
            "path": "auto_layout.json",
            "blob_ref": layout_json,
            "bytes": len(orjson.dumps(LAYOUT)),
            "content_type": "application/json",
            "local_path": LEAK,
        },
        {
            "path": "merged_images/m01.jpg",
            "blob_ref": jpg,
            "bytes": 12,
            "content_type": "image/jpeg",
            "local_path": LEAK,
        },
        {
            "path": "merged_images/m02.jpg",
            "blob_ref": jpg2,
            "bytes": 12,
            "content_type": "image/jpeg",
            "local_path": LEAK,
        },
        {
            "path": "images/i01.jpg",
            "blob_ref": jpg,
            "bytes": 12,
            "content_type": "image/jpeg",
            "local_path": LEAK,
        },
        {
            "path": "images/i02.jpg",
            "blob_ref": jpg2,
            "bytes": 12,
            "content_type": "image/jpeg",
            "local_path": LEAK,
        },
        # images/ 前缀但非图片：验证 content_type 过滤
        {
            "path": "images/notes.txt",
            "blob_ref": md,
            "bytes": 4,
            "content_type": "text/plain",
            "local_path": LEAK,
        },
    ]


async def _make_doc(
    sv: Services,
    files: list[dict[str, Any]] | None = None,
    *,
    status: str = STATUS_PARSED,
    page_count: int | None = 17,
    parse_error: str | None = None,
) -> DocumentRow:
    """直接构造文档行（不走解析后台）；默认 parsed + 17 页（模拟真实样例）。"""
    row, _ = await sv.documents().upload(PDF, "paper.pdf", user_id="default")
    async with sv.db.session("default") as s:
        fresh = await s.get(DocumentRow, row.id)
        assert fresh is not None
        fresh.status = status
        fresh.page_count = page_count
        fresh.parse_error = parse_error
        fresh.parse_result = {
            "task_id": "task-fake",
            "doc_out": "/srv/auto",
            "files": files if files is not None else await _fake_viewer_files(sv),
        }
    return row


class ParseArgs(BaseModel):
    pdf_blob_ref: str
    filename: str = "document.pdf"


class FakeParseTool:
    """mineru_parse 替身：返回脚本化 files（blob 由测试预先写入 store，模拟 _ingest 已完成）。"""

    def __init__(self, files: list[dict[str, Any]]) -> None:
        self.files = files
        self.registry = ToolRegistry([])

        @tool("mineru_parse", "fake", timeout_s=10)
        async def _run(ctx: ToolContext, args: ParseArgs) -> ToolResult:
            return ToolResult(
                ok=True,
                data={
                    "task_id": "task-fake",
                    "doc_out": "/x/auto",
                    "source": {"pdf_blob_ref": args.pdf_blob_ref, "filename": args.filename},
                    "files": self.files,
                },
                refs=[f["blob_ref"] for f in self.files if isinstance(f.get("blob_ref"), str)],
            )

        self.tool = _run
        self.registry.register(_run)


async def _wait_status(http: httpx2.AsyncClient, doc_id: str, max_wait_s: float = 5.0) -> dict[str, Any]:
    body: dict[str, Any] = {}
    for _ in range(int(max_wait_s / 0.02)):
        body = (await http.get(f"/api/v1/documents/{doc_id}")).json()
        if body["status"] in (STATUS_PARSED, STATUS_FAILED):
            return body
        await asyncio.sleep(0.02)
    raise AssertionError(f"文档未在 {max_wait_s}s 内结束解析，最后状态：{body.get('status')}")


class ImageSpyModel:
    """记录请求中的 ImagePart（验证 image_blob_refs 解析后到达模型），直接提交答案。"""

    def __init__(self) -> None:
        self.requests: list[ChatRequest] = []

    async def chat(self, req: ChatRequest, *, task: str = "default") -> ChatResponse:
        self.requests.append(req)
        return ChatResponse(
            tool_calls=[
                ToolCall(
                    id="sub",
                    name="submit_answer",
                    arguments={"answer": "看到了", "citations": [], "warnings": []},
                )
            ],
            usage=Usage(input_tokens=1, output_tokens=1),
            model="fake",
        )


# ---------------------------------------------------------------- 1-2：契约与收集规则


async def test_viewer_manifest_contract(tmp_path: Path) -> None:
    """§8-1：parsed 文档返回 §4 结构；各字段与 files[] 原始条目一致；无内部布局泄漏。"""
    sv = Services.from_settings(_settings(tmp_path))
    await sv.db.create_all()
    try:
        files = await _fake_viewer_files(sv)
        row = await _make_doc(sv, files)
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=create_app(sv)), base_url="http://t"
        ) as http:
            r = await http.get(f"/api/v1/documents/{row.id}/viewer")
            assert r.status_code == 200, r.text
            body = r.json()

        assert set(body.keys()) == {"document_id", "status", "page_count", "pdf", "layout_json", "assets"}
        assert body["document_id"] == row.id
        assert body["status"] == STATUS_PARSED
        assert body["page_count"] == 17

        by_path = {f["path"]: f for f in files}
        for key, path in (("merged", "auto_merged.pdf"), ("origin", "auto_origin.pdf")):
            item = body["pdf"][key]
            src = by_path[path]
            assert item["blob_ref"] == src["blob_ref"]
            assert item["url"] == f"/api/v1/blobs/{src['blob_ref']}"
            assert item["bytes"] == src["bytes"]
            assert item["content_type"] == src["content_type"]

        layout_src = by_path["auto_layout.json"]
        assert body["layout_json"]["blob_ref"] == layout_src["blob_ref"]
        assert body["layout_json"]["url"] == f"/api/v1/blobs/{layout_src['blob_ref']}"
        assert body["layout_json"]["content_type"] == "application/json"

        # 内部存储布局与解析服务器路径不出 API
        serialized = orjson.dumps(body).decode()
        for needle in (
            "local_path",
            "doc_out",
            "task_id",
            "source",
            "warnings",
            "files_count",
            LEAK,
            "/srv/auto",
            "task-fake",
        ):
            assert needle not in serialized, f"查看器响应泄漏内部字段：{needle}"
    finally:
        await sv.aclose()


async def test_viewer_assets_cover_both_prefixes_and_resolve_blocks(tmp_path: Path) -> None:
    """§8-2：assets 含两个前缀的 image 条目、不含非图片；块按解析顺序得出的路径全部命中。"""
    sv = Services.from_settings(_settings(tmp_path))
    await sv.db.create_all()
    try:
        files = await _fake_viewer_files(sv)
        row = await _make_doc(sv, files)
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=create_app(sv)), base_url="http://t"
        ) as http:
            body = (await http.get(f"/api/v1/documents/{row.id}/viewer")).json()

        assert set(body["assets"]) == {
            "merged_images/m01.jpg",
            "merged_images/m02.jpg",
            "images/i01.jpg",
            "images/i02.jpg",
        }
        # md / json / debug pdf / images/ 前缀非图片条目均不进入 assets
        assert "auto/full.md" not in body["assets"]
        assert "auto_layout.json" not in body["assets"]
        assert "images/notes.txt" not in body["assets"]

        # 前端弹窗解析规则（merged_img_path 优先，无则回退 img_path）得出的路径全部可命中：
        # 有 merged_img_path 的块（2 个成图）+ 无 merged_img_path 的块（1 个回退中间产物）
        paths = _block_image_paths(LAYOUT)
        assert paths == ["merged_images/m01.jpg", "images/i01.jpg", "merged_images/m02.jpg"]
        for p in paths:
            assert p in body["assets"], f"块引用的图片未进入 assets：{p}"
    finally:
        await sv.aclose()


# ---------------------------------------------------------------- 3-7：错误语义


async def test_viewer_not_parsed_conflicts(tmp_path: Path) -> None:
    """§8-3：uploaded / parsing → 409 NOT_PARSED；failed → 409 且 message 含 parse_error 摘要。"""
    sv = Services.from_settings(_settings(tmp_path))
    await sv.db.create_all()
    try:
        files = await _fake_viewer_files(sv)
        for status, code, expect_error in (
            (STATUS_UPLOADED, "NOT_PARSED", False),
            (STATUS_PARSING, "NOT_PARSED", False),
            (STATUS_FAILED, "NOT_PARSED", True),
        ):
            row = await _make_doc(
                sv, files, status=status, parse_error="任务失败：GPU OOM" if status == STATUS_FAILED else None
            )
            async with httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=create_app(sv)), base_url="http://t"
            ) as http:
                r = await http.get(f"/api/v1/documents/{row.id}/viewer")
            assert r.status_code == 409, r.text
            err = r.json()["error"]
            assert err["code"] == code
            if expect_error:
                assert "GPU OOM" in err["message"]
    finally:
        await sv.aclose()


async def test_viewer_missing_required_source(tmp_path: Path) -> None:
    """§8-4：parsed 但缺 _merged.pdf 或 *_layout.json → 409 VIEWER_SOURCE_MISSING（两必需源共用）。"""
    sv = Services.from_settings(_settings(tmp_path))
    await sv.db.create_all()
    try:
        files = await _fake_viewer_files(sv)
        for drop_suffix in ("auto_merged.pdf", "auto_layout.json"):
            dropped = [f for f in files if f["path"] != drop_suffix]
            row = await _make_doc(sv, dropped)
            async with httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=create_app(sv)), base_url="http://t"
            ) as http:
                r = await http.get(f"/api/v1/documents/{row.id}/viewer")
            assert r.status_code == 409, r.text
            assert r.json()["error"]["code"] == "VIEWER_SOURCE_MISSING"
    finally:
        await sv.aclose()


async def test_viewer_missing_or_foreign_document_is_404(tmp_path: Path) -> None:
    """§8-5：文档不存在或跨用户 → 404。"""
    sv = Services.from_settings(_settings(tmp_path))
    await sv.db.create_all()
    try:
        files = await _fake_viewer_files(sv)
        row = await _make_doc(sv, files)
        foreign, _ = await sv.documents().upload(b"%PDF-1.4\n%another\n%%EOF\n", "o.pdf", user_id="bob")
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=create_app(sv)), base_url="http://t"
        ) as http:
            assert (await http.get("/api/v1/documents/nope/viewer")).status_code == 404
            # default 用户拿 bob 的文档 → 404
            r = await http.get(f"/api/v1/documents/{foreign.id}/viewer")
            assert r.status_code == 404
            assert r.json()["error"]["code"] == "NOT_FOUND"
            # 同用户的正常文档仍 200（确认上面 404 不是路由问题）
            assert (await http.get(f"/api/v1/documents/{row.id}/viewer")).status_code == 200
    finally:
        await sv.aclose()


async def test_viewer_origin_optional(tmp_path: Path) -> None:
    """§8-6：无 _origin.pdf 时 pdf.origin=null，仍 200。"""
    sv = Services.from_settings(_settings(tmp_path))
    await sv.db.create_all()
    try:
        files = [f for f in await _fake_viewer_files(sv) if f["path"] != "auto_origin.pdf"]
        row = await _make_doc(sv, files)
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=create_app(sv)), base_url="http://t"
        ) as http:
            r = await http.get(f"/api/v1/documents/{row.id}/viewer")
            assert r.status_code == 200, r.text
            body = r.json()
        assert body["pdf"]["origin"] is None
        assert body["pdf"]["merged"] is not None
        assert body["layout_json"] is not None
    finally:
        await sv.aclose()


async def test_viewer_error_body_shape(tmp_path: Path) -> None:
    """§8-7：API 层错误体与既有端点一致（{error:{code,message,details}}）。"""
    sv = Services.from_settings(_settings(tmp_path))
    await sv.db.create_all()
    try:
        files = await _fake_viewer_files(sv)
        row = await _make_doc(sv, files, status=STATUS_UPLOADED)
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=create_app(sv)), base_url="http://t"
        ) as http:
            r = await http.get(f"/api/v1/documents/{row.id}/viewer")
        assert r.status_code == 409
        err = r.json()["error"]
        assert set(err.keys()) == {"code", "message", "details"}
        assert err["code"] == "NOT_PARSED"
        assert err["message"]
        assert isinstance(err["details"], dict)
    finally:
        await sv.aclose()


# ---------------------------------------------------------------- 8：page_count 回填


class _Models:
    async def aclose(self) -> None:
        return None


async def test_finish_backfills_page_count(tmp_path: Path) -> None:
    """§8-8：正常解析 → page_count = layout.json 顶层数组长度（3 页缩微样例）。"""
    sv = Services.from_settings(_settings(tmp_path))
    await sv.db.create_all()
    try:
        files = await _fake_viewer_files(sv)
        sv._skills = type(  # type: ignore[assignment]
            "Bundle", (), {"tools": FakeParseTool(files).registry, "models": _Models()}
        )()
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=create_app(sv)), base_url="http://t"
        ) as http:
            doc = (
                await http.post("/api/v1/documents", files={"file": ("paper.pdf", PDF, "application/pdf")})
            ).json()
            assert (await http.post(f"/api/v1/documents/{doc['id']}/parse")).status_code == 202
            final = await _wait_status(http, doc["id"])
        assert final["status"] == STATUS_PARSED
        assert final["page_count"] == len(LAYOUT)
    finally:
        await sv.aclose()


async def test_finish_bad_layout_keeps_parsed_with_warning(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """§8-8：layout.json 损坏 → 状态仍 parsed、page_count=null、有 warning 日志。"""
    sv = Services.from_settings(_settings(tmp_path))
    await sv.db.create_all()
    try:
        broken = await sv.store_for("default").put(b"not-json{", "application/json")
        files = [
            {
                "path": "auto_merged.pdf",
                "blob_ref": await _put(sv, b"%PDF-m", "application/pdf"),
                "bytes": 7,
                "content_type": "application/pdf",
            },
            {"path": "auto_layout.json", "blob_ref": broken, "bytes": 9, "content_type": "application/json"},
        ]
        sv._skills = type(  # type: ignore[assignment]
            "Bundle", (), {"tools": FakeParseTool(files).registry, "models": _Models()}
        )()
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=create_app(sv)), base_url="http://t"
        ) as http:
            doc = (
                await http.post("/api/v1/documents", files={"file": ("paper.pdf", PDF, "application/pdf")})
            ).json()
            assert (await http.post(f"/api/v1/documents/{doc['id']}/parse")).status_code == 202
            with caplog.at_level(logging.WARNING, logger="drugpaper.documents.service"):
                final = await _wait_status(http, doc["id"])
        assert final["status"] == STATUS_PARSED
        assert final["page_count"] is None
        assert "统计页数失败" in caplog.text
    finally:
        await sv.aclose()


# ---------------------------------------------------------------- 9-10：图像上下文注入链路（回归）


async def test_viewer_image_ref_flows_into_doc_qa_context(tmp_path: Path) -> None:
    """§8-9：doc 绑定会话 POST /messages 带 image_blob_refs（取假产物 images/ 条目 blob_ref）
    → 假模型收到解析后的 ImagePart；messages 行记录 refs。

    复用既有管道：SendMessageRequest → begin_turn 落库 → user_input 组装 ImagePart
    → BlobStoreImageResolver 解析 data_b64 并按实际字节修正 mime。
    """
    sv = Services.from_settings(_settings(tmp_path))
    model = ImageSpyModel()
    sv.model_override = model
    await sv.db.create_all()
    try:
        # 登记文档并标记 parsed：images/ 条目指向真实 PNG blob（MinerU 产物经同一用户 BlobStore 写入）
        row, _ = await sv.documents().upload(PDF, "paper.pdf", user_id="default")
        img_ref = await sv.store_for("default").put(PNG, "image/jpeg")
        async with sv.db.session("default") as s:
            fresh = await s.get(DocumentRow, row.id)
            assert fresh is not None
            fresh.status = STATUS_PARSED
            fresh.parse_result = {
                "task_id": "task-fake",
                "files": [
                    {
                        "path": "images/i01.jpg",
                        "blob_ref": img_ref,
                        "bytes": len(PNG),
                        "content_type": "image/jpeg",
                    }
                ],
            }
        # 普通会话 + 上传升级为文档绑定任务（scope_id=document_id → doc_qa）
        conv = await sv.conversations().create_conversation(workspace_id=None, user_id="default")
        await sv.conversations().create_workspace(
            document_id=row.id, conversation_id=conv.id, user_id="default"
        )

        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=create_app(sv)), base_url="http://t"
        ) as http:
            r = await http.post(
                f"/api/v1/conversations/{conv.id}/messages",
                json={"content": "这个图里是什么", "image_blob_refs": [img_ref]},
            )
            assert r.status_code == 201, r.text

        # 假模型收到解析后的图像：data_b64 非空、mime 按实际字节修正
        parts = [
            p
            for m in model.requests[0].messages
            if isinstance(m.content, list)
            for p in m.content
            if isinstance(p, ImagePart)
        ]
        assert len(parts) == 1
        assert parts[0].blob_ref == img_ref
        assert parts[0].data_b64 == base64.b64encode(PNG).decode()
        assert parts[0].mime == "image/png"

        # messages 行记录 refs（前端可回显缩略图）
        async with sv.db.session("default") as s:
            rows = (
                (await s.execute(sa_select(MessageRow).where(MessageRow.conversation_id == conv.id)))
                .scalars()
                .all()
            )
        user_rows = [m for m in rows if m.role == "user"]
        assert len(user_rows) == 1
        assert user_rows[0].image_blob_refs == [img_ref]
    finally:
        await sv.aclose()


async def test_message_with_too_many_image_refs_is_422(tmp_path: Path) -> None:
    """§8-10：image_blob_refs 超 16 个 → 422（pydantic max_length，标准校验错误体）。"""
    sv = Services.from_settings(_settings(tmp_path))
    await sv.db.create_all()
    try:
        conv = await sv.conversations().create_conversation(workspace_id=None, user_id="default")
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=create_app(sv)), base_url="http://t"
        ) as http:
            r = await http.post(
                f"/api/v1/conversations/{conv.id}/messages",
                json={"content": "x", "image_blob_refs": ["0" * 64] * 17},
            )
        assert r.status_code == 422
        err = r.json()["error"]
        assert err["code"] == "VALIDATION_ERROR"
        assert any("image_blob_refs" in str(e.get("loc", [])) for e in err["details"]["errors"])
    finally:
        await sv.aclose()
