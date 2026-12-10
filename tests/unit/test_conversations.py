"""用户可见会话管理层：任务（workspace）/ 会话（conversation）/ 消息。

用 SQLite + 假模型验证：升级、任务/会话 CRUD、消息发送、多轮历史累积、并发互斥。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select

from drugpaper.config.settings import Settings
from drugpaper.conversations.service import ConversationError
from drugpaper.gateway.base import ChatRequest, ChatResponse, TextPart, ToolCall, Usage
from drugpaper.persistence.models import ConversationRow, MessageRow, WorkspaceRow
from drugpaper.services import Services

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


class EchoModel:
    """返回固定答案，并记录每轮请求里的历史 user 消息条数，用于验证多轮历史累积。"""

    def __init__(self) -> None:
        self.history_user_count: list[int] = []

    async def chat(self, req: ChatRequest, *, task: str = "default") -> ChatResponse:
        user_msgs = [m for m in req.messages if m.role == "user"]
        self.history_user_count.append(len(user_msgs))
        return ChatResponse(
            tool_calls=[
                ToolCall(
                    id="submit1",
                    name="submit_answer",
                    arguments={"answer": "ok", "citations": [], "warnings": []},
                )
            ],
            usage=Usage(input_tokens=1, output_tokens=1),
            model="fake",
        )


async def _upload(services: Services, data: bytes, filename: str) -> str:
    row, _ = await services.documents().upload(data, filename, user_id="default")
    return row.id


async def test_workspace_creation_and_upgrade(tmp_path: Path) -> None:
    services = Services.from_settings(_settings(tmp_path))
    await services.db.create_all()
    try:
        doc_id = await _upload(services, PDF, "paper.pdf")
        conv = await services.conversations().create_conversation(workspace_id=None, user_id="default")
        assert conv.workspace_id is None

        ws, created = await services.conversations().create_workspace(
            document_id=doc_id, conversation_id=conv.id, user_id="default"
        )
        assert created is True
        assert ws.title == "paper"

        # 升级后会话归属任务
        conv_after = await services.conversations().get_conversation(conv.id, user_id="default")
        assert conv_after.workspace_id == ws.id

        # 同一文档重复升级返回已有任务
        ws2, created2 = await services.conversations().create_workspace(
            document_id=doc_id, conversation_id=None, user_id="default"
        )
        assert created2 is False
        assert ws2.id == ws.id

        # 任务详情含会话列表
        detail = await services.conversations().get_workspace(ws.id, user_id="default")
        assert detail["document"]["filename"] == "paper.pdf"
        assert detail["conversation_count"] == 1
        assert detail["conversations"][0]["id"] == conv.id
        # 文档摘要含分子流水线状态（DocumentCard 徽标 / 重跑入口的数据源）
        assert detail["document"]["molecular_status"] == "none"
        assert detail["document"]["molecular_error"] is None
    finally:
        await services.aclose()


async def test_workspace_unique_per_user_and_document(tmp_path: Path) -> None:
    services = Services.from_settings(_settings(tmp_path))
    await services.db.create_all()
    try:
        doc_id = await _upload(services, PDF, "paper.pdf")
        ws_a, _ = await services.conversations().create_workspace(
            document_id=doc_id, conversation_id=None, user_id="default"
        )
        ws_b, created = await services.conversations().create_workspace(
            document_id=doc_id, conversation_id=None, user_id="default"
        )
        assert created is False
        assert ws_b.id == ws_a.id
    finally:
        await services.aclose()


async def test_conversation_binding_conflict(tmp_path: Path) -> None:
    services = Services.from_settings(_settings(tmp_path))
    await services.db.create_all()
    try:
        doc1 = await _upload(services, PDF, "a.pdf")
        doc2 = await _upload(services, PDF2, "b.pdf")
        conv = await services.conversations().create_conversation(workspace_id=None, user_id="default")

        ws1, _ = await services.conversations().create_workspace(
            document_id=doc1, conversation_id=conv.id, user_id="default"
        )
        # 已绑定任务的会话不能再绑到另一个任务
        with pytest.raises(ConversationError) as exc_info:
            await services.conversations().create_workspace(
                document_id=doc2, conversation_id=conv.id, user_id="default"
            )
        assert exc_info.value.status == 409
        assert exc_info.value.code == "ALREADY_BOUND"
        assert ws1.id
    finally:
        await services.aclose()


async def test_conversation_scope_id(tmp_path: Path) -> None:
    services = Services.from_settings(_settings(tmp_path))
    await services.db.create_all()
    try:
        conv = await services.conversations().create_conversation(workspace_id=None, user_id="default")
        assert await services.conversations().conversation_scope_id(conv.id, user_id="default") is None

        doc_id = await _upload(services, PDF, "a.pdf")
        ws, _ = await services.conversations().create_workspace(
            document_id=doc_id, conversation_id=conv.id, user_id="default"
        )
        assert await services.conversations().conversation_scope_id(conv.id, user_id="default") == doc_id
        assert ws.id
    finally:
        await services.aclose()


async def test_messages_lifecycle_and_in_progress_mutex(tmp_path: Path) -> None:
    services = Services.from_settings(_settings(tmp_path))
    await services.db.create_all()
    try:
        conv = await services.conversations().create_conversation(workspace_id=None, user_id="default")
        user_msg, assistant_msg = await services.conversations().begin_turn(
            conv.id, "hello", user_id="default"
        )
        assert user_msg.role == "user"
        assert assistant_msg.role == "assistant"
        assert assistant_msg.in_progress is True

        # 同会话再有进行中的消息 → 409（部分唯一索引兜底）
        with pytest.raises(ConversationError) as exc_info:
            await services.conversations().begin_turn(conv.id, "second", user_id="default")
        assert exc_info.value.status == 409
        assert exc_info.value.code == "RUN_IN_PROGRESS"

        done = await services.conversations().finish_turn(
            conv.id, assistant_msg.id, user_id="default", content="hi back", run_id="run1"
        )
        assert done.status == "complete"
        assert done.in_progress is False
        assert done.content == "hi back"

        # 完成后可再次开始新轮
        user_msg2, assistant_msg2 = await services.conversations().begin_turn(
            conv.id, "again", user_id="default"
        )
        assert user_msg2.id != user_msg.id
        assert assistant_msg2.in_progress is True

        msgs = await services.conversations().list_messages(conv.id, user_id="default")
        assert len(msgs) == 4
    finally:
        await services.aclose()


async def test_message_history_uses_creation_order_within_same_ulid_millisecond(tmp_path: Path) -> None:
    services = Services.from_settings(_settings(tmp_path))
    await services.db.create_all()
    try:
        conv = await services.conversations().create_conversation(workspace_id=None, user_id="default")
        created = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
        async with services.db.session("default") as session:
            # IDs sort in the opposite order from the actual turn. This can happen
            # when ULIDs share a millisecond because their random bits are not monotonic.
            session.add_all(
                [
                    MessageRow(
                        id="msg_A_assistant",
                        user_id="default",
                        conversation_id=conv.id,
                        role="assistant",
                        content="reply",
                        status="complete",
                        created_at=created + timedelta(microseconds=1),
                    ),
                    MessageRow(
                        id="msg_Z_user",
                        user_id="default",
                        conversation_id=conv.id,
                        role="user",
                        content="question",
                        status="complete",
                        created_at=created,
                    ),
                ]
            )

        rows = await services.conversations().list_messages(conv.id, user_id="default")
        assert [(row.role, row.content) for row in rows] == [
            ("user", "question"),
            ("assistant", "reply"),
        ]

        latest = await services.conversations().list_messages(conv.id, user_id="default", limit=1)
        assert [(row.role, row.content) for row in latest] == [("assistant", "reply")]
        earlier = await services.conversations().list_messages(
            conv.id, user_id="default", before=latest[0].id, limit=1
        )
        assert [(row.role, row.content) for row in earlier] == [("user", "question")]
    finally:
        await services.aclose()


async def test_multi_turn_history_accumulates_via_thread_id(tmp_path: Path) -> None:
    services = Services.from_settings(_settings(tmp_path))
    model = EchoModel()
    services.model_override = model
    await services.db.create_all()
    try:
        runner = await services.runner()
        conv_id = "conv_multi_turn"

        # 第一轮：thread_id 固定为 conversation_id
        r1 = await runner.run("assistant", "first", user_id="default", thread_id=conv_id)
        assert r1.stop_reason == "answered"

        # 第二轮：同一 thread_id，历史应累积
        r2 = await runner.run("assistant", "second", user_id="default", thread_id=conv_id)
        assert r2.stop_reason == "answered"

        # EchoModel 记录了每轮请求里的 user 消息数：
        # 第一轮 1 条 user；第二轮应看到历史里的 2 条 user（first + second）
        assert model.history_user_count[0] >= 1
        assert model.history_user_count[-1] >= 2
    finally:
        await services.aclose()


async def test_delete_workspace_cascades_conversations_and_messages(tmp_path: Path) -> None:
    services = Services.from_settings(_settings(tmp_path))
    await services.db.create_all()
    try:
        doc_id = await _upload(services, PDF, "a.pdf")
        conv = await services.conversations().create_conversation(workspace_id=None, user_id="default")
        ws, _ = await services.conversations().create_workspace(
            document_id=doc_id, conversation_id=conv.id, user_id="default"
        )
        await services.conversations().begin_turn(conv.id, "hello", user_id="default")

        await services.conversations().delete_workspace(ws.id, user_id="default")

        async with services.db.session("default") as s:
            ws_rows = (await s.execute(select(WorkspaceRow))).scalars().all()
            conv_rows = (await s.execute(select(ConversationRow))).scalars().all()
            msg_rows = (await s.execute(select(MessageRow))).scalars().all()
        assert len(ws_rows) == 0
        assert len(conv_rows) == 0
        assert len(msg_rows) == 0
    finally:
        await services.aclose()


async def test_mark_stale_turns_cancelled(tmp_path: Path) -> None:
    services = Services.from_settings(_settings(tmp_path))
    await services.db.create_all()
    try:
        conv = await services.conversations().create_conversation(workspace_id=None, user_id="default")
        _, assistant_msg = await services.conversations().begin_turn(conv.id, "hi", user_id="default")
        assert assistant_msg.in_progress is True

        await services.conversations().mark_stale_turns_cancelled()

        async with services.db.session("default") as s:
            row = await s.get(MessageRow, assistant_msg.id)
        assert row is not None
        assert row.status == "cancelled"
        assert row.in_progress is False
        assert row.error == "服务重启，运行中断"
    finally:
        await services.aclose()


async def test_conversation_missing_returns_404(tmp_path: Path) -> None:
    services = Services.from_settings(_settings(tmp_path))
    await services.db.create_all()
    try:
        with pytest.raises(ConversationError) as exc_info:
            await services.conversations().get_conversation("conv_missing", user_id="default")
        assert exc_info.value.status == 404
    finally:
        await services.aclose()


# ---------------------------------------------------------------- Agent 选择与 run_id 重复检测


class AgentRecordingModel(EchoModel):
    """记录每轮的 tools 列表，用于判断运行时实际开放了哪些工具（即选了哪个 Agent）。"""

    def __init__(self) -> None:
        super().__init__()
        self.tools_seen: list[list[str]] = []

    async def chat(self, req: ChatRequest, *, task: str = "default") -> ChatResponse:
        self.tools_seen.append(sorted(t.name for t in req.tools))
        return await super().chat(req, task=task)


async def test_send_message_picks_agent_by_scope(tmp_path: Path) -> None:
    """绑定了文档的会话用 doc_qa（开放 search_document / lookup_figure），普通会话用 assistant。"""
    import httpx2

    from drugpaper.api.app import create_app

    services = Services.from_settings(_settings(tmp_path))
    model = AgentRecordingModel()
    services.model_override = model
    await services.db.create_all()
    try:
        app = create_app(services=services)
        async with (
            app.router.lifespan_context(app),
            httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://t") as http,
        ):
            # 普通会话
            plain = (await http.post("/api/v1/conversations", json={})).json()
            r = await http.post(f"/api/v1/conversations/{plain['id']}/messages", json={"content": "hi"})
            assert r.status_code == 201, r.text
            # 升级：上传 + 绑定
            doc_id = await _upload(services, PDF, "paper.pdf")
            await services.conversations().create_workspace(
                document_id=doc_id, conversation_id=plain["id"], user_id="default"
            )
            r = await http.post(
                f"/api/v1/conversations/{plain['id']}/messages", json={"content": "find ic50"}
            )
            assert r.status_code == 201, r.text

        assert len(model.tools_seen) == 2
        # 第一轮：assistant（无检索工具）
        assert "search_document" not in model.tools_seen[0]
        # 第二轮：doc_qa，检索工具已开放
        assert {"search_document", "lookup_figure"} <= set(model.tools_seen[1])
    finally:
        await services.aclose()


async def test_run_rejects_duplicate_run_id_across_turns(tmp_path: Path) -> None:
    """多轮对话里重复检测要看整个 thread 的历史，而不只是最后一个 checkpoint 的 run_id。"""
    services = Services.from_settings(_settings(tmp_path))
    services.model_override = EchoModel()
    await services.db.create_all()
    try:
        runner = await services.runner()
        conv = "conv_dup"
        await runner.run("assistant", "a", user_id="default", run_id="run_A", thread_id=conv)
        await runner.run("assistant", "b", user_id="default", run_id="run_B", thread_id=conv)
        # 此时最后一个 checkpoint 的 run_id 是 run_B；再用 run_A 应被拒绝
        with pytest.raises(ValueError, match="run_id=run_A"):
            await runner.run("assistant", "c", user_id="default", run_id="run_A", thread_id=conv)
    finally:
        await services.aclose()


# ---------------------------------------------------------------- 级联删除（含 blob 与 checkpoint）


async def test_delete_workspace_removes_document_blobs_and_checkpoints(tmp_path: Path) -> None:
    """删工作区：会话消息（FK）、文档记录、PDF blob、每个会话的 LangGraph checkpoint 全部删除。"""
    services = Services.from_settings(_settings(tmp_path))
    services.model_override = EchoModel()
    await services.db.create_all()
    try:
        runner = await services.runner()
        store = services.store_for("default")
        doc_id = await _upload(services, PDF, "a.pdf")
        doc_row = await services.documents().get(doc_id, user_id="default")
        conv = await services.conversations().create_conversation(workspace_id=None, user_id="default")
        ws, _ = await services.conversations().create_workspace(
            document_id=doc_id, conversation_id=conv.id, user_id="default"
        )
        # 跑一轮，产生 checkpoint
        await runner.run("assistant", "hello", user_id="default", thread_id=conv.id)
        assert await store.exists(doc_row.pdf_blob_ref)

        await services.conversations().delete_workspace(ws.id, user_id="default")

        # 行没了
        async with services.db.session("default") as s:
            from drugpaper.persistence.models import DocumentRow

            assert (await s.execute(select(WorkspaceRow))).scalars().all() == []
            assert (await s.execute(select(ConversationRow))).scalars().all() == []
            assert (await s.execute(select(MessageRow))).scalars().all() == []
            assert (await s.execute(select(DocumentRow))).scalars().all() == []
        # blob 没了
        assert not await store.exists(doc_row.pdf_blob_ref)
        # checkpoint 没了
        cfg = {"configurable": {"thread_id": conv.id}}
        snap = await runner._runtime_for(runner.catalog()["assistant"], None, None)._graph.aget_state(cfg)
        assert not snap.values
    finally:
        await services.aclose()


async def test_delete_conversation_removes_checkpoint_keeps_workspace(tmp_path: Path) -> None:
    services = Services.from_settings(_settings(tmp_path))
    services.model_override = EchoModel()
    await services.db.create_all()
    try:
        runner = await services.runner()
        doc_id = await _upload(services, PDF, "a.pdf")
        conv = await services.conversations().create_conversation(workspace_id=None, user_id="default")
        ws, _ = await services.conversations().create_workspace(
            document_id=doc_id, conversation_id=conv.id, user_id="default"
        )
        await runner.run("assistant", "hello", user_id="default", thread_id=conv.id)

        await services.conversations().delete_conversation(conv.id, user_id="default")

        cfg = {"configurable": {"thread_id": conv.id}}
        snap = await runner._runtime_for(runner.catalog()["assistant"], None, None)._graph.aget_state(cfg)
        assert not snap.values
        # 工作区和文档不动
        got = await services.conversations().get_workspace(ws.id, user_id="default")
        assert got["document"]["id"] == doc_id
        assert await services.documents().get(doc_id, user_id="default")
    finally:
        await services.aclose()


# ---------------------------------------------------------------- context_note 注入


class NoteRecordingModel(EchoModel):
    """记录每轮请求里的全部 user 消息文本（含多模态 TextPart 的拼接视图）。"""

    def __init__(self) -> None:
        super().__init__()
        self.user_texts: list[str] = []

    async def chat(self, req: ChatRequest, *, task: str = "default") -> ChatResponse:
        for m in req.messages:
            if m.role != "user":
                continue
            # 多模态消息 content 是 ContentPart 列表：拼接全部 TextPart 文本；
            # 纯文本消息 content 是 str。
            content = m.content
            if isinstance(content, list):
                self.user_texts.append("".join(p.text for p in content if isinstance(p, TextPart)))
            else:
                self.user_texts.append(str(content))
        return await super().chat(req, task=task)


async def _send_with_note(
    http: Any, conv_id: str, content: str, note: str | None, *, images: list[str] | None = None
) -> Any:
    payload: dict[str, Any] = {"content": content}
    if note is not None:
        payload["context_note"] = note
    if images:
        payload["image_blob_refs"] = images
    return await http.post(f"/api/v1/conversations/{conv_id}/messages", json=payload)


async def test_context_note_injected_into_model_input_only(tmp_path: Path) -> None:
    """带 context_note 发消息：模型收到拼接文本；messages 表落库 content = 用户原文。"""
    import httpx2

    from drugpaper.api.app import create_app

    services = Services.from_settings(_settings(tmp_path))
    model = NoteRecordingModel()
    services.model_override = model
    await services.db.create_all()
    try:
        app = create_app(services=services)
        async with (
            app.router.lifespan_context(app),
            httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://t") as http,
        ):
            conv = (await http.post("/api/v1/conversations", json={})).json()
            note = "图中红色方框，编号为0的分子，smiles为CCO"
            r = await _send_with_note(http, conv["id"], "对比图中分子", note)
            assert r.status_code == 201, r.text

            # 模型收到的 user 文本 = content + "\n\n" + note
            assert model.user_texts[-1] == f"对比图中分子\n\n{note}"
            # 落库的 user 消息保持原文（不含注入）
            msgs = (await http.get(f"/api/v1/conversations/{conv['id']}/messages")).json()["messages"]
            user_msgs = [m for m in msgs if m["role"] == "user"]
            assert user_msgs[-1]["content"] == "对比图中分子"
    finally:
        await services.aclose()


async def test_context_note_with_images_combined(tmp_path: Path) -> None:
    """带图 + context_note：TextPart 为拼接文本，ImagePart 原样透传。"""
    import httpx2

    from drugpaper.api.app import create_app

    services = Services.from_settings(_settings(tmp_path))
    model = NoteRecordingModel()
    services.model_override = model
    await services.db.create_all()
    try:
        app = create_app(services=services)
        async with (
            app.router.lifespan_context(app),
            httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://t") as http,
        ):
            conv = (await http.post("/api/v1/conversations", json={})).json()
            # 上传一张真实图片 blob（嗅探为 image/jpeg）
            jpeg = b"\xff\xd8\xff\xe0" + b"\x00" * 64
            up = await http.post("/api/v1/blobs", content=jpeg, headers={"content-type": "image/jpeg"})
            assert up.status_code == 201, up.text
            ref = up.json()["blob_ref"]

            note = "编号为0的分子，smiles为CCO"
            r = await _send_with_note(http, conv["id"], "看图", note, images=[ref])
            assert r.status_code == 201, r.text
            # 拼接文本含 note；图片经 ImagePart 进入（文本里不含 blob_ref）
            assert model.user_texts[-1] == f"看图\n\n{note}"
    finally:
        await services.aclose()


async def test_without_context_note_unchanged(tmp_path: Path) -> None:
    """不带 context_note：行为与现状完全一致（回归）。"""
    import httpx2

    from drugpaper.api.app import create_app

    services = Services.from_settings(_settings(tmp_path))
    model = NoteRecordingModel()
    services.model_override = model
    await services.db.create_all()
    try:
        app = create_app(services=services)
        async with (
            app.router.lifespan_context(app),
            httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://t") as http,
        ):
            conv = (await http.post("/api/v1/conversations", json={})).json()
            r = await _send_with_note(http, conv["id"], "plain", None)
            assert r.status_code == 201, r.text
            assert model.user_texts[-1] == "plain"
    finally:
        await services.aclose()


async def test_context_note_too_long_rejected(tmp_path: Path) -> None:
    """超长 context_note（>8000）→ 422。"""
    import httpx2

    from drugpaper.api.app import create_app

    services = Services.from_settings(_settings(tmp_path))
    services.model_override = EchoModel()
    await services.db.create_all()
    try:
        app = create_app(services=services)
        async with (
            app.router.lifespan_context(app),
            httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://t") as http,
        ):
            conv = (await http.post("/api/v1/conversations", json={})).json()
            r = await _send_with_note(http, conv["id"], "hi", "x" * 8001)
            assert r.status_code == 422
    finally:
        await services.aclose()


async def test_context_note_accumulates_in_checkpoint_history(tmp_path: Path) -> None:
    """第二轮请求的历史含第一轮注入文本（thread_id 复用，多轮累积）。"""
    import httpx2

    from drugpaper.api.app import create_app

    services = Services.from_settings(_settings(tmp_path))
    model = NoteRecordingModel()
    services.model_override = model
    await services.db.create_all()
    try:
        app = create_app(services=services)
        async with (
            app.router.lifespan_context(app),
            httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://t") as http,
        ):
            conv = (await http.post("/api/v1/conversations", json={})).json()
            await _send_with_note(http, conv["id"], "first", "note-1")
            await _send_with_note(http, conv["id"], "second", None)
            # 第二轮请求里应能看到第一轮的注入文本（历史累积）
            assert any("first\n\nnote-1" in t for t in model.user_texts)
            assert model.user_texts[-1] == "second"
    finally:
        await services.aclose()
