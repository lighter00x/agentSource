"""Agent 状态、预算与答案模型。

LangGraph 状态中只存 JSON 友好的数据（消息以 Message.model_dump() 形式存放），
便于 checkpointer 序列化（P1 内存，P2 换 Postgres）。读取时用 state_messages() 还原。
"""

from __future__ import annotations

import operator
import time
from typing import Annotated, Any, TypedDict

from pydantic import BaseModel, Field

from drugpaper.gateway.base import ContentPart, Message, TextPart, Usage

STOP_ANSWERED = "answered"
STOP_BUDGET_EXHAUSTED = "budget_exhausted"
STOP_ERROR = "error"
STOP_VALIDATION_FAILED = "validation_failed"


class Budget(BaseModel):
    max_steps: int = 8  # 一次"模型调用 + 工具执行"算一步
    max_model_calls: int = 10
    max_tool_calls: int = 20
    max_wall_time_s: float = 180

    def exhausted_reason(self, state: AgentState, now: float | None = None) -> str | None:
        """任一预算用尽时返回原因，否则返回 None。"""
        if state["steps"] >= self.max_steps:
            return f"steps {state['steps']}/{self.max_steps}"
        if state["model_calls"] >= self.max_model_calls:
            return f"model_calls {state['model_calls']}/{self.max_model_calls}"
        if state["tool_calls"] >= self.max_tool_calls:
            return f"tool_calls {state['tool_calls']}/{self.max_tool_calls}"
        elapsed = (now if now is not None else time.time()) - state["started_at"]
        if elapsed >= self.max_wall_time_s:
            return f"wall_time {elapsed:.1f}s/{self.max_wall_time_s}s"
        return None


class Citation(BaseModel):
    ref: str = Field(description="块 ID，必须来自工具返回结果，例如 p000.b007")
    quote: str | None = Field(default=None, description="可选：该块中的原文片段（逐字摘录）")


class AgentAnswer(BaseModel):
    answer: str = Field(description="回答正文")
    citations: list[Citation] = Field(default_factory=list, description="支撑回答的引用")
    warnings: list[str] = Field(default_factory=list, description="不确定之处、未找到依据等说明")


class AgentState(TypedDict):
    capability_state: dict[str, Any]
    run_id: str
    # 首轮输入：纯文本，或 TextPart / ImagePart 的 model_dump() 列表。
    # 图像只存 blob_ref，发请求前才由运行时解析为字节，checkpoint 里不含图像字节。
    user_input: str | list[dict[str, Any]]
    ctx: dict[str, Any]  # ToolContext.model_dump()
    messages: Annotated[list[dict[str, Any]], operator.add]  # 历史消息（不含系统提示与用户问题）
    prompt: list[dict[str, Any]]  # assemble 产出：本轮发给模型的完整消息
    seen_refs: Annotated[list[str], operator.add]  # 工具结果中出现过的节点 ID；读取时转集合
    # 自动发现层的持久化游标；与 LangGraph checkpoint 一起提交，保证公告至少投递一次。
    shared_event_cursor: int
    steps: int
    model_calls: int
    tool_calls: int
    started_at: float
    usage: dict[str, int]
    pending_calls: list[dict[str, Any]]  # 本轮待执行的普通工具调用（ToolCall.model_dump()）
    submission: dict[str, Any] | None  # 待校验的答案：source / arguments / parsed / call_ids
    route: str | None  # 节点给出的下一步，由条件边读取
    validation_retries: int
    budget_exhausted: bool
    final: dict[str, Any] | None
    stop_reason: str | None  # answered / budget_exhausted / error / validation_failed
    error: str | None
    warnings: list[str]
    # 最终答案是否已通过 result_sink 成功发布（会话任务失败传播依据）
    published: bool


def dump_user_input(user_input: str | list[ContentPart]) -> str | list[dict[str, Any]]:
    """首轮输入的 checkpoint 形态：文本原样，内容部分转为 model_dump()。"""
    if isinstance(user_input, str):
        return user_input
    return [p.model_dump() for p in user_input]


def user_input_text(state: AgentState) -> str:
    """首轮输入的纯文本视图（忽略图像），用于追踪和不需要图像的场合。"""
    raw = state.get("user_input", "")
    if isinstance(raw, str):
        return raw
    return "".join(TextPart.model_validate(p).text for p in raw if p.get("type") == "text")


def initial_state(run_id: str, user_input: str | list[ContentPart], ctx: dict[str, Any]) -> AgentState:
    return AgentState(
        capability_state={},
        run_id=run_id,
        user_input=dump_user_input(user_input),
        ctx=ctx,
        messages=[],
        prompt=[],
        seen_refs=[],
        shared_event_cursor=0,
        steps=0,
        model_calls=0,
        tool_calls=0,
        started_at=time.time(),
        usage=Usage().model_dump(),
        pending_calls=[],
        submission=None,
        route=None,
        validation_retries=0,
        budget_exhausted=False,
        final=None,
        stop_reason=None,
        error=None,
        warnings=[],
        published=False,
    )


def state_messages(state: AgentState) -> list[Message]:
    return [Message.model_validate(m) for m in state.get("messages", [])]


def seen_ref_set(state: AgentState) -> set[str]:
    return set(state.get("seen_refs", []))


class AgentRunResult(BaseModel):
    run_id: str
    answer: dict[str, Any]  # answer_model.model_dump()；默认结构见 AgentAnswer
    stop_reason: str
    steps: int
    model_calls: int
    tool_calls: int
    usage: Usage
    seen_refs: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    error: str | None = None
    elapsed_ms: int = 0
    # 最终答案是否已通过 result_sink 发布（无 sink 或发布失败时为 False）
    published: bool = False
    # P2 起：引用解析为证据（EvidenceRef 的 dict 形式：node_id、page、regions、char_span…），由装配层填充
    evidence: list[dict[str, Any]] = Field(default_factory=list)

    def answer_as[T: BaseModel](self, model: type[T]) -> T:
        return model.model_validate(self.answer)
