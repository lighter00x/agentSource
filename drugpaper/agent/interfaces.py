"""AgentRuntime 的扩展点。后续阶段只替换实现，不改调用方。

| 接口 | P1 实现 | 替换阶段 |
|---|---|---|
| ToolsetProvider | StaticToolset | P3 DisclosureToolset（渐进式披露） |
| ContextAssembler | SimpleAssembler | P3 PromptAssembler |
| AnswerValidator | CitationValidator / NoopValidator | P5/P6 各层校验器 |
| Tracer | JsonlTracer / ConsolePrinter | P2 RunRecord 入库 |
"""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable

from pydantic import BaseModel, Field

from drugpaper.agent.state import AgentState
from drugpaper.gateway.base import ImagePart, Message, ToolCall
from drugpaper.tools.protocol import Tool


class ToolsetProvider(Protocol):
    def tools_for(self, state: AgentState) -> list[Tool]:
        """本轮提供给模型的工具（不含运行时自带的 submit_answer）。"""
        ...


class ContextAssembler(Protocol):
    def build(self, state: AgentState) -> list[Message]:
        """组装本轮发给模型的完整消息列表。"""
        ...


class AnswerValidator(Protocol):
    def validate(self, answer: BaseModel, state: AgentState) -> list[str]:
        """返回问题列表；空列表表示通过。"""
        ...


@runtime_checkable
class AnswerSanitizer(Protocol):
    """可选能力：重答仍不通过时，由运行时调用它清理答案（例如删除无效引用）。"""

    def sanitize(self, answer: BaseModel, state: AgentState) -> BaseModel: ...


class Tracer(Protocol):
    def event(self, run_id: str, kind: str, payload: dict[str, Any]) -> None: ...


class StreamCallback(Protocol):
    """运行时流式回调。方法必须是同步的（在图节点内直接调用，不引入 await）。

    - ``on_token``：模型文本增量（未清洗 think 块）
    - ``on_tool_start``：模型决定调用某工具时（含 submit_answer，它不经过 _execute_tools）
    - ``on_tool_end``：工具拿到结果后（含被预算跳过的调用）；submit_answer 在校验完成时触发
    - ``on_explore_*``：子 agent（探索类嵌套运行）事件，``explore_id`` 贯穿一轮内的多次探索；
      默认空实现——未关注探索过程的宿主无需覆盖（显式继承本协议即可继承空方法体）。
    """

    def on_token(self, delta: str) -> None: ...

    def on_tool_start(self, call: ToolCall) -> None: ...

    def on_tool_end(self, call: ToolCall, *, ok: bool, refs_count: int) -> None: ...

    def on_explore_start(self, explore_id: str, query: str) -> None:
        """子探索开始（query 为宿主定义的信息需求描述）。"""
        return None

    def on_explore_token(self, explore_id: str, delta: str) -> None:
        """子 agent 中间思考文本增量。"""
        return None

    def on_explore_tool_start(self, explore_id: str, call_id: str, name: str, args_summary: str) -> None:
        """子 agent 的一个工具步骤开始。"""
        return None

    def on_explore_tool_end(
        self, explore_id: str, call_id: str, name: str, ok: bool, refs_count: int
    ) -> None:
        """子 agent 的一个工具步骤结束。"""
        return None

    def on_explore_end(
        self, explore_id: str, ok: bool, steps: int, conclusion: str, error: str | None
    ) -> None:
        """子探索结束（ok=false 时 conclusion 为空、error 携带原因）。"""
        return None


class AgentResultSink(Protocol):
    """Optional durable sink for a structurally and semantically validated final result."""

    async def publish(self, result: dict[str, Any], state: AgentState) -> None: ...


class InjectedAgentContext(BaseModel):
    """Ephemeral prompt projection plus the durable event cursor it covers."""

    messages: list[Message] = Field(default_factory=list)
    shared_event_cursor: int = 0


class AgentContextInjector(Protocol):
    async def load(self, state: AgentState) -> InjectedAgentContext: ...


class ImageResolver(Protocol):
    """把 ``ImagePart.blob_ref`` 解析为可发给模型的 ``ImagePart``（带 ``data_b64``）。

    checkpoint / 消息里只存 ``blob_ref``；到发请求前才取字节，避免图像字节进入检查点。
    实现应绑定 ``user_id``（BlobStore 按 user 隔离）；解析失败抛异常，由运行时转为显式模型调用失败。
    """

    async def resolve(self, part: ImagePart, state: AgentState) -> ImagePart: ...
