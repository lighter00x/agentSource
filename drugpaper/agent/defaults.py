"""扩展点的 P1 默认实现。"""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, TypeVar

from pydantic import BaseModel, TypeAdapter

from drugpaper.agent.state import AgentState, state_messages
from drugpaper.compose import AssembledPrompt, CapabilityCandidate, PromptAssembler, PromptParts
from drugpaper.gateway.base import ContentPart, Message
from drugpaper.tools.protocol import Tool, ToolContext
from drugpaper.tools.registry import ToolRegistry

# ContentPart 是 Union，用 TypeAdapter 做 model_dump() → 实例的还原
_CONTENT_PART: TypeAdapter[ContentPart] = TypeAdapter(ContentPart)


def _content_parts(raw: str | list[dict[str, Any]]) -> str | list[ContentPart]:
    if isinstance(raw, str):
        return raw
    return [_CONTENT_PART.validate_python(p) for p in raw]


def _user_input_material(raw: str | list[dict[str, Any]]) -> list[str | ContentPart]:
    """首轮输入作为任务材料：文本是一个字符串项，多模态展开为各个内容部分。"""
    if isinstance(raw, str):
        return [raw]
    return list(_content_parts(raw))


class StaticToolset:
    """固定工具列表（按名称从注册表取）。"""

    def __init__(self, registry: ToolRegistry, names: list[str]) -> None:
        missing = [n for n in names if n not in registry]
        if missing:
            raise KeyError(f"工具未注册：{', '.join(missing)}")
        self._tools = [registry.get(n) for n in names]

    def tools_for(self, state: AgentState) -> list[Tool]:
        return list(self._tools)


class ScopeAwareToolset:
    """基础工具始终开放；``scope_tools`` 仅在 ``ToolContext.scope_id`` 非空时追加。

    框架不解释 ``scope_id`` 的业务含义（文档、数据集、工作区等），只把它作为
    「本轮运行是否绑定了外部作用域」的信号；业务工具（如文档检索）由宿主层注册并
    声明在 ``scope_tools`` 里。这样既满足「按会话决定工具集」，又不把业务语义塞进框架。
    """

    def __init__(self, registry: ToolRegistry, base_names: list[str], scope_names: list[str]) -> None:
        all_names = [*base_names, *scope_names]
        missing = [n for n in all_names if n not in registry]
        if missing:
            raise KeyError(f"工具未注册：{', '.join(missing)}")
        self._base = [registry.get(n) for n in base_names]
        self._scope = [registry.get(n) for n in scope_names]

    def tools_for(self, state: AgentState) -> list[Tool]:
        ctx = ToolContext.model_validate(state["ctx"])
        if ctx.scope_id is None:
            return list(self._base)
        return [*self._base, *self._scope]


class SimpleAssembler:
    """系统提示 + 历史消息。

    本轮用户输入已经作为 ``messages`` 的首条消息进入状态（见 ``AgentRuntime.run``），
    这里不再重复注入 ``user_input``，避免多轮对话时同一条 user 消息出现两次。
    """

    def __init__(self, system_prompt: str) -> None:
        self.system_prompt = system_prompt

    def build(self, state: AgentState) -> list[Message]:
        return [
            Message(role="system", content=self.system_prompt),
            *state_messages(state),
        ]


class NoopValidator:
    def validate(self, answer: BaseModel, state: AgentState) -> list[str]:
        return []


CapabilityProvider = Callable[[AgentState], list[CapabilityCandidate]]
_T = TypeVar("_T")


@dataclass
class LayeredContextAssembler:
    """`ContextAssembler` 协议的分层实现：系统提示 → 用户问题 → 能力目录 → 历史。

    `capability_provider` 每个 run 只调用一次（按 run_id 缓存），保证多轮之间
    能力块不变、前缀稳定；`last_for` 供运行时读取本轮披露结果。
    """

    system_prompt: str
    capability_provider: CapabilityProvider | None = None
    assembler: PromptAssembler | None = None
    on_disclosed: Callable[[AgentState, AssembledPrompt], None] | None = None

    def __post_init__(self) -> None:
        self._assembler = self.assembler or PromptAssembler()
        # 每个 run 的能力候选与组装结果；限制容量，避免长期运行进程无限增长。
        self._caps: OrderedDict[str, list[CapabilityCandidate]] = OrderedDict()
        self._last: OrderedDict[str, AssembledPrompt] = OrderedDict()
        self.last: AssembledPrompt | None = None
        self._cache_size = 128

    @staticmethod
    def _remember(store: OrderedDict[str, _T], key: str, value: _T, limit: int) -> None:
        store[key] = value
        store.move_to_end(key)
        while len(store) > limit:
            store.popitem(last=False)

    def last_for(self, run_id: str) -> AssembledPrompt | None:
        return self._last.get(run_id)

    def build(self, state: AgentState) -> list[Message]:
        run_id = state["run_id"]
        first = run_id not in self._caps
        if first:
            caps = self.capability_provider(state) if self.capability_provider else []
            self._remember(self._caps, run_id, caps, self._cache_size)
        # 本轮用户输入已作为 ``messages`` 的首条消息进入状态（见 ``AgentRuntime.run``），
        # 这里只注入能力目录，历史从 ``messages`` 读取，避免 user 输入重复出现。
        out = self._assembler.build(
            PromptParts(
                system_rules=[self.system_prompt],
                task_material=[],
                capabilities=self._caps[run_id],
                history=state_messages(state),
            )
        )
        self.last = out
        self._remember(self._last, run_id, out, self._cache_size)
        if first and self.on_disclosed is not None:
            self.on_disclosed(state, out)
        return out.messages
