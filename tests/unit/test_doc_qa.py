"""doc_qa Agent 与文档业务工具：scope 动态开放、检索、看图、无文档时拒绝。"""

from __future__ import annotations

from pathlib import Path

from drugpaper.config.settings import Settings
from drugpaper.gateway.base import ChatRequest, ChatResponse, ToolCall, Usage
from drugpaper.services import Services
from drugpaper.tools.protocol import ToolContext

ROOT = Path(__file__).resolve().parents[2]
SKILLS_ROOT = ROOT / "skills"
PDF = b"%PDF-1.4\n%unit test pdf\n%%EOF\n"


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


class ToolSpyModel:
    """记录每轮请求暴露给模型的工具名，直接提交答案。"""

    def __init__(self) -> None:
        self.tool_names: list[set[str]] = []

    async def chat(self, req: ChatRequest, *, task: str = "default") -> ChatResponse:
        self.tool_names.append({t.name for t in req.tools})
        return ChatResponse(
            tool_calls=[
                ToolCall(
                    id="submit1",
                    name="submit_answer",
                    arguments={"answer": "done", "citations": [], "warnings": []},
                )
            ],
            usage=Usage(input_tokens=1, output_tokens=1),
            model="fake",
        )


async def test_doc_qa_scope_tools_only_when_bound(tmp_path: Path) -> None:
    """无文档时只开放 load_image；绑定文档（scope_id）后追加 search_document/lookup_figure。"""
    services = Services.from_settings(_settings(tmp_path))
    model = ToolSpyModel()
    services.model_override = model
    await services.db.create_all()
    try:
        runner = await services.runner()

        # 无 scope_id：只有 load_image
        r1 = await runner.run("doc_qa", "hi", user_id="default")
        assert r1.stop_reason == "answered"
        assert "search_document" not in model.tool_names[0]
        assert "load_image" in model.tool_names[0]

        # 绑定 scope_id：追加检索工具
        r2 = await runner.run("doc_qa", "hi", user_id="default", scope_id="doc_x")
        assert r2.stop_reason == "answered"
        assert {"search_document", "lookup_figure"} <= model.tool_names[1]
    finally:
        await services.aclose()


async def test_search_document_requires_bound_document(tmp_path: Path) -> None:
    services = Services.from_settings(_settings(tmp_path))
    await services.db.create_all()
    try:
        bundle = await services.skills()
        ctx = ToolContext(run_id="r", trace_id="t", scope_id=None)
        result = await bundle.tools.invoke(
            ctx,
            ToolCall(id="c", name="search_document", arguments={"query": "SAR"}),
            allowed={"search_document"},
        )
        assert result.ok is False
        assert "未绑定文档" in (result.error or "")
    finally:
        await services.aclose()


async def test_search_document_returns_segments(tmp_path: Path) -> None:
    services = Services.from_settings(_settings(tmp_path))
    await services.db.create_all()
    try:
        # 登记一份已解析文档，parse_result 带 merged.md blob
        doc_row, _ = await services.documents().upload(PDF, "paper.pdf", user_id="default")
        merged = "# Results\n\nThe SAR analysis showed activity.\n\n## Discussion\n\nNo further findings."
        blob_ref = await services.store_for("default").put(merged.encode(), "text/markdown")
        async with services.db.session("default") as s:
            doc = await s.get(type(doc_row), doc_row.id)
            doc.status = "parsed"
            doc.parse_result = {
                "files": [{"path": "auto_merged.md", "blob_ref": blob_ref, "content_type": "text/markdown"}]
            }

        bundle = await services.skills()
        ctx = ToolContext(run_id="r", trace_id="t", scope_id=doc_row.id)
        result = await bundle.tools.invoke(
            ctx,
            ToolCall(id="c", name="search_document", arguments={"query": "SAR analysis"}),
            allowed={"search_document"},
        )
        assert result.ok is True
        assert result.data is not None
        assert result.refs == ["seg_0"]
        assert "SAR analysis showed activity" in result.data["segments"][0]["content"]
    finally:
        await services.aclose()


async def _seed_parsed_md(services: Services, markdown: str) -> str:
    """登记已解析文档（merged.md 内容自定义），返回 doc_id。"""
    doc_row, _ = await services.documents().upload(PDF, "paper.pdf", user_id="default")
    blob_ref = await services.store_for("default").put(markdown.encode(), "text/markdown")
    async with services.db.session("default") as s:
        doc = await s.get(type(doc_row), doc_row.id)
        doc.status = "parsed"
        doc.parse_result = {
            "files": [{"path": "auto_merged.md", "blob_ref": blob_ref, "content_type": "text/markdown"}]
        }
    return doc_row.id


async def test_search_document_stemming_matches_variants(tmp_path: Path) -> None:
    """词干归一：modulator ↔ modulation、clinical ↔ clinically 互认（停用词不入打分）。"""
    services = Services.from_settings(_settings(tmp_path))
    await services.db.create_all()
    try:
        md = (
            "# Results\n\nThe compound is a positive allosteric modulator tested in clinical trials.\n\n"
            "## References\n\nCohen, M. P.; Watson, B. M.; Tupper, D."
        )
        doc_id = await _seed_parsed_md(services, md)
        bundle = await services.skills()
        ctx = ToolContext(run_id="r", trace_id="t", scope_id=doc_id)
        result = await bundle.tools.invoke(
            ctx,
            ToolCall(id="c", name="search_document", arguments={"query": "modulation clinically of the"}),
            allowed={"search_document"},
        )
        assert result.ok is True
        segs = result.data["segments"]
        assert segs and "allosteric modulator" in segs[0]["content"]  # 变体命中正文段
    finally:
        await services.aclose()


async def test_search_document_downweights_references(tmp_path: Path) -> None:
    """REFERENCES 段降权：正文段与人名堆同词命中时正文段排前。"""
    services = Services.from_settings(_settings(tmp_path))
    await services.db.create_all()
    try:
        md = (
            "# Results\n\nDopamine receptor modulator improves activity in vivo.\n\n"
            "# References\n\nWatson, D.; Cohen, M. Dopamine receptor modulator. J. Med. Chem. 2020."
        )
        doc_id = await _seed_parsed_md(services, md)
        bundle = await services.skills()
        ctx = ToolContext(run_id="r", trace_id="t", scope_id=doc_id)
        result = await bundle.tools.invoke(
            ctx,
            ToolCall(id="c", name="search_document", arguments={"query": "dopamine receptor modulator"}),
            allowed={"search_document"},
        )
        assert result.ok is True
        segs = result.data["segments"]
        assert segs[0]["heading_path"] == ["Results"]  # 正文段排前
        assert segs[0]["score"] == 3.0  # 全权重命中 3 词
        assert any(s["heading_path"] == ["References"] for s in segs)  # 降权段仍可见
        assert all(s["score"] <= 0.6 for s in segs if s["heading_path"] == ["References"])  # 3×0.2
    finally:
        await services.aclose()
