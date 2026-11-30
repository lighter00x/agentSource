"""进程级依赖装配：数据库、Blob、模型、追踪、检查点与 AgentRunner。CLI、API 共用。"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from drugpaper.agent.runner import AgentRunner
    from drugpaper.collaboration.service import CollaborationService
    from drugpaper.conversations.service import ConversationService
    from drugpaper.documents.service import DocumentService
    from drugpaper.skills.bootstrap import SkillServices
    from drugpaper.tools.registry import ToolRegistry

from drugpaper.config.settings import Settings, get_settings
from drugpaper.persistence.db import Database
from drugpaper.storage.base import BlobStore
from drugpaper.storage.documents import DocumentStore, LocalDocumentStore, S3DocumentStore, TeeDocumentStore
from drugpaper.storage.localfs import LocalFsBlobStore


@dataclass
class Services:
    settings: Settings
    db: Database
    store: BlobStore
    _skills: SkillServices | None = field(default=None, repr=False)
    _collaboration: CollaborationService | None = field(default=None, repr=False)
    _documents: DocumentService | None = field(default=None, repr=False)
    _conversations: ConversationService | None = field(default=None, repr=False)
    _runner: AgentRunner | None = field(default=None, repr=False)
    _skills_lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False)
    _started: bool = field(default=False, repr=False)
    _tracer: Any = field(default=None, repr=False)
    _checkpointer: Any = field(default=None, repr=False)
    _checkpointer_cm: Any = field(default=None, repr=False)
    _s3_client: Any = field(default=None, repr=False)
    # 测试或宿主可注入自定义 ModelClient；默认使用 bootstrap 的任务路由客户端。
    model_override: Any = field(default=None, repr=False)

    @property
    def uses_s3(self) -> bool:
        return bool(self.settings.s3_endpoint_url)

    def _s3(self) -> Any:
        """懒加载共享的 MinIO 客户端；同步构建，不发网络请求。"""
        if self._s3_client is None:
            from drugpaper.storage.s3 import make_client

            s = self.settings
            self._s3_client = make_client(
                endpoint_url=s.s3_endpoint_url,
                access_key_id=s.s3_access_key_id,
                secret_access_key=s.s3_secret_access_key,
                region=s.s3_region,
            )
        return self._s3_client

    def store_for(self, user_id: str) -> BlobStore:
        if self.uses_s3:
            from drugpaper.storage.s3 import S3BlobStore

            return S3BlobStore(self._s3(), self.settings.s3_bucket, user_id)
        base = self.store if isinstance(self.store, LocalFsBlobStore) else None
        if base is not None and base.user_id == user_id:
            return base
        return LocalFsBlobStore(self.settings.blob_root, user_id=user_id)

    def documents_for(self, user_id: str) -> DocumentStore | None:
        """目录视图：有 S3 就写 MinIO；同时配了 documents_root 则本地也落一份（双写）。

        MinIO 是后端存储，本地目录是给人看的视图；两者都没有时返回 None。
        """
        targets: list[DocumentStore] = []
        if self.uses_s3:
            targets.append(S3DocumentStore(self._s3(), self.settings.s3_bucket, user_id))
        if self.settings.documents_root is not None:
            targets.append(LocalDocumentStore(Path(self.settings.documents_root), user_id))
        if not targets:
            return None
        return targets[0] if len(targets) == 1 else TeeDocumentStore(*targets)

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

    def documents(self) -> DocumentService:
        if self._documents is None:
            from drugpaper.documents.service import DocumentService

            async def _tools() -> ToolRegistry:
                return (await self.skills()).tools

            self._documents = DocumentService(self.db, self.store_for, _tools, self.documents_for)
        return self._documents

    async def _delete_thread(self, thread_id: str) -> None:
        if self._checkpointer is None:
            await self.start()
        await self._checkpointer.adelete_thread(thread_id)

    async def _delete_document(self, document_id: str, *, user_id: str) -> int:
        return await self.documents().delete(document_id, user_id=user_id)

    def conversations(self) -> ConversationService:
        if self._conversations is None:
            from drugpaper.conversations.service import ConversationService

            self._conversations = ConversationService(
                self.db,
                delete_thread=self._delete_thread,
                delete_document=self._delete_document,
            )
        return self._conversations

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
        # 默认用户的 store 跟随配置：S3 优先，否则本地文件系统。store_for() 会按 user_id 派生。
        store: BlobStore
        if s.s3_endpoint_url:
            from drugpaper.storage.s3 import S3BlobStore, make_client

            store = S3BlobStore(
                make_client(
                    endpoint_url=s.s3_endpoint_url,
                    access_key_id=s.s3_access_key_id,
                    secret_access_key=s.s3_secret_access_key,
                    region=s.s3_region,
                ),
                s.s3_bucket,
                user_id,
            )
        else:
            store = LocalFsBlobStore(s.blob_root, user_id=user_id)
        return cls(settings=s, db=Database(s.database_url), store=store)

    async def aclose(self) -> None:
        self._runner = None
        if self._documents is not None:
            await self._documents.wait_idle()
            self._documents = None
        self._conversations = None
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
