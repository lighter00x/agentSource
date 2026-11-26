"""进程级依赖装配：数据库、Blob、模型、追踪、检查点与 AgentRunner。CLI、API 共用。"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from drugpaper.agent.runner import AgentRunner
    from drugpaper.collaboration.service import CollaborationService
    from drugpaper.skills.bootstrap import SkillServices

from drugpaper.config.settings import Settings, get_settings
from drugpaper.persistence.db import Database
from drugpaper.storage.localfs import LocalFsBlobStore


@dataclass
class Services:
    settings: Settings
    db: Database
    store: LocalFsBlobStore
    _skills: SkillServices | None = field(default=None, repr=False)
    _collaboration: CollaborationService | None = field(default=None, repr=False)
    _runner: AgentRunner | None = field(default=None, repr=False)
    _skills_lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False)
    _started: bool = field(default=False, repr=False)
    _tracer: Any = field(default=None, repr=False)
    _checkpointer: Any = field(default=None, repr=False)
    _checkpointer_cm: Any = field(default=None, repr=False)
    # 测试或宿主可注入自定义 ModelClient；默认使用 bootstrap 的任务路由客户端。
    model_override: Any = field(default=None, repr=False)

    def store_for(self, user_id: str) -> LocalFsBlobStore:
        if self.store.user_id == user_id:
            return self.store
        return LocalFsBlobStore(self.settings.blob_root, user_id=user_id)

    async def start(self) -> None:
        """打开检查点与追踪；可重复调用。"""
        if self._started:
            return
        from drugpaper.agent.checkpoint import open_checkpointer
        from drugpaper.tracing.db import DbTracer
        from drugpaper.tracing.jsonl import JsonlTracer

        jsonl = JsonlTracer(self.settings.runs_dir) if self.settings.trace_jsonl else None
        self._tracer = DbTracer(self.db, jsonl=jsonl)
        self._checkpointer_cm = open_checkpointer(self.settings.database_url)
        self._checkpointer = await self._checkpointer_cm.__aenter__()
        self._started = True

    async def skills(self) -> SkillServices:
        async with self._skills_lock:
            if self._skills is None:
                from drugpaper.skills.bootstrap import bootstrap

                self._skills = await bootstrap(self)
        return self._skills

    def collaboration(self) -> CollaborationService:
        if self._collaboration is None:
            from drugpaper.collaboration.service import CollaborationService

            self._collaboration = CollaborationService(self.db)
        return self._collaboration

    async def runner(self) -> AgentRunner:
        if self._runner is None:
            if not self._started:
                await self.start()
            from drugpaper.agent.runner import AgentRunner

            bundle = await self.skills()
            self._runner = AgentRunner(
                self,
                bundle,
                tracer=self._tracer,
                checkpointer=self._checkpointer,
                model=self.model_override,
            )
        return self._runner

    @classmethod
    def from_settings(cls, settings: Settings | None = None, *, user_id: str = "default") -> Services:
        s = settings or get_settings()
        return cls(
            settings=s,
            db=Database(s.database_url),
            store=LocalFsBlobStore(s.blob_root, user_id=user_id),
        )

    async def aclose(self) -> None:
        self._runner = None
        if self._tracer is not None:
            await self._tracer.aclose()
            self._tracer = None
        if self._checkpointer_cm is not None:
            await self._checkpointer_cm.__aexit__(None, None, None)
            self._checkpointer_cm = None
            self._checkpointer = None
        if self._skills is not None:
            await self._skills.models.aclose()
            self._skills = None
        self._started = False
        await self.db.dispose()
