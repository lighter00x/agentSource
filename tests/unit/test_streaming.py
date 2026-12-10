"""SSE 流式：网关 chunk 拼装、RoutedModelClient 回退、运行时回调、SSE 端点事件序列、取消。"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import httpx2
from openai.types.chat import ChatCompletionChunk
from openai.types.chat.chat_completion_chunk import Choice, ChoiceDelta, ChoiceDeltaToolCall
from openai.types.chat.chat_completion_chunk import (
    ChoiceDeltaToolCallFunction as ToolCallFunction,
)
from openai.types.completion_usage import CompletionUsage
from pydantic import BaseModel

from drugpaper.agent.config import AgentConfig
from drugpaper.agent.runtime import AgentRuntime
from drugpaper.agent.state import AgentAnswer, Budget
from drugpaper.config.settings import Settings
from drugpaper.gateway.base import (
    ChatRequest,
    ChatResponse,
    ModelUnavailable,
    StreamDelta,
    StreamEvent,
    StreamFinal,
    StreamToolCall,
    ToolCall,
    Usage,
)
from drugpaper.gateway.openai_compat import OpenAICompatClient
from drugpaper.persistence.models import MessageRow
from drugpaper.services import Services
from drugpaper.tools.protocol import ToolContext, ToolResult, tool
from drugpaper.tools.registry import ToolRegistry

ROOT = Path(__file__).resolve().parents[2]
SKILLS_ROOT = ROOT / "skills"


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


def _chunk(
    content: str | None = None,
    tool_calls: list[ChoiceDeltaToolCall] | None = None,
    usage: CompletionUsage | None = None,
    model: str = "fake-model",
) -> ChatCompletionChunk:
    return ChatCompletionChunk(
        id="c1",
        object="chat.completion.chunk",
        choices=[Choice(index=0, delta=ChoiceDelta(content=content, tool_calls=tool_calls))],
        created=0,
        model=model,
        usage=usage,
    )


class FakeStream:
    """按脚本逐块产出的假流。"""

    def __init__(self, chunks: list[ChatCompletionChunk]) -> None:
        self.chunks = chunks

    def __aiter__(self) -> Any:
        return self

    async def __anext__(self) -> ChatCompletionChunk:
        if not self.chunks:
            raise StopAsyncIteration
        return self.chunks.pop(0)

    async def __aenter__(self) -> FakeStream:
        return self

    async def __aexit__(self, *args: Any) -> None:
        return None


def _make_client(monkeypatch: Any, chunks: list[ChatCompletionChunk]) -> OpenAICompatClient:
    from drugpaper.config.models_file import ResolvedModel

    spec = ResolvedModel(
        provider_key="p",
        model_key="m",
        model_name="fake-model",
        base_url="http://x/v1",
        api_key="k",
        stage="default",
        structured_output="prompt_only",
        max_attempts=1,
        trust_env=False,
    )
    client = OpenAICompatClient(spec, max_attempts=1, retry_base_delay_s=0.01)
    monkeypatch.setattr(
        client._client.chat.completions,
        "create",
        lambda **kwargs: _coro_return(FakeStream(list(chunks))),
    )
    return client


async def _coro_return(value: Any) -> Any:
    return value


async def _collect(events: Any) -> list[StreamEvent]:
    return [ev async for ev in events]


# ---------------------------------------------------------------- 网关：chunk 拼装


async def test_stream_assembles_text_tool_calls_and_usage(monkeypatch: Any) -> None:
    """delta 文本 + 分片 tool_calls（按 index 拼接参数）+ 末块 usage → 完整 ChatResponse。"""
    chunks = [
        _chunk(content="让我查一下"),
        _chunk(
            tool_calls=[ChoiceDeltaToolCall(index=0, id="call_1", function=ToolCallFunction(name="search"))]
        ),
        _chunk(
            tool_calls=[
                ChoiceDeltaToolCall(index=0, function=ToolCallFunction(arguments='{"que')),
            ]
        ),
        _chunk(
            tool_calls=[
                ChoiceDeltaToolCall(index=0, function=ToolCallFunction(arguments='ry": "ic50"}')),
            ]
        ),
        _chunk(usage=CompletionUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15)),
    ]
    client = _make_client(monkeypatch, chunks)
    events = await _collect(client.chat_stream(ChatRequest(messages=[])))
    deltas = [e for e in events if e.type == "delta"]
    calls = [e for e in events if e.type == "tool_call"]
    finals = [e for e in events if e.type == "final"]
    assert [d.text for d in deltas] == ["让我查一下"]
    assert len(calls) == 1 and calls[0].call.name == "search"
    assert calls[0].call.arguments == {"query": "ic50"}
    assert len(finals) == 1
    resp = finals[0].response
    assert resp.content == "让我查一下"
    assert resp.usage.input_tokens == 10 and resp.usage.output_tokens == 5
    # tool_call 事件先于 final
    assert events[-1].type == "final"


async def test_stream_hermes_fallback(monkeypatch: Any) -> None:
    """端点未配工具解析器时，Hermes 文本兜底解析成 tool_calls（与非流式一致）。"""
    text = "<function=load_image>\n<parameter=blob_ref>\n" + "a" * 64 + "\n</parameter>\n</function>"
    client = _make_client(monkeypatch, [_chunk(content=text)])
    events = await _collect(client.chat_stream(ChatRequest(messages=[])))
    finals = [e for e in events if e.type == "final"]
    resp = finals[0].response
    assert len(resp.tool_calls) == 1 and resp.tool_calls[0].name == "load_image"
    assert resp.content is None  # Hermes 文本被清除
    assert [e for e in events if e.type == "tool_call"][0].call.name == "load_image"


async def test_stream_tool_name_unmangling(monkeypatch: Any) -> None:
    """含点号的领域工具名改写为 wire 名发送，返回前还原为原名。"""
    import hashlib as _hl

    wire = "dp_wire_" + _hl.sha256(b"ns.tool").hexdigest()[:32]
    chunks = [
        _chunk(tool_calls=[ChoiceDeltaToolCall(index=0, id="c1", function=ToolCallFunction(name=wire))]),
    ]
    client = _make_client(monkeypatch, chunks)
    from drugpaper.gateway.base import ToolSchema

    req = ChatRequest(messages=[], tools=[ToolSchema(name="ns.tool", description="d", parameters={})])
    events = await _collect(client.chat_stream(req))
    finals = [e for e in events if e.type == "final"]
    assert finals[0].response.tool_calls[0].name == "ns.tool"


# ---------------------------------------------------------------- RoutedModelClient 回退


class _FlakyStreamClient:
    """第一次候选抛可重试错误，第二次候选正常。"""

    def __init__(self) -> None:
        self.model_name = "m"
        self.calls = 0

    async def chat(self, req: ChatRequest, *, task: str = "default") -> ChatResponse:
        return ChatResponse(content="ok")

    async def chat_stream(self, req: ChatRequest, *, task: str = "default") -> Any:
        self.calls += 1
        if self.calls == 1:
            raise ModelUnavailable("上游暂不可用")
        yield StreamDelta(text="hello")
        yield StreamFinal(response=ChatResponse(content="hello"))


async def test_routed_stream_falls_back_to_next_candidate() -> None:
    """未产出事件时可重试错误 → 回退下一候选；已产出事件不回退。"""
    from drugpaper.gateway.task_router import RoutedModelClient, TaskRouter

    router = TaskRouter.from_file(ROOT / "config/models.yaml")
    routed = RoutedModelClient(router)
    flaky = _FlakyStreamClient()
    routed._factory = lambda spec: flaky  # type: ignore[method-assign]
    # vision 有两个候选（gpt + qwen），都用同一个 flaky 客户端
    events = await _collect(routed.chat_stream(ChatRequest(messages=[]), task="vision"))
    finals = [e for e in events if e.type == "final"]
    assert len(finals) == 1 and finals[0].response.content == "hello"
    assert flaky.calls == 2


# ---------------------------------------------------------------- 运行时回调


class EchoIn(BaseModel):
    text: str


class RecordingStream:
    def __init__(self) -> None:
        self.tokens: list[str] = []
        self.tool_starts: list[str] = []
        self.tool_ends: list[tuple[str, bool]] = []

    def on_token(self, delta: str) -> None:
        self.tokens.append(delta)

    def on_tool_start(self, call: ToolCall) -> None:
        self.tool_starts.append(call.name)

    def on_tool_end(self, call: ToolCall, *, ok: bool, refs_count: int) -> None:
        self.tool_ends.append((call.name, ok))


class StreamingEchoModel:
    """先流式输出说明文本 + 工具调用，再提交答案。"""

    def __init__(self) -> None:
        self.phase = 0

    async def chat(self, req: ChatRequest, *, task: str = "default") -> ChatResponse:
        self.phase += 1
        if self.phase == 1:
            return ChatResponse(
                tool_calls=[ToolCall(id="t1", name="echo", arguments={"text": "hi"})],
                usage=Usage(input_tokens=1, output_tokens=1),
                model="fake",
            )
        return ChatResponse(
            tool_calls=[
                ToolCall(
                    id="sub",
                    name="submit_answer",
                    arguments={"answer": "完成", "citations": [], "warnings": []},
                )
            ],
            usage=Usage(input_tokens=1, output_tokens=1),
            model="fake",
        )

    async def chat_stream(self, req: ChatRequest, *, task: str = "default") -> Any:
        self.phase += 1
        if self.phase == 1:
            yield StreamDelta(text="我先")
            yield StreamDelta(text="查询")
            yield StreamToolCall(call=ToolCall(id="t1", name="echo", arguments={"text": "hi"}))
            yield StreamFinal(
                response=ChatResponse(
                    tool_calls=[ToolCall(id="t1", name="echo", arguments={"text": "hi"})],
                    usage=Usage(input_tokens=1, output_tokens=2),
                    model="fake",
                )
            )
        else:
            yield StreamToolCall(
                call=ToolCall(
                    id="sub",
                    name="submit_answer",
                    arguments={"answer": "完成", "citations": [], "warnings": []},
                )
            )
            yield StreamFinal(
                response=ChatResponse(
                    tool_calls=[
                        ToolCall(
                            id="sub",
                            name="submit_answer",
                            arguments={"answer": "完成", "citations": [], "warnings": []},
                        )
                    ],
                    usage=Usage(input_tokens=1, output_tokens=1),
                    model="fake",
                )
            )


class _FixedToolset:
    def __init__(self, registry: ToolRegistry, names: list[str]) -> None:
        self.registry = registry
        self.names = names

    def tools_for(self, state: Any) -> list[Any]:
        return [self.registry.get(n) for n in self.names]


class _Trace:
    def __init__(self) -> None:
        self.events: list[tuple[str, str]] = []

    def event(self, run_id: str, kind: str, payload: dict[str, Any]) -> None:
        self.events.append((run_id, kind))


async def test_runtime_stream_callbacks_fire(monkeypatch: Any) -> None:
    """运行时流式回调：token / tool_start（echo + submit_answer）/ tool_end 全部触发。"""

    @tool("echo", "echo")
    async def echo(ctx: ToolContext, args: EchoIn) -> ToolResult:
        return ToolResult(ok=True, data={"text": args.text}, refs=["seg_0"])

    registry = ToolRegistry([echo])
    stream = RecordingStream()
    rt = AgentRuntime(
        AgentConfig(
            name="t",
            system_prompt="s",
            toolset=_FixedToolset(registry, ["echo"]),
            answer_model=AgentAnswer,
            budget=Budget(max_steps=4, max_model_calls=6, max_tool_calls=4),
        ),
        model=StreamingEchoModel(),
        registry=registry,
        tracer=_Trace(),
        stream=stream,
    )
    result = await rt.run("问题", ToolContext(run_id="r", trace_id="r"))
    assert result.stop_reason == "answered"
    assert stream.tokens == ["我先", "查询"]
    assert stream.tool_starts == ["echo", "submit_answer"]
    # echo 的 tool_end（ok=True）+ submit_answer 的 tool_end（校验通过）
    assert ("echo", True) in stream.tool_ends
    assert ("submit_answer", True) in stream.tool_ends


# ---------------------------------------------------------------- SSE 端点


class SlowEchoModel:
    """慢模型：延迟后返回固定答案，给 SSE 流留出时间。"""

    async def chat(self, req: ChatRequest, *, task: str = "default") -> ChatResponse:
        await asyncio.sleep(0.05)
        return ChatResponse(
            tool_calls=[
                ToolCall(
                    id="sub",
                    name="submit_answer",
                    arguments={"answer": "答案ok", "citations": [], "warnings": []},
                )
            ],
            usage=Usage(input_tokens=1, output_tokens=1),
            model="fake",
        )

    async def chat_stream(self, req: ChatRequest, *, task: str = "default") -> Any:
        yield StreamDelta(text="正在")
        yield StreamDelta(text="思考")
        yield StreamFinal(
            response=ChatResponse(
                tool_calls=[
                    ToolCall(
                        id="sub",
                        name="submit_answer",
                        arguments={"answer": "答案ok", "citations": [], "warnings": []},
                    )
                ],
                usage=Usage(input_tokens=1, output_tokens=1),
                model="fake",
            )
        )


def _parse_sse(text: str) -> list[tuple[str, dict[str, Any]]]:
    events: list[tuple[str, dict[str, Any]]] = []
    for block in text.split("\n\n"):
        if not block.strip():
            continue
        lines = block.split("\n")
        name = lines[0].removeprefix("event: ").strip()
        data = json.loads(lines[1].removeprefix("data: "))
        events.append((name, data))
    return events


async def test_sse_event_sequence(tmp_path: Path) -> None:
    """Accept: text/event-stream → message.start → token* → … → message.end → done。"""
    from drugpaper.api.app import create_app

    sv = Services.from_settings(_settings(tmp_path))
    sv.model_override = SlowEchoModel()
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
            assert r.status_code == 200
            assert r.headers["content-type"].startswith("text/event-stream")
            events = _parse_sse(r.text)
            names = [n for n, _ in events]
            assert names[0] == "message.start"
            assert names[-1] == "done"
            assert "token" in names and "message.end" in names
            start = events[0][1]
            assert start["run_id"] and start["assistant_message_id"]
            end = next(d for n, d in events if n == "message.end")
            assert end["assistant_message"]["content"] == "答案ok"
            assert end["stop_reason"] == "answered"
        # 消息已落库
        async with sv.db.session("default") as s:
            rows = (await s.execute(__import__("sqlalchemy").select(MessageRow))).scalars().all()
            assert {r.role for r in rows} == {"user", "assistant"}
            a = next(r for r in rows if r.role == "assistant")
            assert a.status == "complete" and a.content == "答案ok"
    finally:
        await sv.aclose()


async def test_send_while_turn_in_progress_is_409(tmp_path: Path) -> None:
    """同会话已有进行中消息时（数据库级互斥），发送返回 409 RUN_IN_PROGRESS。"""
    from drugpaper.api.app import create_app

    sv = Services.from_settings(_settings(tmp_path))
    sv.model_override = SlowEchoModel()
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
            # 直接造一个进行中的消息（in_progress 唯一索引兜底，与进程内注册表无关）
            await sv.conversations().begin_turn(conv["id"], "a", user_id="default")
            r = await http.post(f"/api/v1/conversations/{conv['id']}/messages", json={"content": "b"})
            assert r.status_code == 409
            assert r.json()["error"]["code"] == "RUN_IN_PROGRESS"
    finally:
        await sv.aclose()


async def test_cancel_marks_message_cancelled(tmp_path: Path) -> None:
    """cancel 端点：进程内无运行任务时，把悬挂的进行中消息置 cancelled（数据库兜底）。"""
    from drugpaper.api.app import create_app

    sv = Services.from_settings(_settings(tmp_path))
    await sv.db.create_all()
    try:
        app = create_app(services=sv)
        async with (
            app.router.lifespan_context(app),
            httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://t") as http,
        ):
            conv = (await http.post("/api/v1/conversations", json={})).json()
            # 直接造一个进行中的悬挂消息（模拟进程重启后的状态）
            await sv.conversations().begin_turn(conv["id"], "q", user_id="default")
            r = await http.post(f"/api/v1/conversations/{conv['id']}/cancel")
            assert r.status_code == 200
            assert r.json()["cancelled"] is True
            msgs = (await http.get(f"/api/v1/conversations/{conv['id']}/messages")).json()["messages"]
            a = next(m for m in msgs if m["role"] == "assistant")
            assert a["status"] == "cancelled"
    finally:
        await sv.aclose()
