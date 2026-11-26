"""共享装配：注册表、Runtime、工具索引和通用材料，供 API / CLI 注入。"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from drugpaper.capabilities.index import CapabilityIndex
from drugpaper.capabilities.meta_tools import make_meta_tools
from drugpaper.capabilities.toolset import DisclosureToolset, SkillTool
from drugpaper.gateway.task_router import RoutedModelClient, TaskRouter
from drugpaper.skills.materials import Materials
from drugpaper.skills.protocol import SkillBudget, SkillContext, ToolCaller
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
    default_toolset: DisclosureToolset

    async def refresh(self) -> None:
        for skill in await self.registry.list_visible():
            self.tools.replace(SkillTool(skill, self.runtime, self.context_for))
        await self.index.refresh()

    async def context_for(self, ctx: ToolContext, target_ref: str) -> SkillContext:
        """构建通用 Skill 上下文。

        核心框架不感知具体领域材料；调用方可按需在 `extras` 与
        `materials.target/images` 中注入自己的数据。
        """
        store = self.services.store_for(ctx.user_id)
        target: dict[str, Any] = {"ref": target_ref, "type": "generic"}
        material_hash = hashlib.sha256(json.dumps(target, sort_keys=True).encode()).hexdigest()
        return SkillContext(
            ctx.user_id,
            ctx.scope_id,
            target_ref,
            ctx.run_id,
            ctx.trace_id,
            self.models,
            ToolCaller(frozenset(), {}),
            store,
            SkillBudget(0, 120),
            Materials(target=target, images=[], material_hash=material_hash),
            extras={"parent_run_id": ctx.run_id},
        )


async def bootstrap(services: Services) -> SkillServices:
    # 会话协作与内置工具是框架级能力；具体 Agent 仍需通过 toolset/disclosure 显式开放。
    from drugpaper.collaboration.tools import collaboration_tools

    tools = ToolRegistry([*builtin_tools(), *collaboration_tools(services.collaboration())])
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
        known_tools=set(tools.names()),
        known_tasks=router.tasks(),
    )
    runtime = SkillRuntime(registry, services.db)
    index = CapabilityIndex(registry, tools)
    default_toolset = DisclosureToolset(tools, [], index)
    # 元工具只在工具集需要渐进式披露时使用；注册后具体 Agent 可按需开放。
    for meta in make_meta_tools(index, default_toolset):
        tools.register(meta)
    watcher = SkillWatcher(registry, [(BUILTIN_ROOT, "builtin"), (services.settings.skills_root, "system")])
    bundle = SkillServices(registry, runtime, tools, index, models, services, watcher, default_toolset)
    watcher.on_change = bundle.refresh
    await watcher.reload(publish=False)
    return bundle
