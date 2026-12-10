"""explorer 子 Agent 自主探索后端（docs/design/explorer-subagent.md §12 测试计划映射）。

- §12-1/2/3：search_layout / list_figures / render_pages 三工具契约与显式失败；
- §12-4：explore_document 嵌套运行（假子模型脚本化 search_layout → submit findings）、
  隔离断言（主 thread 无探索消息 / 子 thread checkpoint 已删）、缓存与可选工具降级；
- §12-5：失败语义（预算耗尽 / 子 runtime 异常 / 主轮不中断）；
- §12-6：explore.* SSE 事件序列（捕获型回调，含多轮 explore 按 id 区分）；
- §12-7：GET /runs/{run_id}/children 端点；
- §12-8：7 天清理。

用 SQLite + 本地 BlobStore + 假模型 + PyMuPDF 内存 PDF，不访问真实外部服务。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx2
import orjson
import pymupdf
import pytest
from sqlalchemy import select as sa_select

from drugpaper.agent.interfaces import StreamCallback
from drugpaper.api.app import create_app
from drugpaper.config.settings import Settings
from drugpaper.documents.explorer import explore_document_tool
from drugpaper.documents.tools import document_tools
from drugpaper.domain.ids import new_id
from drugpaper.gateway.base import ChatRequest, ChatResponse, ImagePart, ToolCall, Usage
from drugpaper.persistence.models import DocumentRow, RunRow
from drugpaper.services import Services
from drugpaper.tools.protocol import ToolContext
from drugpaper.tools.registry import ToolRegistry

ROOT = Path(__file__).resolve().parents[2]
SKILLS_ROOT = ROOT / "skills"
PDF_PAGES = 3

FINDINGS_PAYLOAD: dict[str, Any] = {
    "query": "compound A synthesis route",
    "findings": [
        {
            "kind": "text",
            "ref": "blk:0:1",
            "page_idx": 0,
            "quote": "The synthesis route of compound A is described.",
            "relevance": "直接描述合成路线",
        }
    ],
    "conclusion": "合成路线在第 0 页正文描述。",
    "gaps": [],
    "confidence": "high",
}


def _settings(tmp_path: Path) -> Settings:
    # 注：带 validation_alias 的字段（YOLO_URL / MOLPARSER_URL / MINERU_URL 等）在 init 时
    # 必须用 alias 名传参（字段名会被忽略）；_env_file=None 隔离本机 .env。
    return Settings(
        _env_file=None,
        database_url=f"sqlite:///{tmp_path / 'db.sqlite'}",
        blob_root=tmp_path / "blobs",
        documents_root=None,
        runs_dir=tmp_path / "runs",
        skills_root=SKILLS_ROOT,
        skills_watch_enabled=False,
        redis_url="",
        trace_jsonl=False,
        models_config_path=ROOT / "config/models.yaml",
        # 显式置空可选服务地址：分子 / 解析工具条件注册不发生（explorer 的 optional 降级路径）
        YOLO_URL="",
        MOLPARSER_URL="",
        MINERU_URL="",
    )


# 缩微 layout.json：p0 有 title/text 与 caption_text 形态的图表块；p1 有 img_caption
# 数组形态的图表块（无 text/caption_text）——覆盖 _block_text 的全部兼容路径。
LAYOUT: list[dict[str, Any]] = [
    {
        "page_idx": 0,
        "page_size": [200, 100],
        "para_blocks": [
            {"type": "title", "bbox": [1.0, 2.0, 3.0, 4.0], "page_idx": 0, "text": "Synthesis Route"},
            {
                "type": "text",
                "bbox": [1.0, 2.0, 3.0, 4.0],
                "page_idx": 0,
                "text": "The synthesis route of compound A is described.",
            },
            {
                "type": "image_body",
                "bbox": [5.0, 6.0, 7.0, 8.0],
                "page_idx": 0,
                "img_path": "merged_images/m01.jpg",
                "merged_img_path": "merged_images/m01.jpg",
                "caption_text": "Figure 1 structure",
            },
        ],
    },
    {
        "page_idx": 1,
        "page_size": [200, 100],
        "para_blocks": [
            {
                "type": "image_body",
                "bbox": [9.0, 10.0, 11.0, 12.0],
                "page_idx": 1,
                "img_path": "images/i01.jpg",
                "img_caption": [{"type": "image_caption_text", "text": "Figure 2 chart"}],
            }
        ],
    },
    {
        "page_idx": 2,
        "page_size": [200, 100],
        "para_blocks": [{"type": "text", "bbox": [0.0, 0.0, 1.0, 1.0], "page_idx": 2, "text": "body"}],
    },
]


def _make_pdf(pages: int = PDF_PAGES) -> bytes:
    with pymupdf.open() as doc:
        for i in range(pages):
            page = doc.new_page(width=200, height=100)
            page.insert_text((10, 30), f"Page {i}")
        return doc.tobytes()


async def _services(tmp_path: Path, model: Any = None) -> Services:
    sv = Services.from_settings(_settings(tmp_path))
    if model is not None:
        sv.model_override = model
    await sv.db.create_all()
    return sv


async def _fake_files(sv: Services) -> list[dict[str, Any]]:
    store = sv.store_for("default")
    pdf = _make_pdf()
    md = await store.put(b"# paper", "text/markdown")
    origin = await store.put(pdf, "application/pdf")
    layout = await store.put(orjson.dumps(LAYOUT), "application/json")
    fig = await store.put(b"\xff\xd8\xff\xe0jpeg-a", "image/jpeg")
    return [
        {"path": "auto/full.md", "blob_ref": md, "content_type": "text/markdown"},
        {"path": "auto_layout.json", "blob_ref": layout, "content_type": "application/json"},
        {"path": "auto_origin.pdf", "blob_ref": origin, "content_type": "application/pdf"},
        {"path": "auto_merged.pdf", "blob_ref": origin, "content_type": "application/pdf"},
        {"path": "merged_images/m01.jpg", "blob_ref": fig, "content_type": "image/jpeg"},
    ]


async def _seed_doc(
    sv: Services, files: list[dict[str, Any]], *, status: str = "parsed", user_id: str = "default"
) -> str:
    doc_id = new_id("doc")
    async with sv.db.session(user_id) as s:
        s.add(
            DocumentRow(
                id=doc_id,
                user_id=user_id,
                filename="paper.pdf",
                pdf_blob_ref="0" * 64,
                sha256=f"{new_id('sha'):0<64}",  # uq(user_id, sha256)：同测试多次 seed 需唯一
                bytes=16,
                status=status,
                parse_result={"task_id": "t", "files": files},
            )
        )
    return doc_id


def _registry(sv: Services, *, with_explorer: bool = False) -> ToolRegistry:
    tools = [*document_tools(sv.db, sv.store_for)]
    if with_explorer:
        tools.append(explore_document_tool(sv.db, sv.runner))
    return ToolRegistry(tools)


def _ctx(scope: str | None, run_id: str = "run_tools", stream: Any = None) -> ToolContext:
    return ToolContext(run_id=run_id, trace_id="trace_tools", scope_id=scope, stream=stream)


# ---------------------------------------------------------------- §12-1/2/3 工具


async def test_search_layout_hits_text_block(tmp_path: Path) -> None:
    sv = await _services(tmp_path)
    try:
        doc_id = await _seed_doc(sv, await _fake_files(sv))
        result = await _registry(sv).invoke(
            _ctx(doc_id), ToolCall(id="c1", name="search_layout", arguments={"query": "synthesis"})
        )
        assert result.ok, result.error
        hits = result.data["hits"]
        assert hits and hits[0]["page_idx"] == 0
        assert "synthesis" in hits[0]["text"].lower()
        # 每条命中自带 ref（blk:{page}:{i}，与 refs 同源）——模型不再自行拼造编号
        assert hits[0]["ref"].startswith("blk:0:")
        assert all(h["ref"] in result.refs for h in hits)
        assert "blk:0:1" in result.refs  # 块引用稳定且与命中对齐（title 块同时命中属正常）
    finally:
        await sv.aclose()


async def test_search_layout_hits_figure_caption_with_image_path(tmp_path: Path) -> None:
    sv = await _services(tmp_path)
    try:
        doc_id = await _seed_doc(sv, await _fake_files(sv))
        result = await _registry(sv).invoke(
            _ctx(doc_id), ToolCall(id="c1", name="search_layout", arguments={"query": "figure"})
        )
        assert result.ok, result.error
        hits = result.data["hits"]
        # caption 两种形态（caption_text / img_caption 数组）都可检索，且带图表路径
        assert len(hits) >= 2
        merged = [h for h in hits if str(h.get("merged_img_path", "")).startswith("merged_images/")]
        assert merged, hits  # 有 merged_img_path 的成图块被返回
        # caption 检索命中的图表块也带 ref（模型引用 caption 依据时可直接使用）
        assert all(h["ref"].startswith("blk:") for h in hits)
        assert all(h["ref"] in result.refs for h in hits)
        assert all(r.startswith("blk:") for r in result.refs)
    finally:
        await sv.aclose()


async def test_search_layout_no_hit_returns_empty(tmp_path: Path) -> None:
    sv = await _services(tmp_path)
    try:
        doc_id = await _seed_doc(sv, await _fake_files(sv))
        result = await _registry(sv).invoke(
            _ctx(doc_id), ToolCall(id="c1", name="search_layout", arguments={"query": "zzz"})
        )
        assert result.ok
        assert result.data["hits"] == []
        assert result.refs == []
    finally:
        await sv.aclose()


async def test_search_layout_requires_scope(tmp_path: Path) -> None:
    sv = await _services(tmp_path)
    try:
        result = await _registry(sv).invoke(
            _ctx(None), ToolCall(id="c1", name="search_layout", arguments={"query": "x"})
        )
        assert result.ok is False
        assert "未绑定文档" in (result.error or "")
    finally:
        await sv.aclose()


async def test_list_figures_per_page(tmp_path: Path) -> None:
    sv = await _services(tmp_path)
    try:
        doc_id = await _seed_doc(sv, await _fake_files(sv))
        registry = _registry(sv)
        all_figs = await registry.invoke(_ctx(doc_id), ToolCall(id="c1", name="list_figures", arguments={}))
        assert all_figs.ok, all_figs.error
        assert len(all_figs.data["figures"]) == 2  # p0 + p1
        assert all_figs.refs == []  # 路径不是稳定对象 ID，不进 refs
        p1 = await registry.invoke(
            _ctx(doc_id), ToolCall(id="c2", name="list_figures", arguments={"page_idx": 1})
        )
        assert p1.data["figures"][0]["caption_text"] == "Figure 2 chart"  # img_caption 数组形态
        empty = await registry.invoke(
            _ctx(doc_id), ToolCall(id="c3", name="list_figures", arguments={"page_idx": 2})
        )
        assert empty.data["figures"] == []
        denied = await registry.invoke(_ctx(None), ToolCall(id="c4", name="list_figures", arguments={}))
        assert denied.ok is False
    finally:
        await sv.aclose()


async def test_render_pages_single_and_grid(tmp_path: Path) -> None:
    sv = await _services(tmp_path)
    try:
        store = sv.store_for("default")
        doc_id = await _seed_doc(sv, await _fake_files(sv))
        registry = _registry(sv)
        single = await registry.invoke(
            _ctx(doc_id), ToolCall(id="c1", name="render_pages", arguments={"pages": [0, 1]})
        )
        assert single.ok, single.error
        assert [p["page_idx"] for p in single.data["pages"]] == [0, 1]  # 0 起始与 layout 对齐
        assert len(single.refs) == 2
        for ref in single.refs:
            assert await store.exists(ref)
            assert (await store.get(ref)).startswith(b"\xff\xd8")  # JPEG 魔数
        grid = await registry.invoke(
            _ctx(doc_id),
            ToolCall(id="c2", name="render_pages", arguments={"pages": [0, 1, 2], "style": "grid"}),
        )
        assert grid.ok, grid.error
        assert len(grid.refs) == 1  # 拼图单 blob
        assert await store.exists(grid.refs[0])
    finally:
        await sv.aclose()


async def test_render_pages_rejects_invalid_input(tmp_path: Path) -> None:
    sv = await _services(tmp_path)
    try:
        doc_id = await _seed_doc(sv, await _fake_files(sv))
        registry = _registry(sv)
        out_of_range = await registry.invoke(
            _ctx(doc_id), ToolCall(id="c1", name="render_pages", arguments={"pages": [0, 99]})
        )
        assert out_of_range.ok is False
        assert "页码" in (out_of_range.error or "")
        duplicated = await registry.invoke(
            _ctx(doc_id), ToolCall(id="c2", name="render_pages", arguments={"pages": [1, 1]})
        )
        assert duplicated.ok is False and "重复" in (duplicated.error or "")
        too_many = await registry.invoke(
            _ctx(doc_id),
            ToolCall(id="c3", name="render_pages", arguments={"pages": [0, 1, 2, 3, 4]}),
        )
        assert too_many.ok is False  # 参数校验失败（>4 页）
    finally:
        await sv.aclose()


async def test_render_pages_origin_missing_and_not_parsed(tmp_path: Path) -> None:
    sv = await _services(tmp_path)
    try:
        files = await _fake_files(sv)
        no_origin = [f for f in files if not f["path"].endswith("_origin.pdf")]
        doc_id = await _seed_doc(sv, no_origin)
        result = await _registry(sv).invoke(
            _ctx(doc_id), ToolCall(id="c1", name="render_pages", arguments={"pages": [0]})
        )
        assert result.ok is False and "_origin.pdf" in (result.error or "")

        doc2 = await _seed_doc(sv, files, status="parsing")
        result2 = await _registry(sv).invoke(
            _ctx(doc2), ToolCall(id="c2", name="render_pages", arguments={"pages": [0]})
        )
        assert result2.ok is False and "尚未解析" in (result2.error or "")
    finally:
        await sv.aclose()


# ---------------------------------------------------------------- §12-4 explore_document


class ExploreModel:
    """脚本化双 agent 假模型：doc_qa 发起探索并综合作答；explorer 检索后提交 findings。"""

    def __init__(self) -> None:
        self.doc_calls = 0
        self.explorer_calls = 0
        self.explorer_tool_names: set[str] = set()
        self.explorer_requests: list[ChatRequest] = []

    def _resp(self, call: ToolCall) -> ChatResponse:
        return ChatResponse(tool_calls=[call], usage=Usage(input_tokens=1, output_tokens=1), model="fake")

    async def chat(self, req: ChatRequest, *, task: str = "default") -> ChatResponse:
        names = {t.name for t in req.tools}
        if "explore_document" in names:  # 主 doc_qa 轮
            self.doc_calls += 1
            if self.doc_calls == 1:
                return self._resp(
                    ToolCall(
                        id="e1",
                        name="explore_document",
                        arguments={"query": "compound A synthesis route", "anchor_page": 0},
                    )
                )
            return self._resp(
                ToolCall(
                    id="s2",
                    name="submit_answer",
                    arguments={
                        "answer": "based on findings",
                        "citations": [{"ref": "blk:0:1"}],
                        "warnings": [],
                    },
                )
            )
        # explorer 轮
        self.explorer_requests.append(req)
        self.explorer_calls += 1
        self.explorer_tool_names = names
        if self.explorer_calls == 1:
            return self._resp(ToolCall(id="sl1", name="search_layout", arguments={"query": "synthesis"}))
        return self._resp(ToolCall(id="ss1", name="submit_answer", arguments=FINDINGS_PAYLOAD))


async def test_explore_roundtrip_isolation_and_trace(tmp_path: Path) -> None:
    model = ExploreModel()
    sv = await _services(tmp_path, model)
    try:
        doc_id = await _seed_doc(sv, await _fake_files(sv))
        runner = await sv.runner()
        result = await runner.run("doc_qa", "化合物A的合成路线是什么？", scope_id=doc_id, run_id="run_main")
        assert result.stop_reason == "answered"
        assert result.answer["answer"] == "based on findings"
        assert result.tool_calls == 1  # 主轮只发生一次 explore_document

        # 分子服务未配置：可选工具静默不开放；其余探索工具齐全；无递归（不含 explore_document）
        assert {
            "load_image",
            "search_layout",
            "list_figures",
            "render_pages",
            "crop_image_regions",
            "search_document",
        } <= model.explorer_tool_names
        assert "detect_molecules" not in model.explorer_tool_names
        assert "recognize_molecules" not in model.explorer_tool_names
        assert "explore_document" not in model.explorer_tool_names

        # 主 thread 不含任何探索消息（上下文不污染），子 thread checkpoint 已删
        cp = sv._checkpointer
        assert cp is not None
        main = await cp.aget_tuple({"configurable": {"thread_id": "run_main"}})
        assert main is not None
        messages = main.checkpoint["channel_values"].get("messages", [])
        assert not any("search_layout" in str(m) for m in messages)
        assert await cp.aget_tuple({"configurable": {"thread_id": "explore-run_main-1"}}) is None

        # runs 表：explorer 子 run 挂主 run、共享 trace、findings 已落库
        # （主 run 自身的 model_call / tool_call 子行也挂 parent_run_id，需按 component 过滤）
        async with sv.db.session() as s:
            rows = (
                (
                    await s.execute(
                        sa_select(RunRow).where(
                            RunRow.parent_run_id == "run_main", RunRow.component == "explorer"
                        )
                    )
                )
                .scalars()
                .all()
            )
        assert len(rows) == 1
        child = rows[0]
        assert child.trace_id == "run_main"
        findings = (child.outputs or {}).get("findings") or {}
        assert findings.get("query") == "compound A synthesis route"
    finally:
        await sv.aclose()


async def test_explore_document_cache_and_scope(tmp_path: Path) -> None:
    model = ExploreModel()
    sv = await _services(tmp_path, model)
    try:
        doc_id = await _seed_doc(sv, await _fake_files(sv))
        registry = _registry(sv, with_explorer=True)
        ctx = ToolContext(run_id="run_cache", trace_id="t", scope_id=doc_id)
        call = ToolCall(id="x", name="explore_document", arguments={"query": "compound A route"})
        first = await registry.invoke(ctx, call)
        assert first.ok, first.error
        assert first.refs == ["blk:0:1"]  # findings refs 透传（进入主 seen_refs）
        calls_after_first = model.explorer_calls

        # 同 (run, scope, query, 锚点) 二次调用：命中缓存，不再调模型
        second = await registry.invoke(ctx, call)
        assert second.ok and second.data is not None and second.data.get("cached") is True
        assert model.explorer_calls == calls_after_first

        # 不同锚点不命中缓存
        third = await registry.invoke(
            ctx,
            ToolCall(
                id="y", name="explore_document", arguments={"query": "compound A route", "anchor_page": 2}
            ),
        )
        assert third.ok and third.data is not None and not third.data.get("cached")
        assert model.explorer_calls > calls_after_first

        # 未绑定文档：显式失败
        denied = await registry.invoke(
            ToolContext(run_id="run_cache2", trace_id="t"),
            ToolCall(id="z", name="explore_document", arguments={"query": "x"}),
        )
        assert denied.ok is False and "未绑定文档" in (denied.error or "")
    finally:
        await sv.aclose()


# ---------------------------------------------------------------- §12-5 失败语义


class LoopModel:
    """explorer 永远发起 search_layout：触发预算耗尽路径。"""

    def __init__(self) -> None:
        self.calls = 0

    async def chat(self, req: ChatRequest, *, task: str = "default") -> ChatResponse:
        self.calls += 1
        return ChatResponse(
            tool_calls=[
                ToolCall(id=f"l{self.calls}", name="search_layout", arguments={"query": "synthesis"})
            ],
            usage=Usage(input_tokens=1, output_tokens=1),
            model="fake",
        )


async def test_explore_budget_exhaustion_is_explicit_failure(tmp_path: Path) -> None:
    sv = await _services(tmp_path, LoopModel())
    try:
        doc_id = await _seed_doc(sv, await _fake_files(sv))
        registry = _registry(sv, with_explorer=True)
        ctx = ToolContext(run_id="run_budget", trace_id="t", scope_id=doc_id)
        result = await registry.invoke(
            ctx, ToolCall(id="x", name="explore_document", arguments={"query": "route"})
        )
        assert result.ok is False
        assert "预算" in (result.error or "")  # 明示原因与建议，不静默
    finally:
        await sv.aclose()


class BoomExplorerModel(ExploreModel):
    """explorer 的模型调用直接抛异常：验证子 runtime 异常转为显式工具失败。"""

    async def chat(self, req: ChatRequest, *, task: str = "default") -> ChatResponse:
        names = {t.name for t in req.tools}
        if "explore_document" in names:
            return await super().chat(req, task=task)
        raise RuntimeError("explorer model exploded")


async def test_explore_runtime_exception_becomes_tool_failure(tmp_path: Path) -> None:
    sv = await _services(tmp_path, BoomExplorerModel())
    try:
        doc_id = await _seed_doc(sv, await _fake_files(sv))
        registry = _registry(sv, with_explorer=True)
        ctx = ToolContext(run_id="run_boom", trace_id="t", scope_id=doc_id)
        result = await registry.invoke(
            ctx, ToolCall(id="x", name="explore_document", arguments={"query": "route"})
        )
        # 无论子 runtime 把异常转为 error result 还是上抛，工具必须显式 ok=False
        assert result.ok is False
        assert result.error is not None
    finally:
        await sv.aclose()


class FailThenAnswerModel(ExploreModel):
    """主轮探索失败后继续作答：探索失败不中断主 agent（端到端）。"""

    async def chat(self, req: ChatRequest, *, task: str = "default") -> ChatResponse:
        names = {t.name for t in req.tools}
        if "explore_document" in names:
            self.doc_calls += 1
            if self.doc_calls == 1:
                return self._resp(ToolCall(id="e1", name="explore_document", arguments={"query": "route"}))
            return self._resp(
                ToolCall(
                    id="s2",
                    name="submit_answer",
                    arguments={
                        "answer": "limited info answer",
                        "citations": [],
                        "warnings": ["探索失败，基于有限信息作答"],
                    },
                )
            )
        raise RuntimeError("explorer model exploded")


async def test_main_run_survives_exploration_failure(tmp_path: Path) -> None:
    sv = await _services(tmp_path, FailThenAnswerModel())
    try:
        doc_id = await _seed_doc(sv, await _fake_files(sv))
        runner = await sv.runner()
        result = await runner.run("doc_qa", "合成路线？", scope_id=doc_id, run_id="run_survive")
        assert result.stop_reason == "answered"  # 主轮未被探索失败中断
        assert result.answer["answer"] == "limited info answer"
        assert result.answer["warnings"]  # 模型在答案 warnings 里如实说明信息不足
    finally:
        await sv.aclose()


# ---------------------------------------------------------------- §12-6 SSE 事件


class RecordingStream(StreamCallback):
    """捕获全部回调（含 5 个 explore 方法）供事件序列断言。"""

    def __init__(self) -> None:
        self.events: list[tuple[str, dict[str, Any]]] = []

    def on_token(self, delta: str) -> None:
        self.events.append(("token", {"delta": delta}))

    def on_tool_start(self, call: ToolCall) -> None:
        self.events.append(("tool.start", {"name": call.name}))

    def on_tool_end(self, call: ToolCall, *, ok: bool, refs_count: int) -> None:
        self.events.append(("tool.end", {"name": call.name, "ok": ok}))

    def on_explore_start(self, explore_id: str, query: str) -> None:
        self.events.append(("explore.start", {"explore_id": explore_id, "query": query}))

    def on_explore_token(self, explore_id: str, delta: str) -> None:
        self.events.append(("explore.token", {"explore_id": explore_id, "delta": delta}))

    def on_explore_tool_start(self, explore_id: str, call_id: str, name: str, args_summary: str) -> None:
        self.events.append(
            ("explore.tool.start", {"explore_id": explore_id, "call_id": call_id, "name": name})
        )

    def on_explore_tool_end(
        self, explore_id: str, call_id: str, name: str, ok: bool, refs_count: int
    ) -> None:
        self.events.append(
            ("explore.tool.end", {"explore_id": explore_id, "call_id": call_id, "name": name, "ok": ok})
        )

    def on_explore_end(
        self, explore_id: str, ok: bool, steps: int, conclusion: str, error: str | None
    ) -> None:
        self.events.append(
            (
                "explore.end",
                {"explore_id": explore_id, "ok": ok, "conclusion": conclusion, "error": error},
            )
        )


async def test_explore_sse_event_sequence_and_multi_explore_ids(tmp_path: Path) -> None:
    sv = await _services(tmp_path, ExploreModel())
    try:
        doc_id = await _seed_doc(sv, await _fake_files(sv))
        recorder = RecordingStream()
        registry = _registry(sv, with_explorer=True)
        ctx = ToolContext(run_id="run_sse", trace_id="t", scope_id=doc_id, stream=recorder)
        first = await registry.invoke(
            ctx, ToolCall(id="x", name="explore_document", arguments={"query": "route one"})
        )
        assert first.ok, first.error
        kinds = [k for k, _ in recorder.events]
        # 事件序列：start → tool.start/end（search_layout）→ … → end（首尾 + 成对）
        assert kinds[0] == "explore.start"
        assert kinds[-1] == "explore.end"
        assert "explore.tool.start" in kinds and "explore.tool.end" in kinds
        assert kinds.count("explore.tool.start") == kinds.count("explore.tool.end")
        end_data = dict(recorder.events[-1][1])
        assert end_data["ok"] is True
        assert end_data["conclusion"] == "合成路线在第 0 页正文描述。"
        assert end_data["error"] is None
        assert all(d["explore_id"] == "explore-run_sse-1" for _, d in recorder.events)

        # 第二次（不同 query）：explore_id 递增，多轮探索按 id 区分
        before = len(recorder.events)
        second = await registry.invoke(
            ctx, ToolCall(id="y", name="explore_document", arguments={"query": "route two"})
        )
        assert second.ok, second.error
        new_events = recorder.events[before:]
        assert new_events[0][0] == "explore.start"
        assert new_events[0][1]["explore_id"] == "explore-run_sse-2"
    finally:
        await sv.aclose()


# ---------------------------------------------------------------- §12-7 children 端点


async def test_children_endpoint(tmp_path: Path) -> None:
    model = ExploreModel()
    sv = await _services(tmp_path, model)
    app = create_app(services=sv)
    try:
        async with app.router.lifespan_context(app):
            transport = httpx2.ASGITransport(app=app)
            async with httpx2.AsyncClient(transport=transport, base_url="http://t") as client:
                doc_id = await _seed_doc(sv, await _fake_files(sv))
                r = await client.post(
                    "/api/v1/agents/doc_qa/runs",
                    json={"input": "合成路线？", "scope_id": doc_id, "run_id": "run_http"},
                )
                assert r.status_code == 200, r.text
                assert r.json()["stop_reason"] == "answered"

                children = await client.get("/api/v1/runs/run_http/children")
                assert children.status_code == 200, children.text
                data = children.json()
                assert data["run_id"] == "run_http"
                assert len(data["explorations"]) == 1
                ex = data["explorations"][0]
                assert ex["status"] == "answered"
                assert ex["findings"]["query"] == "compound A synthesis route"
                assert ex["query"] == "compound A synthesis route"
                assert any(s.get("name") == "search_layout" for s in ex["steps"])

                # 无探索的 run：空列表
                r2 = await client.post(
                    "/api/v1/agents/assistant/runs", json={"input": "hi", "run_id": "run_plain"}
                )
                assert r2.status_code == 200
                empty = await client.get("/api/v1/runs/run_plain/children")
                assert empty.json()["explorations"] == []

                # 不存在 / 跨用户：统一 404
                assert (await client.get("/api/v1/runs/run_missing/children")).status_code == 404
    finally:
        await sv.aclose()


async def test_children_endpoint_hides_other_users(tmp_path: Path) -> None:
    model = ExploreModel()
    sv = await _services(tmp_path, model)
    app = create_app(services=sv)
    try:
        async with app.router.lifespan_context(app):
            # 造一个属于 bob 的主 run + explorer 子行：default 用户不可见（404）
            async with sv.db.session("bob") as s:
                s.add(
                    RunRow(
                        id="run_bob",
                        user_id="bob",
                        run_type="agent",
                        component="doc_qa",
                        status="answered",
                        started_at=datetime.now(UTC),
                        ended_at=datetime.now(UTC),
                    )
                )
                s.add(
                    RunRow(
                        id="run_bob_exp",
                        user_id="bob",
                        run_type="agent",
                        component="explorer",
                        parent_run_id="run_bob",
                        status="answered",
                        started_at=datetime.now(UTC),
                        ended_at=datetime.now(UTC),
                    )
                )
            transport = httpx2.ASGITransport(app=app)
            async with httpx2.AsyncClient(transport=transport, base_url="http://t") as client:
                r = await client.get("/api/v1/runs/run_bob/children")
                assert r.status_code == 404
    finally:
        await sv.aclose()


# ---------------------------------------------------------------- §12-8 清理


async def test_purge_expired_explorations(tmp_path: Path) -> None:
    sv = await _services(tmp_path)
    try:
        now = datetime.now(UTC)
        base = dict(run_type="agent", status="answered", started_at=now - timedelta(days=9))
        rows = [
            RunRow(  # 过期 explorer（8 天前结束）→ 删除
                id="exp_old", component="explorer", ended_at=now - timedelta(days=8), **base
            ),
            RunRow(  # 过期 explorer 的子行 → 随父行删除
                id="exp_old.m1234",
                run_type="tool",
                component="search_layout",
                parent_run_id="exp_old",
                status="ok",
                started_at=now - timedelta(days=9),
                ended_at=now - timedelta(days=9),
            ),
            RunRow(  # 7 天内的 explorer → 保留
                id="exp_fresh",
                component="explorer",
                started_at=now - timedelta(days=1),
                ended_at=now - timedelta(days=1),
                status="answered",
                run_type="agent",
            ),
            RunRow(  # 运行中（ended_at 为空）→ 不清理
                id="exp_running",
                component="explorer",
                status="running",
                started_at=now - timedelta(days=9),
                run_type="agent",
            ),
            RunRow(  # 非 explorer 的老行 → 不动
                id="other_run", component="doc_qa", ended_at=now - timedelta(days=30), **base
            ),
        ]
        async with sv.db.session() as s:
            for row in rows:
                s.add(row)
        runs_dir = Path(sv.settings.runs_dir)
        runs_dir.mkdir(parents=True, exist_ok=True)  # noqa: ASYNC240 - 测试内本地目录准备
        jsonl = runs_dir / "exp_old.jsonl"
        jsonl.write_text("{}\n", encoding="utf-8")  # noqa: ASYNC240 - 同上

        removed = await sv.purge_expired_explorations()
        assert removed == 1

        async with sv.db.session() as s:
            remaining = {r.id for r in (await s.execute(sa_select(RunRow))).scalars().all()}
        assert remaining == {"exp_fresh", "exp_running", "other_run"}
        assert not jsonl.exists()  # 对应 jsonl 一并删除
    finally:
        await sv.aclose()


# ---------------------------------------------------------------- 其他


async def test_explorer_definition_uses_findings_answer_model() -> None:
    """explorer 的最终答案模型是 ExploreFindings（AgentDefinition.answer_model 透传）。"""
    from drugpaper.agent.state import Budget
    from drugpaper.documents.explorer import ExploreFindings, explorer_definition

    definition = explorer_definition()
    assert definition.answer_model is ExploreFindings
    assert definition.optional_scope_tools  # 分子工具走可选开放
    assert "explore_document" not in definition.tools  # 结构性无递归
    assert isinstance(definition.budget, Budget)
    assert definition.budget.max_wall_time_s == 720


async def test_structured_handoff_dispatch_cache_and_validation(tmp_path: Path) -> None:
    model = ExploreModel()
    sv = await _services(tmp_path, model)
    task: dict[str, Any] = {
        "subject": "compound A",
        "context": [
            {
                "statement": "Prior turn located a possible route",
                "basis": "prior_finding",
                "source_refs": ["blk:0:1"],
            }
        ],
        "questions": ["What temperature is required?"],
        "completion_criteria": ["Verify conditions in original paper; report missing values"],
    }
    try:
        doc_id = await _seed_doc(sv, await _fake_files(sv))
        registry = _registry(sv, with_explorer=True)
        ctx = _ctx(doc_id, "run_handoff")
        args = {"query": "compound A conditions", "task": task, "anchor_page": 0}
        first = await registry.invoke(ctx, ToolCall(id="h1", name="explore_document", arguments=args))
        assert first.ok, first.error
        child_input = str(model.explorer_requests[0].messages)
        assert "What temperature is required?" in child_input
        assert "Prior turn located a possible route" in child_input
        assert "待复核" in child_input
        # 交接中的引用并不授权子 Agent 引用：首轮请求内没有工具证据。
        assert not any(m.role == "tool" for m in model.explorer_requests[0].messages)
        count = model.explorer_calls
        cached = await registry.invoke(ctx, ToolCall(id="h2", name="explore_document", arguments=args))
        assert cached.ok and cached.data["cached"]
        assert model.explorer_calls == count
        changed = {**args, "task": {**task, "questions": ["What solvent is required?"]}}
        fresh = await registry.invoke(ctx, ToolCall(id="h3", name="explore_document", arguments=changed))
        assert fresh.ok and not fresh.data.get("cached")
        assert model.explorer_calls > count
        async with sv.db.session() as session:
            rows = (
                (
                    await session.execute(
                        sa_select(RunRow).where(
                            RunRow.parent_run_id == ctx.run_id, RunRow.component == "explorer"
                        )
                    )
                )
                .scalars()
                .all()
            )
        assert any((r.outputs or {}).get("task", {}).get("task") == task for r in rows)
        count = model.explorer_calls
        for bad_task in (
            {**task, "questions": []},
            {**task, "subject": " "},
            {**task, "context": [{"statement": "x", "basis": "verified"}]},
            {**task, "completion_criteria": ["x" * 401]},
        ):
            bad = await registry.invoke(
                ctx, ToolCall(id="bad", name="explore_document", arguments={**args, "task": bad_task})
            )
            assert not bad.ok
        denied = await registry.invoke(
            ctx, ToolCall(id="deny", name="explore_document", arguments=args), allowed=set()
        )
        assert not denied.ok
        assert model.explorer_calls == count
    finally:
        await sv.aclose()


class FollowupModel(ExploreModel):
    """第二轮从主历史提炼任务；子模型仍只接收新任务。"""

    async def chat(self, req: ChatRequest, *, task: str = "default") -> ChatResponse:
        if "explore_document" not in {t.name for t in req.tools}:
            return await super().chat(req, task=task)
        self.doc_calls += 1
        if self.doc_calls == 1:
            return self._resp(
                ToolCall(
                    id="first",
                    name="submit_answer",
                    arguments={
                        "answer": "The selected subject is compound A",
                        "citations": [],
                        "warnings": [],
                    },
                )
            )
        if self.doc_calls == 2:
            assert "The selected subject is compound A" in str(req.messages)
            assert "它的条件呢" in str(req.messages)
            return self._resp(
                ToolCall(
                    id="followup",
                    name="explore_document",
                    arguments={
                        "query": "compound A conditions",
                        "task": {
                            "subject": "compound A",
                            "context": [
                                {
                                    "statement": "Previously identified compound A",
                                    "basis": "hypothesis",
                                    "source_refs": [],
                                }
                            ],
                            "questions": ["Find reaction conditions"],
                            "completion_criteria": ["Provide original evidence or report gaps"],
                        },
                    },
                )
            )
        return self._resp(
            ToolCall(
                id="final",
                name="submit_answer",
                arguments={
                    "answer": "Followup based on findings",
                    "citations": [{"ref": "blk:0:1"}],
                    "warnings": [],
                },
            )
        )


async def test_followup_handoff_across_main_turns(tmp_path: Path) -> None:
    model = FollowupModel()
    sv = await _services(tmp_path, model)
    try:
        doc_id = await _seed_doc(sv, await _fake_files(sv))
        runner = await sv.runner()
        first = await runner.run(
            "doc_qa",
            "Identify the subject. PRIVATE_HISTORY_MARKER",
            scope_id=doc_id,
            thread_id="followup_thread",
            run_id="run_first_turn",
        )
        assert first.stop_reason == "answered"
        second = await runner.run(
            "doc_qa", "它的条件呢", scope_id=doc_id, thread_id="followup_thread", run_id="run_followup_turn"
        )
        assert second.stop_reason == "answered"
        child = str(model.explorer_requests[0].messages)
        assert "Previously identified compound A" in child
        assert "Find reaction conditions" in child
        assert "PRIVATE_HISTORY_MARKER" not in child
        assert "The selected subject is compound A" not in child
    finally:
        await sv.aclose()


async def _region_document(sv: Services) -> tuple[str, list[dict[str, Any]], dict[str, Any]]:
    """两张图都含分子；A=块2、B=块5，中间有仅脚注/子块文本。"""
    layout = orjson.loads((ROOT / "tests/fixtures/layout_regions.json").read_bytes())
    blobs = sv.store_for("default")
    pdf = _make_pdf(1)
    with pymupdf.open() as image_doc:
        page = image_doc.new_page(width=80, height=40)
        page.draw_rect(pymupdf.Rect(1, 1, 79, 39), color=(0, 0, 1))
        image_a = page.get_pixmap(alpha=False).tobytes("jpeg")
        page.insert_text((5, 20), "B", fontsize=10)
        image_b = page.get_pixmap(alpha=False).tobytes("jpeg")
    pdf_ref = await blobs.put(pdf, "application/pdf")
    files = [
        {"path": "auto_layout.json", "blob_ref": await blobs.put(orjson.dumps(layout), "application/json")},
        {"path": "auto_merged.pdf", "blob_ref": pdf_ref},
        {"path": "auto_origin.pdf", "blob_ref": pdf_ref},
        {"path": "merged_images/a.jpg", "blob_ref": await blobs.put(image_a, "image/jpeg")},
        {"path": "merged_images/b.jpg", "blob_ref": await blobs.put(image_b, "image/jpeg")},
    ]
    doc_id = await _seed_doc(sv, files)
    tree = {
        "figures": [
            {
                "img_path": entry["path"],
                "blob_ref": entry["blob_ref"],
                "status": "processed",
                "width": 80,
                "height": 40,
                "error": None,
                "molecules": [
                    {
                        "index": n,
                        "status": "recognized",
                        "bbox": [n * 35 + 2, 2, n * 35 + 30, 35],
                        "smi": smiles,
                        "esmi": smiles,
                        "markush": False,
                        "groups": None,
                    }
                    for n in range(2)
                ],
            }
            for entry, smiles in zip(files[-2:], ("CCO", "CCN"), strict=True)
        ]
    }
    async with sv.db.session() as session:
        row = await session.get(DocumentRow, doc_id)
        assert row is not None
        row.molecular_status = "done"
        row.molecular_result = tree
    return doc_id, files, tree


async def test_numbered_pages_select_matching_molecules_and_crop(tmp_path: Path) -> None:
    from drugpaper.documents.layout import content_blocks

    sv = await _services(tmp_path)
    try:
        doc_id, files, _tree = await _region_document(sv)
        layout = orjson.loads((ROOT / "tests/fixtures/layout_regions.json").read_bytes())
        assert len(content_blocks(layout[0])) == 6  # 与前端共用 fixture
        registry = _registry(sv)
        ctx = _ctx(doc_id, "run_regions")
        rendered = await registry.invoke(ctx, ToolCall(id="r", name="render_pages", arguments={"pages": [0]}))
        assert rendered.ok, rendered.error
        page = rendered.data["pages"][0]
        assert page["annotated"] and page["block_count"] == 6
        assert [b["block_number"] for b in page["blocks"]] == [0, 2, 3, 4, 5, 6]
        assert page["blocks"][2]["block_ref"] == "blk:0:3"
        assert rendered.refs == [page["blob_ref"]]
        image = await sv.store_for("default").get(page["blob_ref"])
        with pymupdf.open(stream=image, filetype="jpeg") as doc:
            pix = doc[0].get_pixmap(alpha=False)
            samples = pix.samples
            assert (
                sum(
                    r > 150 and r > g * 1.5 and r > b * 1.5
                    for r, g, b in zip(samples[::3], samples[1::3], samples[2::3], strict=True)
                )
                > 50
            )
        for index, smiles, entry in ((3, "CCO", files[-2]), (6, "CCN", files[-1])):
            selected = await registry.invoke(
                ctx,
                ToolCall(
                    id="i", name="inspect_layout_block", arguments={"block_ref": f"blk:0:{index}", "limit": 1}
                ),
            )
            assert selected.ok, selected.error
            assert selected.data["source_blob_ref"] == entry["blob_ref"]
            assert selected.data["blob_ref"] != entry["blob_ref"]
            assert selected.data["molecule_annotations"]
            assert selected.data["image_source"] == "molecular_annotated"
            assert selected.data["molecular"]["molecules"][0]["annotation_label"] == "0"
            assert selected.data["block_number"] == index
            molecular = selected.data["molecular"]
            assert molecular["molecules"][0]["smi"] == smiles
            assert molecular["molecules"][0]["block_number"] == index
            assert molecular["has_more"] and molecular["next_offset"] == 1
            assert selected.refs == [f"blk:0:{index}", selected.data["blob_ref"], entry["blob_ref"]]
            next_page = await registry.invoke(
                ctx,
                ToolCall(
                    id="n",
                    name="inspect_layout_block",
                    arguments={"block_ref": f"blk:0:{index}", "molecule_offset": 1},
                ),
            )
            assert next_page.ok and not next_page.data["molecular"]["has_more"]
            assert next_page.data["blob_ref"] == selected.data["blob_ref"]
            assert next_page.data["molecular"]["molecules"][0]["annotation_label"] == "1"
            assert next_page.data["molecular"]["molecules"][0]["source_index"] == 1
        listed = await registry.invoke(ctx, ToolCall(id="l", name="list_figures", arguments={"page_idx": 0}))
        assert [b["block_number"] for b in listed.data["figures"]] == [3, 6]
        searched = await registry.invoke(
            ctx, ToolCall(id="s", name="search_layout", arguments={"query": "Figure"})
        )
        assert searched.data["hits"][0]["ref"] == "blk:0:6"
        crop = await registry.invoke(
            ctx, ToolCall(id="c", name="inspect_layout_block", arguments={"block_ref": "blk:0:0"})
        )
        assert crop.ok, crop.error
        assert crop.data["image_source"] == "page_crop"
        assert crop.data["molecular"]["status"] == "unavailable"
        assert await sv.store_for("default").exists(crop.data["blob_ref"])
    finally:
        await sv.aclose()


async def test_block_inspection_failures_isolation_and_stale_molecules(tmp_path: Path) -> None:
    sv = await _services(tmp_path)
    try:
        doc_id, files, tree = await _region_document(sv)
        registry = _registry(sv)
        ctx = _ctx(doc_id, "run_region_errors")
        call = ToolCall(id="i", name="inspect_layout_block", arguments={"block_ref": "blk:0:3"})
        for args in (
            {"block_ref": "blk:0:99"},
            {"block_ref": "blk:9:0"},
            {"block_ref": "garbage"},
            {"block_ref": "blk:0:3", "limit": 6},
            {"block_ref": "blk:0:3", "molecule_offset": -1},
        ):
            rejected = await registry.invoke(
                ctx, ToolCall(id="bad", name="inspect_layout_block", arguments=args)
            )
            assert not rejected.ok and rejected.error
            assert not rejected.refs
        denied = await registry.invoke(ctx, call, allowed=set())
        assert not denied.ok
        other = await registry.invoke(
            ToolContext(run_id="bob_regions", trace_id="bob_regions", user_id="bob", scope_id=doc_id), call
        )
        assert not other.ok and "不存在" in other.error
        unbound = await registry.invoke(_ctx(None), call)
        assert not unbound.ok
        # 同路径但图像版本不匹配，不得附加陈旧结构。
        tree["figures"][0]["blob_ref"] = "stale"
        async with sv.db.session() as session:
            row = await session.get(DocumentRow, doc_id)
            assert row is not None
            row.molecular_result = tree
            row.molecular_status = "running"
        stale = await registry.invoke(ctx, call)
        assert stale.ok
        assert stale.data["molecular"]["document_status"] == "running"
        assert stale.data["molecular"]["status"] == "unavailable"
        assert not stale.data["molecule_annotations"]
        assert stale.data["blob_ref"] == stale.data["source_blob_ref"]
        assert stale.data["molecular"]["molecules"] == []
        # 原图丢失必须失败，不得装作成功返回引用。
        await sv.store_for("default").delete(files[-2]["blob_ref"])
        missing = await registry.invoke(ctx, call)
        assert not missing.ok and not missing.refs
    finally:
        await sv.aclose()


async def test_numbered_render_rejects_missing_or_misaligned_layout(tmp_path: Path) -> None:
    sv = await _services(tmp_path)
    try:
        doc_id, files, _tree = await _region_document(sv)
        blobs = sv.store_for("default")
        for invalid in (
            {"page_idx": 0, "para_blocks": []},
            {"page_idx": 0, "page_size": [100, 200], "para_blocks": []},
        ):
            layout_ref = await blobs.put(orjson.dumps([invalid]), "application/json")
            updated = [
                {**entry, "blob_ref": layout_ref} if entry["path"].endswith("_layout.json") else entry
                for entry in files
            ]
            async with sv.db.session() as session:
                row = await session.get(DocumentRow, doc_id)
                assert row is not None
                row.parse_result = {"files": updated}
            result = await _registry(sv).invoke(
                _ctx(doc_id), ToolCall(id="r", name="render_pages", arguments={"pages": [0]})
            )
            assert not result.ok and result.error
    finally:
        await sv.aclose()


class BlockExploreModel(ExploreModel):
    async def chat(self, req: ChatRequest, *, task: str = "default") -> ChatResponse:
        if "explore_document" in {t.name for t in req.tools}:
            response = await super().chat(req, task=task)
            for call in response.tool_calls:
                if call.name == "submit_answer":
                    call.arguments["citations"] = [{"ref": "blk:0:3"}]
            return response
        self.explorer_calls += 1
        names = {t.name for t in req.tools}
        assert "inspect_layout_block" in names
        if self.explorer_calls == 1:
            return self._resp(ToolCall(id="render", name="render_pages", arguments={"pages": [0]}))
        if self.explorer_calls == 2:
            rendered = orjson.loads(next(m.content for m in reversed(req.messages) if m.role == "tool"))
            return self._resp(
                ToolCall(
                    id="viewpage",
                    name="load_image",
                    arguments={"blob_ref": rendered["data"]["pages"][0]["blob_ref"]},
                )
            )
        if self.explorer_calls == 3:
            return self._resp(
                ToolCall(id="select", name="inspect_layout_block", arguments={"block_ref": "blk:0:3"})
            )
        if self.explorer_calls == 4:
            assert any(
                isinstance(m.content, list)
                and any(isinstance(p, ImagePart) and p.data_b64 for p in m.content)
                for m in req.messages[-2:]
            )
            selected = orjson.loads(next(m.content for m in reversed(req.messages) if m.role == "tool"))
            assert selected["data"]["molecular"]["molecules"][0]["smi"] == "CCO"
            assert selected["data"]["molecular"]["molecules"][0]["annotation_label"] == "0"
            assert selected["data"]["molecule_annotations"]
            return self._resp(
                ToolCall(
                    id="viewblock", name="load_image", arguments={"blob_ref": selected["data"]["blob_ref"]}
                )
            )
        return self._resp(
            ToolCall(
                id="done",
                name="submit_answer",
                arguments={
                    **FINDINGS_PAYLOAD,
                    "findings": [{**f, "ref": "blk:0:3"} for f in FINDINGS_PAYLOAD["findings"]],
                },
            )
        )


async def test_explorer_numbered_page_to_block_roundtrip(tmp_path: Path) -> None:
    sv = await _services(tmp_path, BlockExploreModel())
    try:
        doc_id, _files, _tree = await _region_document(sv)
        result = await (await sv.runner()).run("doc_qa", "Inspect selected figure", scope_id=doc_id)
        assert result.stop_reason == "answered", result.error
        assert [c["ref"] for c in result.answer["citations"]] == ["blk:0:3"]
    finally:
        await sv.aclose()


async def test_block_annotation_includes_failed_molecules_and_rejects_bad_geometry(tmp_path: Path) -> None:
    sv = await _services(tmp_path)
    try:
        doc_id, _files, tree = await _region_document(sv)
        figure = tree["figures"][0]
        figure["molecules"][1].update(status="detect_only", smi=None, esmi=None, error="recognition failed")
        async with sv.db.session() as session:
            row = await session.get(DocumentRow, doc_id)
            assert row is not None
            row.molecular_result = tree
        call = ToolCall(id="inspect", name="inspect_layout_block", arguments={"block_ref": "blk:0:3"})
        result = await _registry(sv).invoke(_ctx(doc_id), call)
        assert result.ok, result.error
        assert result.data["molecular"]["annotation_count"] == 2
        assert result.data["molecular"]["molecules"][1]["annotation_label"] == "1"
        assert result.data["molecular"]["molecules"][1]["status"] == "detect_only"
        assert result.data["molecular"]["molecules"][1]["smi"] is None
        # 原图版本相同但检测坐标尺寸错误，必须明确失败，不能把框画在错误位置。
        figure["width"] = 160
        async with sv.db.session() as session:
            row = await session.get(DocumentRow, doc_id)
            assert row is not None
            row.molecular_result = tree
        invalid = await _registry(sv).invoke(_ctx(doc_id), call)
        assert not invalid.ok and "尺寸" in invalid.error
        assert not invalid.refs
    finally:
        await sv.aclose()


async def test_visible_page_region_matches_internal_reference(tmp_path: Path) -> None:
    """用户只知道第1页区域2，工具负责将界面位置转成稳定来源。"""
    sv = await _services(tmp_path)
    try:
        doc_id, _files, _tree = await _region_document(sv)
        registry = _registry(sv)
        ctx = _ctx(doc_id, "run_visible_region")
        human = await registry.invoke(
            ctx,
            ToolCall(
                id="human", name="inspect_layout_block", arguments={"page_number": 1, "block_number": 3}
            ),
        )
        internal = await registry.invoke(
            ctx, ToolCall(id="internal", name="inspect_layout_block", arguments={"block_ref": "blk:0:3"})
        )
        assert human.ok and internal.ok
        assert human.data == internal.data
        assert human.data["display_location"] == "第 1 页 · 区域 3"
        assert human.data["block_ref"] == "blk:0:3"
        assert human.data["molecular"]["molecules"][0]["annotation_label"] == "0"
        assert human.refs == internal.refs
        for args in (
            {},
            {"page_number": 1},
            {"block_number": 3},
            {"page_number": 0, "block_number": 3},
            {"page_number": 1, "block_number": 3, "block_ref": "blk:0:6"},
        ):
            rejected = await registry.invoke(
                ctx, ToolCall(id="bad", name="inspect_layout_block", arguments=args)
            )
            assert not rejected.ok and not rejected.refs
    finally:
        await sv.aclose()


def test_historical_trace_arguments_are_readable_without_evaluation() -> None:
    from drugpaper.api.agents import _trace_args

    assert _trace_args("{'blob_ref': '" + "a" * 64 + "'}") == {"blob_ref": "a" * 64}
    assert _trace_args("{'block_ref': 'blk:1:2', 'limit': 5}") == {"block_ref": "blk:1:2", "limit": 5}
    truncated = "{'task': {'subject': 'incomplete…"
    assert _trace_args(truncated) == truncated
    invalid = "__import__('os').getcwd()"
    assert _trace_args(invalid) == invalid


def test_confirmed_indices_are_not_compacted_or_expanded() -> None:
    from drugpaper.documents.layout import indexed_blocks

    page = {
        "para_blocks": [
            {"type": "text", "bbox": [0, 0, 10, 10], "confirmed_index": 0},
            {
                "type": "image_body",
                "bbox": [10, 10, 30, 30],
                "confirmed_index": 7,
                "sub_blocks": [{"type": "image", "bbox": [11, 11, 12, 12], "confirmed_index": 99}],
            },
        ]
    }
    page["para_blocks"].append(
        {"type": "text", "bbox": [11, 11, 12, 12], "confirmed_index": None, "belong_to": 7}
    )
    assert [i for i, _ in indexed_blocks(page)] == [0, 7]


@pytest.mark.parametrize("stream", [False, True])
async def test_selected_text_api_persists_and_hands_off_to_explorer(tmp_path: Path, stream: bool) -> None:
    """真实API入口：快照不改用户正文，主子任务按来源补证，刷新与追问保留快照。"""

    class TextExploreModel(ExploreModel):
        async def chat(self, req: ChatRequest, *, task: str = "default") -> ChatResponse:
            if "explore_document" in {tool.name for tool in req.tools} and self.doc_calls == 0:
                assert "selected_ref" in str(req.messages)
                assert '"source_ref": "blk:0:1"' in str(req.messages)
                assert "selected merged paragraph" in str(req.messages)
                self.doc_calls += 1
                return self._resp(
                    ToolCall(
                        id="text-explore",
                        name="explore_document",
                        arguments={
                            "query": "核对选中段落中compound A synthesis route",
                            "anchor_page": 0,
                            "task": {
                                "subject": "选中段落中的compound A",
                                "context": [
                                    {
                                        "statement": "selected merged paragraph",
                                        "basis": "user_input",
                                        "source_refs": ["blk:0:1"],
                                    }
                                ],
                                "questions": ["从原文补充synthesis route"],
                                "completion_criteria": ["读取来源并报告证据"],
                            },
                        },
                    )
                )
            return await super().chat(req, task=task)

    model = TextExploreModel()
    sv = await _services(tmp_path, model)
    try:
        doc_id = await _seed_doc(sv, await _fake_files(sv))
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=create_app(sv)), base_url="http://t"
        ) as http:
            workspace = (await http.post("/api/v1/workspaces", json={"document_id": doc_id})).json()
            conv = (await http.post("/api/v1/conversations", json={"workspace_id": workspace["id"]})).json()
            context = {
                "document_id": doc_id,
                "layout_blob_ref": "a" * 64,
                "page": 1,
                "block_number": 0,
                "source_page": 0,
                "source_block_number": 1,
                "text": "selected merged paragraph",
            }
            endpoint = f"/api/v1/conversations/{conv['id']}/messages"
            response = await http.post(
                endpoint,
                json={"content": "解释这段并补充依据", "text_contexts": [context]},
                headers={"Accept": "text/event-stream"} if stream else {},
            )
            assert response.status_code == (200 if stream else 201), response.text
            if stream:
                assert "event: explore.start" in response.text
                assert "event: done" in response.text
            else:
                assert response.json()["assistant_message"]["status"] == "complete"
            messages = (await http.get(endpoint)).json()["messages"]
            assert messages[0]["content"] == "解释这段并补充依据"
            assert messages[0]["image_blob_refs"] == []
            assert messages[0]["text_contexts"] == [context]
            assert messages[-1]["status"] == "complete"
            assert "selected merged paragraph" in str(model.explorer_requests[0].messages)
            assert model.explorer_calls >= 2
            followup = await http.post(endpoint, json={"content": "继续说明刚才的段落"})
            assert followup.status_code == 201
            assert followup.json()["assistant_message"]["status"] == "complete"
            foreign = {**context, "document_id": "other-document"}
            assert (
                await http.post(endpoint, json={"content": "x", "text_contexts": [foreign]})
            ).status_code == 422
            assert len((await http.get(endpoint)).json()["messages"]) == 4
    finally:
        await sv.aclose()
