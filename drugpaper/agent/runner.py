"""最小的 Agent 装配层：把 AgentConfig、工具、模型、追踪、检查点和会话结果串起来。

这一层是框架的「可运行闭环」入口：API / CLI 只依赖 `AgentRunner`，不直接拼
`AgentRuntime`。业务 Agent 通过 `AgentDefinition` 声明提示、工具和预算。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from langgraph.checkpoint.base import BaseCheckpointSaver

from drugpaper.agent.config import AgentConfig
from drugpaper.agent.defaults import StaticToolset
from drugpaper.agent.interfaces import Tracer
from drugpaper.agent.runtime import AgentRuntime
from drugpaper.agent.state import AgentAnswer, AgentRunResult, Budget
from drugpaper.agent.validators import CitationValidator
from drugpaper.collaboration.context import SessionDiscoveryInjector
from drugpaper.collaboration.sink import SessionResultSink
from drugpaper.domain.ids import new_id
from drugpaper.tools.protocol import ToolContext

if TYPE_CHECKING:
    from drugpaper.services import Services
    from drugpaper.skills.bootstrap import SkillServices


@dataclass(frozen=True)
class AgentDefinition:
    """一个 Agent 与另一个 Agent 的全部差别。"""

    name: str
    description: str
    system_prompt: str
    tools: list[str] = field(default_factory=list)
    include_skills: bool = True
    task: str = "default"
    budget: Budget = field(default_factory=Budget)
    temperature: float = 0.0
    max_tokens: int = 2048
    model_timeout_s: float = 60
    max_validation_retries: int = 1


DEFAULT_AGENTS: dict[str, AgentDefinition] = {
    "assistant": AgentDefinition(
        name="assistant",
        description="通用任务 Agent：可调用内置工具、Skill 和会话协作工具。",
        system_prompt=(
            "你是一个通用任务 Agent。只使用工具结果中明确出现的信息作答；"
            "引用必须来自工具结果中的 ID。需要时使用提供的工具，完成时调用 "
            "submit_answer 提交符合 Schema 的 JSON。"
        ),
        tools=["echo", "now"],
    ),
    "collaborator": AgentDefinition(
        name="collaborator",
        description="会话协作 Agent：读取/发布同一 session 内已校验的 JSON 产物。",
        system_prompt=(
            "你负责在会话内协作。目录卡只用于发现，不是事实或证据；使用共享信息前"
            "必须调用 inspect_shared_object 读取权威 JSON，并记录 object_id 与 payload hash。"
            "最终结果调用 submit_answer 提交。"
        ),
        tools=["search_shared_objects", "inspect_shared_object", "read_shared_events"],
        include_skills=False,
    ),
}


class AgentRunner:
    def __init__(
        self,
        services: Services,
        bundle: SkillServices,
        *,
        tracer: Tracer,
        checkpointer: BaseCheckpointSaver[Any] | None = None,
        model: Any = None,
    ) -> None:
        self.services = services
        self.bundle = bundle
        self.tracer = tracer
        self.checkpointer = checkpointer
        # 测试或宿主可注入自定义 ModelClient；默认使用 bootstrap 装配的任务路由客户端。
        self.model = model or bundle.models

    def catalog(self) -> dict[str, AgentDefinition]:
        return dict(DEFAULT_AGENTS)

    def definitions(self) -> list[dict[str, str]]:
        return [{"name": d.name, "description": d.description} for d in DEFAULT_AGENTS.values()]

    def _tool_names(self, definition: AgentDefinition) -> list[str]:
        names = list(definition.tools)
        if definition.include_skills:
            names.extend(
                name
                for name in self.bundle.tools.names()
                if getattr(self.bundle.tools.get(name), "is_skill", False)
            )
        return [name for name in dict.fromkeys(names) if name in self.bundle.tools.names()]

    async def run(
        self,
        agent_name: str,
        user_input: str,
        *,
        user_id: str = "default",
        run_id: str | None = None,
        session_id: str | None = None,
        task_id: str | None = None,
        scope_id: str | None = None,
    ) -> AgentRunResult:
        definition = DEFAULT_AGENTS.get(agent_name)
        if definition is None:
            raise KeyError(f"未知 Agent：{agent_name}")
        if (session_id is None) != (task_id is None):
            raise ValueError("session_id 与 task_id 必须同时提供或同时省略")

        run_id = run_id or new_id("run")
        toolset = StaticToolset(self.bundle.tools, self._tool_names(definition))
        result_sink = (
            SessionResultSink(
                self.services.collaboration(),
                schema_name=f"{agent_name}_result",
            )
            if session_id is not None and task_id is not None
            else None
        )
        context_injector = (
            SessionDiscoveryInjector(self.services.collaboration()) if session_id is not None else None
        )
        config = AgentConfig(
            name=definition.name,
            system_prompt=definition.system_prompt,
            toolset=toolset,
            validators=[CitationValidator()],
            answer_model=AgentAnswer,
            budget=definition.budget,
            task=definition.task,
            temperature=definition.temperature,
            max_tokens=definition.max_tokens,
            model_timeout_s=definition.model_timeout_s,
            max_validation_retries=definition.max_validation_retries,
        )
        runtime = AgentRuntime(
            config=config,
            model=self.model,
            registry=self.bundle.tools,
            tracer=self.tracer,
            checkpointer=self.checkpointer,
            result_sink=result_sink,
            context_injector=context_injector,
        )
        ctx = ToolContext(
            run_id=run_id,
            trace_id=run_id,
            user_id=user_id,
            session_id=session_id,
            task_id=task_id,
            scope_id=scope_id,
        )
        result = await runtime.run(user_input, ctx)
        flush = getattr(self.tracer, "flush", None)
        if flush is not None:
            await flush()
        return result
