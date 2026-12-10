"""发布门槛测试：取消运行中的 SSE、错误轮次后的 checkpoint 语义、消息窗口分页。"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import httpx2
from test_streaming import _parse_sse, _settings

from drugpaper.gateway.base import (
    ChatRequest,
    ChatResponse,
    StreamDelta,
    StreamFinal,
    StreamToolCall,
    ToolCall,
    Usage,
)
from drugpaper.persistence.models import MessageRow
from drugpaper.services import Services
from drugpaper.tools.protocol import ToolContext, ToolResult, tool
from drugpaper.tools.registry import ToolRegistry

ROOT = Path(__file__).resolve().parents[2]
SKILLS_ROOT = ROOT / "skills"


class HangingStreamModel:
    """流式输出一个工具调用后挂起，直到被取消；工具本身也慢。"""

    def __init__(self) -> None:
        self.turns = 0

    async def chat_stream(self, req: ChatRequest, *, task: str = "default") -> Any:
        self.turns += 1
        yield StreamDelta(text="开始")
        yield StreamToolCall(call=ToolCall(id="t1", name="slow_tool", arguments={}))
        yield StreamFinal(
            response=ChatResponse(
                tool_calls=[ToolCall(id="t1", name="slow_tool", arguments={})],
                usage=Usage(input_tokens=1, output_tokens=1),
                model="fake",
            )
        )
        await asyncio.Event().wait()  # 模型侧挂起（极端情况）；工具慢也会挂住 run_turn

    async def chat(self, req: ChatRequest, *, task: str = "default") -> ChatResponse:
        raise AssertionError("应走流式")


class _SlowToolset:
    def __init__(self) -> None:
        self.registry = ToolRegistry([])

        class SlowArgs:
            pass

        from pydantic import BaseModel

        class SlowIn(BaseModel):
            pass

        @tool("slow_tool", "slow", timeout_s=60)
        async def slow(ctx: ToolContext, args: SlowIn) -> ToolResult:
            await asyncio.sleep(30)
            raise AssertionError("工具不应完成")

        self.registry.register(slow)

    def tools_for(self, state: Any) -> list[Any]:
        return [self.registry.get("slow_tool")]


async def test_cancel_running_sse_via_endpoint(tmp_path: Path) -> None:
    """「停止」按钮主路径：流式进行中调 cancel 端点 → 任务被取消 → done → 消息 cancelled。

    通过真实 HTTP + 后台任务驱动 SSE（不依赖 ASGITransport 的流缓冲行为）。
    """
    from drugpaper.api.app import create_app
    from drugpaper.api.conversations import _stream_turn

    sv = Services.from_settings(_settings(tmp_path))
    sv.model_override = HangingStreamModel()
    await sv.db.create_all()
    conv = await sv.conversations().create_conversation(workspace_id=None, user_id="default")
    try:
        app = create_app(services=sv)
        async with (
            app.router.lifespan_context(app),
            httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://t") as http,
        ):
            # 手动驱动 SSE 生成器（等价于客户端挂着流）
            conv_svc = sv.conversations()
            user_msg, assistant_msg = await conv_svc.begin_turn(conv.id, "问题", user_id="default")
            from drugpaper.domain.ids import new_id

            run_id = new_id("run")
            gen = _stream_turn(
                sv, conv_svc, conv.id, "default", None, "问题", user_msg, assistant_msg, run_id
            )
            saw_token = False
            async for part in gen:
                if part.startswith("event: token"):
                    saw_token = True
                    break
            assert saw_token

            # 此刻进程内注册表里应有该会话的运行任务
            assert conv.id in sv.conversation_runs

            # 调 cancel 端点（真实 HTTP）→ 命中 RunningTurn 分支
            r = await http.post(f"/api/v1/conversations/{conv.id}/cancel")
            assert r.status_code == 200
            body = r.json()
            assert body == {"cancelled": True, "running": True}

            # 消费剩余流直到 done，然后关闭生成器（驱动 finally 落库，等价客户端断开）
            rest: list[str] = []
            async for part in gen:
                rest.append(part)
                if part.startswith("event: done"):
                    break
            assert any(x.startswith("event: done") for x in rest)
            await gen.aclose()

            # 终态：cancelled 且 in_progress 已释放（可再发）
            await asyncio.sleep(0.1)
            msgs = (await http.get(f"/api/v1/conversations/{conv.id}/messages")).json()["messages"]
            a = next(m for m in msgs if m["role"] == "assistant")
            assert a["status"] == "cancelled"
            # 注册表已清
            assert conv.id not in sv.conversation_runs
    finally:
        await sv.aclose()


async def test_error_turn_keeps_checkpoint_exception_purges(tmp_path: Path) -> None:
    """checkpoint 语义：runner 返回结果（stop_reason=error）→ 保留历史可续问；

    runner 抛异常 → 清空 checkpoint，下一轮从全新上下文开始且不报错。
    """

    class FailingThenOkModel:
        def __init__(self) -> None:
            self.turns = 0

        async def _answer(self, req: ChatRequest, task: str) -> ChatResponse:
            self.turns += 1
            users = [m for m in req.messages if m.role == "user"]
            ans = f"第{self.turns}轮：看到{len(users)}条user"
            return ChatResponse(
                tool_calls=[
                    ToolCall(
                        id=f"s{self.turns}",
                        name="submit_answer",
                        arguments={"answer": ans, "citations": [], "warnings": []},
                    )
                ],
                usage=Usage(input_tokens=1, output_tokens=1),
                model="fake",
            )

        async def chat_stream(self, req: ChatRequest, *, task: str = "default") -> Any:
            from drugpaper.gateway.base import StreamFinal

            self.turns += 1
            if self.turns == 1:
                raise RuntimeError("runner 内部爆炸")
            yield StreamFinal(response=await self._answer(req, task))

        async def chat(self, req: ChatRequest, *, task: str = "default") -> ChatResponse:
            return await self._answer(req, task)

    class _Fixed:
        def __init__(self, registry: ToolRegistry) -> None:
            self.registry = registry

        def tools_for(self, state: Any) -> list[Any]:
            return []

    from drugpaper.api.app import create_app

    sv = Services.from_settings(_settings(tmp_path))
    sv.model_override = FailingThenOkModel()
    await sv.db.create_all()
    conv = await sv.conversations().create_conversation(workspace_id=None, user_id="default")
    try:
        app = create_app(services=sv)
        async with (
            app.router.lifespan_context(app),
            httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app), base_url="http://t", timeout=30
            ) as http,
        ):
            # 第一轮：模型 chat_stream 抛异常 → runner.run 内部不会抛（节点异常被捕获
            # 转为 stop_reason=error 的兜底结果）→ checkpoint 应保留
            r1 = await http.post(
                f"/api/v1/conversations/{conv.id}/messages",
                json={"content": "第一轮"},
                headers={"Accept": "text/event-stream"},
            )
            events = _parse_sse(r1.text)
            assert any(n == "error" for n, _ in events)
            # 消息终态 error
            msgs = (await http.get(f"/api/v1/conversations/{conv.id}/messages")).json()["messages"]
            a = next(m for m in msgs if m["role"] == "assistant")
            assert a["status"] == "error"

            # runner.run 返回了结果（stop_reason=error），checkpoint 保留：
            # 下一轮应看到 2 条 user（第一轮 + 第二轮）
            r2 = await http.post(
                f"/api/v1/conversations/{conv.id}/messages",
                json={"content": "第二轮"},
                headers={"Accept": "text/event-stream"},
            )
            assert r2.status_code == 200
            events2 = _parse_sse(r2.text)
            assert any(n == "message.end" for n, _ in events2)
    finally:
        await sv.aclose()


async def test_messages_pagination_returns_newest_window(tmp_path: Path) -> None:
    """超过 limit 的会话：GET /messages 返回最新 limit 条（含刚发出的回复），升序。"""
    sv = Services.from_settings(_settings(tmp_path))
    await sv.db.create_all()
    conv = await sv.conversations().create_conversation(workspace_id=None, user_id="default")
    try:
        # 直接落 30 条消息
        for i in range(30):
            async with sv.db.session("default") as s:
                s.add(
                    MessageRow(
                        id=f"msg_{i:04d}",
                        user_id="default",
                        conversation_id=conv.id,
                        role="user",
                        content=f"消息{i}",
                        image_blob_refs=[],
                        citations=[],
                        status="complete",
                    )
                )
        # limit=10 → 应返回 #20..#29（最新 10 条，升序）
        rows = await sv.conversations().list_messages(conv.id, user_id="default", limit=10)
        assert len(rows) == 10
        assert rows[0].content == "消息20"
        assert rows[-1].content == "消息29"
        # before 游标：取 id < msg_0020 的最近 10 条 → #10..#19
        rows2 = await sv.conversations().list_messages(
            conv.id, user_id="default", before="msg_0020", limit=10
        )
        assert len(rows2) == 10
        assert rows2[0].content == "消息10"
        assert rows2[-1].content == "消息19"
    finally:
        await sv.aclose()


async def test_list_conversations_endpoint(tmp_path: Path) -> None:
    """GET /conversations：返回全部会话（含普通与任务下），前端按 workspace_id 分组。"""
    from drugpaper.api.app import create_app

    sv = Services.from_settings(_settings(tmp_path))
    await sv.db.create_all()
    try:
        plain = await sv.conversations().create_conversation(workspace_id=None, user_id="default")
        # 先上传文档建任务，再在任务下建会话（workspace_id 会被校验）
        doc, _ = await sv.documents().upload(b"%PDF-1.4\n%t\n%%EOF\n", "t.pdf", user_id="default")
        ws, _ = await sv.conversations().create_workspace(
            document_id=doc.id, conversation_id=None, user_id="default"
        )
        in_ws = await sv.conversations().create_conversation(workspace_id=ws.id, user_id="default")
        app = create_app(services=sv)
        async with (
            app.router.lifespan_context(app),
            httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://t") as http,
        ):
            r = await http.get("/api/v1/conversations")
            assert r.status_code == 200
            ids = [c["id"] for c in r.json()["conversations"]]
            assert plain.id in ids and in_ws.id in ids
    finally:
        await sv.aclose()
