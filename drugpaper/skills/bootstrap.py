"""共享装配：注册表、Runtime、工具索引和通用材料，供 API / CLI 注入。"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from drugpaper.capabilities.index import CapabilityIndex
from drugpaper.capabilities.meta_tools import make_meta_tools
from drugpaper.capabilities.toolset import SkillTool
from drugpaper.domain.ids import new_id
from drugpaper.gateway.affinity import affinity_ids
from drugpaper.gateway.base import ToolCall
from drugpaper.gateway.task_router import RoutedModelClient, TaskRouter
from drugpaper.skills.materials import Materials
from drugpaper.skills.protocol import SkillBudget, SkillContext, ToolCaller, ToolFn
from drugpaper.skills.registry import BUILTIN_ROOT, SkillRegistry
from drugpaper.skills.runtime import SkillRuntime
from drugpaper.skills.watcher import SkillWatcher
from drugpaper.tools.builtin import builtin_tools
from drugpaper.tools.protocol import ToolContext
from drugpaper.tools.registry import ToolRegistry

if TYPE_CHECKING:
    from drugpaper.services import Services


@dataclass
class SkillServices:
    registry: SkillRegistry
    runtime: SkillRuntime
    tools: ToolRegistry
    index: CapabilityIndex
    models: RoutedModelClient
    services: Services
    watcher: SkillWatcher
    _skill_tool_names: set[str] = field(default_factory=set, repr=False)

    async def refresh(self) -> None:
        visible = await self.registry.list_visible()
        next_names = {skill.name for skill in visible}
        for stale in self._skill_tool_names - next_names:
            current = self.tools.get(stale) if stale in self.tools else None
            if current is not None and getattr(current, "is_skill", False):
                self.tools.unregister(stale)
        for skill in visible:
            if skill.name in self.tools and skill.name not in self._skill_tool_names:
                current = self.tools.get(skill.name)
                if not getattr(current, "is_skill", False):
                    raise ValueError(f"Skill 名称与框架 Tool 冲突：{skill.name}")
            self.tools.replace(SkillTool(skill, self.runtime, self.context_for))
        self._skill_tool_names = next_names
        await self.index.refresh()

    def tool_caller_for(self, ctx: ToolContext) -> ToolCaller:
        """Build a manifest-whitelisted caller backed by the framework ToolRegistry.

        The SkillRuntime fills ``allowed`` from ``manifest.tools``.  Implementations
        are provided only for non-Skill tools to avoid recursive Skill invocation.
        """

        impls: dict[str, ToolFn] = {}
        for name in self.tools.names():
            registered = self.tools.get(name)
            if getattr(registered, "is_skill", False):
                continue

            async def invoke_tool(*, _name: str = name, **kwargs: Any) -> Any:
                result = await self.tools.invoke(
                    ctx.model_copy(
                        update={
                            "capability_state": {**ctx.capability_state, "_trusted_skill_tool_call": True}
                        }
                    ),
                    ToolCall(id=new_id("call"), name=_name, arguments=kwargs),
                    allowed={_name},
                    truncate=False,
                )
                if not result.ok:
                    raise RuntimeError(f"Tool {_name} 调用失败：{result.error or 'unknown error'}")
                return result.data

            impls[name] = invoke_tool
        return ToolCaller(frozenset(), impls)

    async def context_for(self, ctx: ToolContext, target_ref: str) -> SkillContext:
        """构建通用 Skill 上下文。

        核心框架不感知具体领域材料；调用方可按需在 `extras` 与
        `materials.target/images` 中注入自己的数据。
        """
        store = self.services.store_for(ctx.user_id)
        model_session, _ = affinity_ids(
            ctx.user_id, "session:" + ctx.session_id if ctx.session_id else "run:" + ctx.run_id, ctx.run_id
        )
        target: dict[str, Any] = {"ref": target_ref, "type": "generic"}
        material_hash = hashlib.sha256(json.dumps(target, sort_keys=True).encode()).hexdigest()
        return SkillContext(
            ctx.user_id,
            ctx.scope_id,
            target_ref,
            ctx.run_id,
            ctx.trace_id,
            self.models,
            self.tool_caller_for(ctx),
            store,
            SkillBudget(0, 120),
            Materials(target=target, images=[], material_hash=material_hash),
            extras={
                "parent_run_id": ctx.run_id,
                "model_session_id": ctx.model_session_id or model_session,
                "tool_schemas": {
                    name: self.tools.get(name).spec.to_schema().model_dump()
                    for name in self.tools.names()
                    if not getattr(self.tools.get(name), "is_skill", False)
                },
            },
        )


async def bootstrap(services: Services) -> SkillServices:
    # 会话协作与内置工具是框架级能力；具体 Agent 仍需通过 toolset/disclosure 显式开放。
    from drugpaper.collaboration.tools import collaboration_tools
    from drugpaper.documents.explorer import explore_document_tool
    from drugpaper.documents.figure_classification.tools import classification_tools
    from drugpaper.documents.tools import document_tools
    from drugpaper.json_files.tools import json_file_tools
    from drugpaper.tools.crop import crop_image_regions_tool
    from drugpaper.tools.images import load_image_tool
    from drugpaper.tools.mineru import MineruTimeouts, mineru_parse_tool
    from drugpaper.tools.mol_detect import molecule_detect_tool
    from drugpaper.tools.mol_recognize import molecule_recognize_tool

    tools = ToolRegistry(
        [
            *builtin_tools(),
            *json_file_tools(services.json_files()),
            *collaboration_tools(services.collaboration()),
            load_image_tool(services.store_for),
            # 图像区域裁剪（纯本地计算）：检测框 → 子图，衔接 detect_molecules 与
            # recognize_molecules 的分子链路。
            crop_image_regions_tool(services.store_for),
            # 宿主业务工具：文档检索 / 看图 / 探索触发，由 Agent 通过 tools / scope_tools
            # 声明开放。explore_document 的 runner 经惰性 provider（方法引用）注入，
            # 执行时再 resolve——绕开「注册工具需要 runner、runner 装配依赖工具」的构造环。
            *document_tools(services.db, services.store_for),
            *classification_tools(services.figure_classification()),
            explore_document_tool(services.db, services.runner),
        ]
    )
    # 远程文档解析是可选的外部依赖：未配置地址时不注册，引用它的 Skill 会显式失败。
    if services.settings.mineru_base_url:
        s = services.settings
        tools.register(
            mineru_parse_tool(
                services.store_for,
                s.mineru_base_url,
                documents_for=services.documents_for,
                timeouts=MineruTimeouts(
                    poll=s.mineru_timeout_s,
                    interval=s.mineru_poll_interval_s,
                    submit=s.mineru_submit_timeout_s,
                    status=s.mineru_status_timeout_s,
                    result=s.mineru_result_timeout_s,
                ),
            )
        )
    # 远程分子检测同为可选外部依赖：未配置地址时不注册，引用它的调用方（Skill / Agent
    # 定义）会显式失败。工具输入是 blob_ref，与 lookup_figure 的返回直接衔接。
    if services.settings.yolo_base_url:
        s = services.settings
        tools.register(
            molecule_detect_tool(
                services.store_for,
                s.yolo_base_url,
                api_key=s.yolo_api_key or None,
                timeout_s=s.yolo_timeout_s,
            )
        )
    # 远程分子识别（E-SMILES / Markush）同为可选外部依赖：未配置地址时不注册。
    # 输入是 blob_ref 列表，与 detect_molecules / lookup_figure 的产物直接衔接。
    if services.settings.molparser_base_url:
        s = services.settings
        tools.register(
            molecule_recognize_tool(
                services.store_for,
                s.molparser_base_url,
                timeout_s=s.molparser_timeout_s,
            )
        )
    from drugpaper.documents.route_extraction.export import ROUTE_ARTIFACT_TYPE, export_route_artifact
    from drugpaper.documents.route_extraction.graph import graph_preparation_tool
    from drugpaper.documents.route_extraction.reading import route_reading_tools
    from drugpaper.documents.route_extraction.tools import (
        assembly_tool,
        image_material_tool,
        material_reader_tool,
        preparation_tool,
        state_tool,
    )
    from drugpaper.documents.route_extraction.visualization import show_route_graph_tool

    tools.register(preparation_tool(services.db, services.json_files(), services.store_for, tools))
    tools.register(show_route_graph_tool(services.db, services.store_for))
    for reading_tool in route_reading_tools(services.db, services.store_for):
        tools.register(reading_tool)
    tools.register(state_tool(services.db, services.json_files()))
    tools.register(graph_preparation_tool(services.store_for, services.json_files()))
    tools.register(material_reader_tool(services.db, services.store_for))
    tools.register(image_material_tool(services.db, tools, services.store_for))
    tools.register(
        assembly_tool(
            BUILTIN_ROOT.parents[2] / "skills/molecule_assemble", services.store_for, services.json_files()
        )
    )
    router = TaskRouter.from_file(services.settings.models_config_path)
    models = RoutedModelClient(router)
    from redis.asyncio import Redis

    from drugpaper.gateway.limiter import EndpointLimiter

    models.limiter = EndpointLimiter(
        Redis.from_url(services.settings.redis_url) if services.settings.redis_url else None,
        services.settings.model_endpoint_concurrency,
    )

    registry = SkillRegistry(
        services.db,
        snapshot_root=Path(services.settings.blob_root).parent / "skill_packages",
        prompts_root=services.settings.prompts_root,
        known_tools=set(tools.names()),
        known_tasks=router.tasks(),
    )
    export_configured = services.uses_s3 or services.settings.documents_root is not None

    async def export_saved_route(event: str, payload: dict[str, Any]) -> None:
        if event != "artifact.updated" or payload["artifact_type"] != ROUTE_ARTIFACT_TYPE:
            return
        user_id: str = payload["user_id"]
        documents = services.document_stores_for(user_id)
        for artifact_id in payload["artifact_ids"]:
            await export_route_artifact(
                services.db, services.store_for, documents, artifact_id, user_id=user_id
            )

    runtime = SkillRuntime(
        registry, services.db, event_sink=export_saved_route if export_configured else None
    )
    index = CapabilityIndex(registry, tools)
    # 元工具面向 agent 循环的渐进式 Skill 披露；注册后由 DisclosureToolset 显式开放。
    for meta in make_meta_tools(index):
        tools.register(meta)
    watcher = SkillWatcher(
        registry,
        [(BUILTIN_ROOT, "builtin"), (services.settings.skills_root, "system")],
        prompts_root=services.settings.prompts_root,
    )
    bundle = SkillServices(registry, runtime, tools, index, models, services, watcher)
    watcher.on_change = bundle.refresh
    await watcher.reload(publish=False)
    return bundle
