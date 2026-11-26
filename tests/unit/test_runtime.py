from __future__ import annotations

from typing import Any

import pytest
from pydantic import BaseModel

from drugpaper.agent.config import AgentConfig
from drugpaper.agent.defaults import StaticToolset
from drugpaper.agent.runtime import AgentRuntime
from drugpaper.agent.state import AgentAnswer, Budget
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


def _runtime(model: Any, names: list[str], *, validators: list[Any] | None = None) -> AgentRuntime:
    registry = ToolRegistry([echo])
    return AgentRuntime(
        AgentConfig(
            name="test",
            system_prompt="test",
            toolset=StaticToolset(registry, names),
            validators=[CitationValidator()] if validators is None else validators,
            answer_model=AgentAnswer,
            budget=Budget(max_steps=6, max_model_calls=8, max_tool_calls=4, max_wall_time_s=30),
        ),
        model,
        registry,
        Trace(),
    )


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
    result = await _runtime(model, ["echo"]).run("go", ToolContext(run_id=new_id("run"), trace_id="trace"))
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
