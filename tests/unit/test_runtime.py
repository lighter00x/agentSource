from __future__ import annotations

import asyncio
from typing import Any

import pytest
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import BaseModel

from drugpaper.agent.config import AgentConfig
from drugpaper.agent.defaults import StaticToolset
from drugpaper.agent.runtime import AgentRuntime
from drugpaper.agent.state import AgentAnswer, AgentState, Budget
from drugpaper.agent.validators import CitationValidator
from drugpaper.domain.ids import new_id
from drugpaper.gateway.base import ChatRequest, ChatResponse, ToolCall, Usage
from drugpaper.tools.protocol import ToolContext, ToolResult, tool
from drugpaper.tools.registry import ToolRegistry


class EchoIn(BaseModel):
    text: str


@tool("echo", "echo")
async def echo(ctx: ToolContext, args: EchoIn) -> ToolResult:
    return ToolResult(ok=True, data={"text": args.text}, refs=["p001.b001"])


class ScriptedModel:
    def __init__(self, responses: list[ChatResponse]) -> None:
        self.responses = responses
        self.calls = 0

    async def chat(self, req: ChatRequest, *, task: str = "default") -> ChatResponse:
        index = min(self.calls, len(self.responses) - 1)
        self.calls += 1
        return self.responses[index]


class Trace:
    def __init__(self) -> None:
        self.events: list[tuple[str, str, dict[str, Any]]] = []

    def event(self, run_id: str, kind: str, payload: dict[str, Any]) -> None:
        self.events.append((run_id, kind, payload))


def _submit(arguments: dict[str, Any], call_id: str = "sub") -> ChatResponse:
    return ChatResponse(
        tool_calls=[ToolCall(id=call_id, name="submit_answer", arguments=arguments)],
        usage=Usage(input_tokens=1, output_tokens=1),
        model="fake",
    )


def _runtime(
    model: Any,
    names: list[str],
    *,
    validators: list[Any] | None = None,
    budget: Budget | None = None,
    checkpointer: BaseCheckpointSaver[Any] | None = None,
    result_sink: Any = None,
    max_validation_retries: int = 1,
) -> AgentRuntime:
    registry = ToolRegistry([echo])
    return AgentRuntime(
        AgentConfig(
            name="test",
            system_prompt="test",
            toolset=StaticToolset(registry, names),
            validators=[CitationValidator()] if validators is None else validators,
            answer_model=AgentAnswer,
            budget=budget or Budget(max_steps=6, max_model_calls=8, max_tool_calls=4, max_wall_time_s=30),
            max_validation_retries=max_validation_retries,
        ),
        model,
        registry,
        Trace(),
        checkpointer=checkpointer,
        result_sink=result_sink,
    )


async def _final_messages(runtime: AgentRuntime, run_id: str) -> list[dict[str, Any]]:
    snapshot = await runtime._graph.aget_state({"configurable": {"thread_id": run_id}})
    values: Any = snapshot.values
    return list(values.get("messages", []))


async def test_tool_call_then_submit() -> None:
    model = ScriptedModel(
        [
            ChatResponse(
                tool_calls=[ToolCall(id="t1", name="echo", arguments={"text": "hi"})],
                usage=Usage(input_tokens=1, output_tokens=1),
                model="fake",
            ),
            _submit({"answer": "done", "citations": [{"ref": "p001.b001"}], "warnings": []}),
        ]
    )
    runtime = _runtime(model, ["echo"])
    result = await runtime.run("go", ToolContext(run_id=new_id("run"), trace_id="trace"))
    assert isinstance(runtime.tracer, Trace)
    tool_events = [payload for _, kind, payload in runtime.tracer.events if kind == "tool_call"]
    assert tool_events[0]["args"] == {"text": "hi"}
    assert result.stop_reason == "answered"
    assert result.model_calls == 2
    assert result.tool_calls == 1
    assert result.seen_refs == ["p001.b001"]


async def test_invalid_citation_retries_then_succeeds() -> None:
    model = ScriptedModel(
        [
            _submit({"answer": "bad", "citations": [{"ref": "missing"}], "warnings": []}, "s1"),
            _submit({"answer": "ok", "citations": [], "warnings": []}, "s2"),
        ]
    )
    result = await _runtime(model, []).run("go", ToolContext(run_id=new_id("run"), trace_id="trace"))
    assert result.stop_reason == "answered"
    assert result.model_calls == 2
    assert result.answer["answer"] == "ok"


async def test_validator_exception_becomes_error_result() -> None:
    class Boom:
        def validate(self, answer: BaseModel, state: Any) -> list[str]:
            raise RuntimeError("boom")

    model = ScriptedModel([_submit({"answer": "x", "citations": [], "warnings": []})])
    result = await _runtime(model, [], validators=[Boom()]).run(
        "go", ToolContext(run_id=new_id("run"), trace_id="trace")
    )
    assert result.stop_reason == "error"
    assert result.error is not None and "boom" in result.error


async def test_run_id_with_existing_checkpoint_is_rejected() -> None:
    model = ScriptedModel([_submit({"answer": "x", "citations": [], "warnings": []})])
    runtime = _runtime(model, [])
    ctx = ToolContext(run_id=new_id("run"), trace_id="trace")
    await runtime.run("go", ctx)
    with pytest.raises(ValueError, match="已有检查点"):
        await runtime.run("go again", ctx)


async def test_budget_steps_exhaustion_forces_finalize() -> None:
    model = ScriptedModel(
        [
            ChatResponse(
                tool_calls=[ToolCall(id="t1", name="echo", arguments={"text": "a"})],
                usage=Usage(input_tokens=1, output_tokens=1),
                model="fake",
            ),
            ChatResponse(
                tool_calls=[ToolCall(id="t2", name="echo", arguments={"text": "b"})],
                usage=Usage(input_tokens=1, output_tokens=1),
                model="fake",
            ),
            _submit({"answer": "forced", "citations": [], "warnings": []}, "forced1"),
        ]
    )
    runtime = _runtime(
        model,
        ["echo"],
        budget=Budget(max_steps=2, max_model_calls=6, max_tool_calls=10, max_wall_time_s=30),
    )
    result = await runtime.run("go", ToolContext(run_id=new_id("run"), trace_id="trace"))
    assert result.stop_reason == "budget_exhausted"
    assert result.answer["answer"] == "forced"
    assert any("预算已用尽" in warning for warning in result.warnings)


async def test_tool_call_limit_skips_extra_calls() -> None:
    model = ScriptedModel(
        [
            ChatResponse(
                tool_calls=[ToolCall(id=f"t{i}", name="echo", arguments={"text": str(i)}) for i in range(3)],
                usage=Usage(input_tokens=1, output_tokens=1),
                model="fake",
            ),
            _submit({"answer": "done", "citations": [], "warnings": []}),
        ]
    )
    runtime = _runtime(
        model,
        ["echo"],
        budget=Budget(max_steps=4, max_model_calls=8, max_tool_calls=2, max_wall_time_s=30),
    )
    ctx = ToolContext(run_id=new_id("run"), trace_id="trace")
    result = await runtime.run("go", ctx)
    assert result.tool_calls == 2  # 只有前两次真实执行
    assert result.stop_reason == "budget_exhausted"
    contents = [m["content"] for m in await _final_messages(runtime, ctx.run_id) if m["role"] == "tool"]
    assert any("budget exhausted" in content for content in contents)


async def test_pure_text_answer_is_converted() -> None:
    model = ScriptedModel(
        [
            ChatResponse(content="plain answer", usage=Usage(input_tokens=1, output_tokens=1), model="fake"),
            ChatResponse(
                parsed=AgentAnswer(answer="converted", citations=[], warnings=[]),
                usage=Usage(input_tokens=1, output_tokens=1),
                model="fake",
            ),
        ]
    )
    result = await _runtime(model, []).run("go", ToolContext(run_id=new_id("run"), trace_id="trace"))
    assert result.stop_reason == "answered"
    assert result.answer["answer"] == "converted"
    assert result.model_calls == 2


async def test_cancelled_run_can_be_resumed() -> None:
    class CancelOnce:
        def __init__(self) -> None:
            self.calls = 0

        async def chat(self, req: ChatRequest, *, task: str = "default") -> ChatResponse:
            self.calls += 1
            if self.calls == 1:
                raise asyncio.CancelledError()
            raise AssertionError("unexpected second call")

    checkpointer = InMemorySaver()
    ctx = ToolContext(run_id=new_id("run"), trace_id="trace")
    with pytest.raises(asyncio.CancelledError):
        await _runtime(CancelOnce(), [], checkpointer=checkpointer).run("go", ctx)

    result = await _runtime(
        ScriptedModel([_submit({"answer": "after resume", "citations": [], "warnings": []})]),
        [],
        checkpointer=checkpointer,
    ).resume(ctx)
    assert result.stop_reason == "answered"
    assert result.answer["answer"] == "after resume"


async def test_submit_answer_tool_messages_are_paired() -> None:
    class RecordingSink:
        def __init__(self) -> None:
            self.results: list[dict[str, Any]] = []

        async def publish(self, result: dict[str, Any], state: AgentState) -> None:
            self.results.append(result)

    sink = RecordingSink()
    ctx = ToolContext(run_id=new_id("run"), trace_id="trace")
    runtime = _runtime(
        ScriptedModel([_submit({"answer": "ok", "citations": [], "warnings": []}, "sub1")]),
        [],
        result_sink=sink,
    )
    result = await runtime.run("go", ctx)
    assert result.published is True
    assert sink.results and sink.results[0]["answer"] == "ok"

    messages = await _final_messages(runtime, ctx.run_id)
    called = {c["id"] for m in messages if m["role"] == "assistant" for c in m.get("tool_calls", [])}
    answered = {m["tool_call_id"] for m in messages if m["role"] == "tool"}
    assert called == {"sub1"}
    assert called <= answered


async def test_validation_failure_without_retries_marks_unpublished() -> None:
    model = ScriptedModel(
        [_submit({"answer": "bad", "citations": [{"ref": "missing"}], "warnings": []}, "s1")]
    )
    ctx = ToolContext(run_id=new_id("run"), trace_id="trace")
    runtime = _runtime(model, [], max_validation_retries=0)
    result = await runtime.run("go", ctx)
    assert result.stop_reason == "validation_failed"
    assert result.published is False
    acks = [
        m
        for m in await _final_messages(runtime, ctx.run_id)
        if m["role"] == "tool" and m.get("tool_call_id") == "s1"
    ]
    assert acks and '"ok":false' in acks[0]["content"]


async def test_model_affinity_is_stable_per_conversation_and_scoped_per_user() -> None:
    requests: list[ChatRequest] = []

    class Model:
        async def chat(self, req: ChatRequest, *, task: str = "default") -> ChatResponse:
            requests.append(req)
            return _submit({"answer": "ok", "citations": [], "warnings": []})

    runtime = _runtime(Model(), [], validators=[])
    for i in range(2):
        result = await runtime.run(
            "hello",
            ToolContext(run_id=f"turn-{i}", trace_id="trace", user_id="alice"),
            thread_id="conversation-one",
        )
        assert result.stop_reason == "answered"
    assert requests[0].session_id == requests[1].session_id == requests[0].prompt_cache_key
    assert requests[0].thread_id == requests[1].thread_id
    result = await runtime.run(
        "hello", ToolContext(run_id="other", trace_id="trace", user_id="bob"), thread_id="conversation-two"
    )
    assert result.stop_reason == "answered"
    assert requests[0].session_id != requests[2].session_id
