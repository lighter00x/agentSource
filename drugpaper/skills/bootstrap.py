"""共享装配：注册表、Runtime、工具索引和通用材料，供 API / CLI 注入。"""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from drugpaper.capabilities.index import CapabilityIndex
from drugpaper.capabilities.toolset import SkillTool
from drugpaper.domain.ids import parse_ref
from drugpaper.gateway.task_router import RoutedModelClient, TaskRouter
from drugpaper.skills.materials import Materials
from drugpaper.skills.protocol import SkillBudget, SkillContext, ToolCaller
from drugpaper.skills.registry import BUILTIN_ROOT, SkillRegistry
from drugpaper.skills.runtime import SkillRuntime
from drugpaper.skills.watcher import SkillWatcher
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

    async def refresh(self) -> None:
        for skill in await self.registry.list_visible():
            self.tools.replace(SkillTool(skill, self.runtime, self.context_for))
        await self.index.refresh()

    async def context_for(
        self, ctx: ToolContext, target_ref: str, *, include_document_image: bool = True
    ) -> SkillContext:
        """构建通用 Skill 上下文。

        核心框架不感知具体文档 IR、事实表或业务工具；调用方可按需在 `extras`
        与 `materials.target` 中注入领域材料。
        """
        parsed = parse_ref(target_ref)
        document_id = parsed[0] if parsed else target_ref
        revision = parsed[1] if parsed else None
        if ctx.document_id and ctx.document_id != document_id:
            raise PermissionError("不能访问其他文档")
        store = self.services.store_for(ctx.user_id)
        target: dict[str, Any] = {"ref": target_ref, "type": "node" if parsed else "document"}
        node_hash = hashlib.sha256(json.dumps(target, sort_keys=True).encode()).hexdigest()
        return SkillContext(
            ctx.user_id,
            document_id,
            revision,
            target_ref,
            ctx.run_id,
            ctx.trace_id,
            self.models,
            ToolCaller(frozenset(), {}),
            store,
            SkillBudget(0, 120),
            Materials(target=target, images=[], node_hash=node_hash),
            extras={"parent_run_id": ctx.run_id},
        )


async def bootstrap(services: Services) -> SkillServices:
    # 会话协作工具是框架级能力；具体 Agent 仍需通过 toolset/disclosure 显式开放。
    from drugpaper.collaboration.tools import collaboration_tools

    tools = ToolRegistry(collaboration_tools(services.collaboration()))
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
    watcher = SkillWatcher(registry, [(BUILTIN_ROOT, "builtin"), (services.settings.skills_root, "system")])
    bundle = SkillServices(registry, runtime, tools, index, models, services, watcher)
    watcher.on_change = bundle.refresh

    local_root = os.environ.get("DRUGPAPER_WORKBENCH_PACKAGES")
    if local_root:
        from drugpaper.skills.loader import load_package

        for manifest in (Path(local_root) / "drugpaper/skills/builtin").glob("*/manifest.yaml"):
            skill = load_package(manifest.parent, prompts_root=Path(local_root) / "prompts")
            if not skill.ok:
                raise ValueError(f"局部 Skill 校验失败：{skill.name}: {skill.errors}")
            if skill.manifest and skill.manifest.enabled:
                registry.local_packages[skill.name] = skill
        await bundle.refresh()
    else:
        await watcher.reload(publish=False)
    return bundle
