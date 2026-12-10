"""取消后续、异常终态、多轮流式、BudgetedModel 预算——监督审查要求的补充测试。"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import httpx2
import pytest
from test_streaming import _parse_sse, _settings

from drugpaper.gateway.base import ChatRequest, ChatResponse, StreamFinal, ToolCall, Usage
from drugpaper.services import Services

ROOT = Path(__file__).resolve().parents[2]


class ExplodingModel:
    async def chat(self, req: ChatRequest, *, task: str = "default") -> ChatResponse:
        raise RuntimeError("模型服务爆炸")

    async def chat_stream(self, req: ChatRequest, *, task: str = "default") -> Any:
        raise RuntimeError("模型服务爆炸")
        yield  # pragma: no cover


async def test_stream_exception_marks_message_error_not_cancelled(tmp_path: Path) -> None:
    """P1-2：runner 抛异常时，消息终态必须是 error（错误信息保留），不是 cancelled。"""
    from drugpaper.api.app import create_app

    sv = Services.from_settings(_settings(tmp_path))
    sv.model_override = ExplodingModel()
    await sv.db.create_all()
    try:
        app = create_app(services=sv)
        async with (
            app.router.lifespan_context(app),
            httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app), base_url="http://t", timeout=30
            ) as http,
        ):
            conv = (await http.post("/api/v1/conversations", json={})).json()
            r = await http.post(
                f"/api/v1/conversations/{conv['id']}/messages",
                json={"content": "你好"},
                headers={"Accept": "text/event-stream"},
            )
            events = _parse_sse(r.text)
            names = [n for n, _ in events]
            assert "error" in names
            err = next(d for n, d in events if n == "error")
            assert "爆炸" in err["message"]
            msgs = (await http.get(f"/api/v1/conversations/{conv['id']}/messages")).json()["messages"]
            a = next(m for m in msgs if m["role"] == "assistant")
            assert a["status"] == "error"
            assert "爆炸" in (a["error"] or "")
    finally:
        await sv.aclose()


async def test_multi_turn_sse_accumulates_history(tmp_path: Path) -> None:
    """多轮流式：第二轮请求包含第一轮的完整历史（checkpoint 累积）。"""

    class HistoryModel:
        def __init__(self) -> None:
            self.user_counts: list[int] = []

        async def _answer(self, req: ChatRequest, task: str) -> ChatResponse:
            users = [m for m in req.messages if m.role == "user"]
            self.user_counts.append(len(users))
            ans = f"看到{len(users)}条user消息"
            return ChatResponse(
                tool_calls=[
                    ToolCall(
                        id=f"sub{len(self.user_counts)}",
                        name="submit_answer",
                        arguments={"answer": ans, "citations": [], "warnings": []},
                    )
                ],
                usage=Usage(input_tokens=1, output_tokens=1),
                model="fake",
            )

        async def chat(self, req: ChatRequest, *, task: str = "default") -> ChatResponse:
            return await self._answer(req, task)

        async def chat_stream(self, req: ChatRequest, *, task: str = "default") -> Any:
            yield StreamFinal(response=await self._answer(req, task))

    from drugpaper.api.app import create_app

    sv = Services.from_settings(_settings(tmp_path))
    model = HistoryModel()
    sv.model_override = model
    await sv.db.create_all()
    try:
        app = create_app(services=sv)
        async with (
            app.router.lifespan_context(app),
            httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app), base_url="http://t", timeout=30
            ) as http,
        ):
            conv = (await http.post("/api/v1/conversations", json={})).json()
            for i in range(2):
                r = await http.post(
                    f"/api/v1/conversations/{conv['id']}/messages",
                    json={"content": f"第{i}轮"},
                    headers={"Accept": "text/event-stream"},
                )
                assert r.status_code == 200
                events = _parse_sse(r.text)
                assert events[-1][0] == "done"
        # 第一轮 1 条 user；第二轮 2 条（历史累积）
        assert model.user_counts == [1, 2]
    finally:
        await sv.aclose()


async def test_budgeted_model_stream_enforces_budget() -> None:
    """P1-1：BudgetedModel.chat_stream 必须执行与 chat() 相同的预算约束。"""
    from drugpaper.skills.protocol import Budgets, SkillBudget, SkillManifest
    from drugpaper.skills.runtime import BudgetedModel

    class _Inner:
        async def chat(self, req: ChatRequest, *, task: str = "default") -> ChatResponse:
            return ChatResponse(content="x")

    manifest = SkillManifest(
        name="demo_skill",
        version="1.0.0",
        kind="prompt",
        input_schema="a.json",
        output_schema="b.json",
        produces={"artifact_type": "t"},
        model_tasks={"main": "default"},
        budgets=Budgets(max_model_calls=1, max_wall_time_s=60),
    )

    skill = type("SkillObj", (), {"manifest": manifest})()

    budget = SkillBudget(max_model_calls=1, max_wall_time_s=60)
    bm = BudgetedModel(_Inner(), skill, budget)  # type: ignore[arg-type]
    with pytest.raises(PermissionError):
        async for _ in bm.chat_stream(ChatRequest(messages=[]), task="not_allowed"):
            pass
    events = [ev async for ev in bm.chat_stream(ChatRequest(messages=[]), task="default")]
    assert events[-1].type == "final"
    with pytest.raises(ValueError, match="budget exhausted"):
        async for _ in bm.chat_stream(ChatRequest(messages=[]), task="default"):
            pass


async def test_cancel_purges_thread_and_next_message_works(tmp_path: Path) -> None:
    """P0-1 端到端：取消一轮 SSE 后，同会话发新消息必须从全新上下文正常完成（不复活旧轮次）。"""

    class FirstHangsThenWorksModel:
        """第一轮流式输出一点文本后挂起（被取消）；第二轮正常回答。"""

        def __init__(self) -> None:
            self.turn = 0
            self.hang = asyncio.Event()

        async def chat_stream(self, req: ChatRequest, *, task: str = "default") -> Any:
            from drugpaper.gateway.base import StreamDelta

            self.turn += 1
            if self.turn == 1:
                yield StreamDelta(text="第一轮开始")
                await self.hang.wait()  # 挂起直到被取消
                return
            ans = f"第{self.turn}轮ok"
            yield StreamFinal(
                response=ChatResponse(
                    tool_calls=[
                        ToolCall(
                            id=f"s{self.turn}",
                            name="submit_answer",
                            arguments={"answer": ans, "citations": [], "warnings": []},
                        )
                    ],
                    usage=Usage(input_tokens=1, output_tokens=1),
                    model="fake",
                )
            )

        async def chat(self, req: ChatRequest, *, task: str = "default") -> ChatResponse:
            raise AssertionError("走流式")

    from drugpaper.api.app import create_app

    sv = Services.from_settings(_settings(tmp_path))
    model = FirstHangsThenWorksModel()
    sv.model_override = model
    await sv.db.create_all()
    try:
        app = create_app(services=sv)
        async with (
            app.router.lifespan_context(app),
            httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app), base_url="http://t", timeout=30
            ) as http,
        ):
            conv = (await http.post("/api/v1/conversations", json={})).json()
            # 第一轮：流式请求通过 cancel 端点取消（用真实后台任务）

            # 手动驱动：begin_turn + 直接调 _stream_turn 生成器并中途取消
            conv_svc = sv.conversations()
            user_msg, assistant_msg = await conv_svc.begin_turn(conv["id"], "第一轮", user_id="default")
            from drugpaper.api.conversations import _stream_turn

            gen = _stream_turn(
                sv, conv_svc, conv["id"], "default", None, "第一轮", user_msg, assistant_msg, "run_x"
            )
            # 消费事件直到 token（此时 run_turn 任务已创建、模型已挂起）
            async for part in gen:
                if part.startswith("event: token"):
                    break
            await gen.aclose()  # 客户端断开 → GeneratorExit → 取消任务 + 清 thread
            # 消息落库为 cancelled
            msgs = (await http.get(f"/api/v1/conversations/{conv['id']}/messages")).json()["messages"]
            a = next(m for m in msgs if m["role"] == "assistant")
            assert a["status"] == "cancelled"
            # 第二轮：正常 SSE，从全新上下文完成
            r = await http.post(
                f"/api/v1/conversations/{conv['id']}/messages",
                json={"content": "第二轮"},
                headers={"Accept": "text/event-stream"},
            )
            assert r.status_code == 200
            events = _parse_sse(r.text)
            assert events[-1][0] == "done"
            end = next(d for n, d in events if n == "message.end")
            assert end["stop_reason"] == "answered"
            assert "第" in end["assistant_message"]["content"]
    finally:
        await sv.aclose()
