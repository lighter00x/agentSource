"""最小的 Agent 装配层：把 AgentConfig、工具、模型、追踪、检查点和会话结果串起来。

这一层是框架的「可运行闭环」入口：API / CLI 只依赖 `AgentRunner`，不直接拼
`AgentRuntime`。业务 Agent 通过 `AgentDefinition` 声明提示、工具和预算。

支持两种工具开放模式：
- 固定工具集（`progressive_disclosure=False`）：`tools` + `include_skills` 静态开放；
- 渐进式 Skill 披露（`progressive_disclosure=True`）：每轮 prompt 注入有界能力目录，
  Skill 需通过 `load_capability` 激活后才能调用，空闲 4 轮自动卸载。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from langgraph.checkpoint.base import BaseCheckpointSaver

from drugpaper.agent.config import AgentConfig
from drugpaper.agent.defaults import LayeredContextAssembler, ScopeAwareToolset, StaticToolset
from drugpaper.agent.images import BlobStoreImageResolver
from drugpaper.agent.interfaces import Tracer
from drugpaper.agent.runtime import AgentRuntime
from drugpaper.agent.state import AgentAnswer, AgentRunResult, AgentState, Budget, user_input_text
from drugpaper.agent.validators import CitationValidator
from drugpaper.capabilities.router import CapabilityRouter, DisclosureContext
from drugpaper.capabilities.toolset import DisclosureToolset
from drugpaper.collaboration.context import SessionDiscoveryInjector
from drugpaper.collaboration.sink import SessionResultSink
from drugpaper.compose import CapabilityCandidate
from drugpaper.domain.ids import new_id
from drugpaper.gateway.base import ContentPart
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
    # 渐进式 Skill 披露：能力目录注入 prompt，Skill 经 load_capability 激活后才可用；
    # 开启时 include_skills 不再生效（Skill 不静态开放）。
    progressive_disclosure: bool = False
    # 仅在 ToolContext.scope_id 非空时开放的工具（业务工具由宿主注册，框架只透传 scope 信号）。
    # 与 progressive_disclosure 互斥：渐进式披露下工具由 DisclosureToolset 统一管理。
    scope_tools: list[str] = field(default_factory=list)
    task: str = "default"
    budget: Budget = field(default_factory=Budget)
    temperature: float = 0.0
    max_tokens: int = 2048
    model_timeout_s: float = 60
    max_validation_retries: int = 1


DEFAULT_AGENTS: dict[str, AgentDefinition] = {
    "assistant": AgentDefinition(
        name="assistant",
        description="通用任务 Agent：渐进式 Skill 披露，能力按需激活；内置工具始终可用。",
        system_prompt=(
            "你是一个通用任务 Agent。只使用工具结果中明确出现的信息作答；"
            "引用必须来自工具结果中的 ID。需要未激活的能力时，先调用 load_capability 激活，"
            "完成时调用 submit_answer 提交符合 Schema 的 JSON。"
        ),
        tools=["echo", "now"],
        progressive_disclosure=True,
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
    "viewer": AgentDefinition(
        name="viewer",
        description="视觉查看 Agent：通过 load_image 加载 BlobStore 中的图像并描述 / 回答关于图像的问题。",
        system_prompt=(
            "你负责查看图像。需要看图时先调用 load_image（参数是图像的 blob_ref），"
            "图像会作为附件出现在随后的消息里；只根据图像内容和工具结果作答，不要猜测看不到的细节。"
            "完成时调用 submit_answer 提交。"
        ),
        tools=["load_image"],
        include_skills=False,
        task="vision",
        budget=Budget(max_steps=4, max_model_calls=6, max_tool_calls=4, max_wall_time_s=180),
        max_tokens=1024,
        model_timeout_s=120,
    ),
    "doc_qa": AgentDefinition(
        name="doc_qa",
        description="文档问答 Agent：检索绑定文档的段落并带引用作答；仅在会话绑定文档（scope_id 非空）时开放检索工具。",
        system_prompt=(
            "你负责回答关于当前文档的问题。先调用 search_document 检索相关段落再作答；"
            "引用只能使用检索结果里的 block_id；检索不到依据时在 warnings 里说明，不要编造。"
            "图表相关问题必要时用 load_image 查看。完成时调用 submit_answer 提交。"
        ),
        tools=["load_image"],
        scope_tools=["search_document", "lookup_figure"],
        include_skills=False,
        task="vision",
        budget=Budget(max_steps=6, max_model_calls=8, max_tool_calls=10, max_wall_time_s=180),
        max_tokens=2048,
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

    def _validated_tool_names(self, definition: AgentDefinition, names: list[str]) -> list[str]:
        unique = list(dict.fromkeys(names))
        missing = [n for n in unique if n not in self.bundle.tools]
        if missing:
            raise KeyError(f"Agent {definition.name} 引用了未注册的工具：{', '.join(missing)}")
        return unique

    def _tool_names(self, definition: AgentDefinition) -> list[str]:
        names = list(definition.tools)
        if definition.include_skills:
            names.extend(
                name
                for name in self.bundle.tools.names()
                if getattr(self.bundle.tools.get(name), "is_skill", False)
            )
        return self._validated_tool_names(definition, names)

    def _disclosure_runtime(
        self, definition: AgentDefinition
    ) -> tuple[DisclosureToolset, LayeredContextAssembler]:
        """渐进式披露装配：固定核心工具 + 元工具；Skill 经 load_capability 激活。"""
        core = self._validated_tool_names(definition, list(definition.tools))
        toolset = DisclosureToolset(self.bundle.tools, core, self.bundle.index)
        router = CapabilityRouter(self.bundle.index)

        def provider(state: AgentState) -> list[CapabilityCandidate]:
            return router.preselect(
                DisclosureContext(
                    user_id=str(state.get("ctx", {}).get("user_id", "default")),
                    audience="agent",
                    intents=[user_input_text(state)],
                    loaded=list(state.get("capability_state", {}).get("loaded", {})),
                    kinds=["skill", "toolkit"],
                )
            ).candidates

        assembler = LayeredContextAssembler(definition.system_prompt, capability_provider=provider)
        return toolset, assembler

    def _runtime_for(
        self, definition: AgentDefinition, session_id: str | None, task_id: str | None
    ) -> AgentRuntime:
        toolset: StaticToolset | ScopeAwareToolset | DisclosureToolset
        assembler: LayeredContextAssembler | None
        if definition.progressive_disclosure:
            if definition.scope_tools:
                raise ValueError(
                    f"Agent {definition.name} 同时开启了 progressive_disclosure 与 scope_tools，二者互斥"
                )
            toolset, assembler = self._disclosure_runtime(definition)
        elif definition.scope_tools:
            base = self._validated_tool_names(definition, list(definition.tools))
            scope = self._validated_tool_names(definition, list(definition.scope_tools))
            toolset = ScopeAwareToolset(self.bundle.tools, base, scope)
            assembler = None
        else:
            toolset = StaticToolset(self.bundle.tools, self._tool_names(definition))
            assembler = None
        result_sink = (
            SessionResultSink(
                self.services.collaboration(),
                schema_name=f"{definition.name}_result",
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
            assembler=assembler,
            validators=[CitationValidator()],
            answer_model=AgentAnswer,
            budget=definition.budget,
            task=definition.task,
            temperature=definition.temperature,
            max_tokens=definition.max_tokens,
            model_timeout_s=definition.model_timeout_s,
            max_validation_retries=definition.max_validation_retries,
        )
        return AgentRuntime(
            config=config,
            model=self.model,
            registry=self.bundle.tools,
            tracer=self.tracer,
            checkpointer=self.checkpointer,
            result_sink=result_sink,
            context_injector=context_injector,
            image_resolver=BlobStoreImageResolver(self.services.store_for),
        )

    async def _report_task_failure(
        self,
        result: AgentRunResult,
        *,
        session_id: str,
        task_id: str,
        user_id: str,
    ) -> None:
        """运行未成功发布结果时，把失败显式写入会话任务，不能让任务停留在 queued。"""
        if result.published:
            return
        await self.services.collaboration().fail_task(
            session_id=session_id,
            task_id=task_id,
            user_id=user_id,
            error={"stop_reason": result.stop_reason, "message": result.error or ""},
        )

    async def _flush_tracer(self) -> None:
        flush = getattr(self.tracer, "flush", None)
        if flush is not None:
            await flush()

    async def run(
        self,
        agent_name: str,
        user_input: str | list[ContentPart],
        *,
        user_id: str = "default",
        run_id: str | None = None,
        session_id: str | None = None,
        task_id: str | None = None,
        scope_id: str | None = None,
        thread_id: str | None = None,
    ) -> AgentRunResult:
        definition = DEFAULT_AGENTS.get(agent_name)
        if definition is None:
            raise KeyError(f"未知 Agent：{agent_name}")
        if (session_id is None) != (task_id is None):
            raise ValueError("session_id 与 task_id 必须同时提供或同时省略")

        run_id = run_id or new_id("run")
        runtime = self._runtime_for(definition, session_id, task_id)
        ctx = ToolContext(
            run_id=run_id,
            trace_id=run_id,
            user_id=user_id,
            session_id=session_id,
            task_id=task_id,
            scope_id=scope_id,
        )
        # thread_id 决定 checkpoint 线程：多轮会话场景由宿主层传入 conversation_id，
        # 使同一会话的所有 run 共享累积的历史；默认仍等于 run_id（单次运行，无跨轮历史）。
        result = await runtime.run(user_input, ctx, thread_id=thread_id)
        if session_id is not None and task_id is not None:
            await self._report_task_failure(result, session_id=session_id, task_id=task_id, user_id=user_id)
        await self._flush_tracer()
        return result

    async def resume(
        self,
        agent_name: str,
        *,
        run_id: str,
        user_id: str = "default",
        session_id: str | None = None,
        task_id: str | None = None,
        scope_id: str | None = None,
        thread_id: str | None = None,
    ) -> AgentRunResult:
        """从 checkpointer 恢复 run_id 对应的中断运行。

        - 已结束的运行直接返回结果；
        - 提供与原运行一致的 session_id/task_id 才能重新接上结果发布链路；
        - 恢复后仍未成功发布结果时，同样显式标记会话任务失败；
        - 多轮会话场景由宿主层传入会话级 ``thread_id``（=conversation_id）。
        """
        definition = DEFAULT_AGENTS.get(agent_name)
        if definition is None:
            raise KeyError(f"未知 Agent：{agent_name}")
        if (session_id is None) != (task_id is None):
            raise ValueError("session_id 与 task_id 必须同时提供或同时省略")

        runtime = self._runtime_for(definition, session_id, task_id)
        ctx = ToolContext(
            run_id=run_id,
            trace_id=run_id,
            user_id=user_id,
            session_id=session_id,
            task_id=task_id,
            scope_id=scope_id,
        )
        result = await runtime.resume(ctx, thread_id=thread_id)
        if session_id is not None and task_id is not None:
            await self._report_task_failure(result, session_id=session_id, task_id=task_id, user_id=user_id)
        await self._flush_tracer()
        return result
