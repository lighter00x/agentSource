"""进程级依赖装配：数据库、Blob、模型、追踪、检查点与 AgentRunner。CLI、API 共用。"""

from __future__ import annotations

import asyncio
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sqlalchemy import delete, select

if TYPE_CHECKING:
    from drugpaper.agent.runner import AgentRunner
    from drugpaper.collaboration.service import CollaborationService
    from drugpaper.conversations.service import ConversationService
    from drugpaper.documents.figure_classification.service import FigureClassificationService
    from drugpaper.documents.molecular import MolecularService
    from drugpaper.documents.service import DocumentService
    from drugpaper.json_files.service import JsonFileService
    from drugpaper.skills.bootstrap import SkillServices
    from drugpaper.tools.registry import ToolRegistry

from drugpaper.config.settings import Settings, get_settings
from drugpaper.persistence.db import Database
from drugpaper.persistence.models import RunRow
from drugpaper.storage.base import BlobStore
from drugpaper.storage.documents import DocumentStore, LocalDocumentStore, S3DocumentStore, TeeDocumentStore
from drugpaper.storage.localfs import LocalFsBlobStore


@dataclass
class RunningTurn:
    """进程内进行中的会话回复（供 cancel 端点定位运行任务）。多实例部署需换共享注册表。"""

    task: asyncio.Task[Any]
    user_id: str
    assistant_message_id: str


@dataclass
class Services:
    settings: Settings
    db: Database
    store: BlobStore
    _skills: SkillServices | None = field(default=None, repr=False)
    _collaboration: CollaborationService | None = field(default=None, repr=False)
    _json_files: JsonFileService | None = field(default=None, repr=False)
    _documents: DocumentService | None = field(default=None, repr=False)
    _figure_classification: FigureClassificationService | None = field(default=None, repr=False)
    _figure_workers: list[asyncio.Task[None]] = field(default_factory=list, repr=False)
    _molecular: MolecularService | None = field(default=None, repr=False)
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
    # 进程内进行中的会话回复：conversation_id -> RunningTurn（cancel 端点用）
    conversation_runs: dict[str, RunningTurn] = field(default_factory=dict, repr=False)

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

    def document_stores_for(self, user_id: str) -> tuple[DocumentStore, ...]:
        """Return each configured document directory destination."""
        targets: list[DocumentStore] = []
        if self.uses_s3:
            targets.append(S3DocumentStore(self._s3(), self.settings.s3_bucket, user_id))
        if self.settings.documents_root is not None:
            targets.append(LocalDocumentStore(Path(self.settings.documents_root), user_id))
        return tuple(targets)

    def documents_for(self, user_id: str) -> DocumentStore | None:
        """目录视图：有 S3 就写 MinIO；同时配了 documents_root 则本地也落一份。"""
        targets = self.document_stores_for(user_id)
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

            self._documents = DocumentService(
                self.db,
                self.store_for,
                _tools,
                self.documents_for,
                on_parsed=self._on_document_parsed,
            )
        return self._documents

    def molecular(self) -> MolecularService:
        """分子流水线：检测 → 裁剪 → 识别 → 树状 JSON（解析成功后自动触发）。"""
        if self._molecular is None:
            from drugpaper.documents.molecular import MolecularService

            self._molecular = MolecularService(
                self.db, self.store_for, self.settings, documents_for=self.documents_for
            )
        return self._molecular

    def figure_classification(self) -> FigureClassificationService:
        if self._figure_classification is None:
            from drugpaper.documents.figure_classification.schemas import ClassificationError
            from drugpaper.documents.figure_classification.service import FigureClassificationService

            async def models() -> tuple[Any, dict[str, Any]]:
                if self.model_override is not None:
                    return self.model_override, {"override": type(self.model_override).__qualname__}
                bundle = await self.skills()
                router = bundle.models.router
                if not router.has_task("figure_classification"):
                    raise ClassificationError(
                        "CLASSIFIER_UNCONFIGURED", "figure_classification model task missing", 503
                    )
                return bundle.models, router.public_config("figure_classification")

            self._figure_classification = FigureClassificationService(
                self.db,
                self.store_for,
                models,
                revision=self.settings.figure_classification_revision,
                timeout_s=self.settings.figure_classification_timeout_s,
            )
        return self._figure_classification

    def start_classification_workers(self) -> None:
        if not self._figure_workers:
            from drugpaper.documents.figure_classification.worker import work

            self._figure_workers = [
                asyncio.create_task(work(self.figure_classification()))
                for _ in range(self.settings.figure_classification_concurrency)
            ]

    async def _on_document_parsed(self, document_id: str, user_id: str) -> None:
        # Independent postprocessors: classification failure cannot suppress molecular processing.
        if self.settings.figure_classification_auto:
            import logging

            from drugpaper.documents.figure_classification.schemas import CreateJob
            from drugpaper.domain.ids import new_id

            try:
                row = await self.figure_classification().document(user_id, document_id)
                await self.figure_classification().create(
                    user_id, document_id, CreateJob(request_id=f"auto-{row.parse_generation}")
                )
            except Exception as exc:
                logging.getLogger(__name__).exception("automatic figure classification could not start")
                async with self.db.session(user_id) as s:
                    s.add(
                        RunRow(
                            id=new_id("fauto"),
                            user_id=user_id,
                            scope_id=document_id,
                            run_type="event",
                            component="figure_classification",
                            status="failed",
                            error={"message": str(exc)[:1000]},
                            ended_at=datetime.now(UTC),
                        )
                    )
        await self.molecular().trigger(document_id, user_id=user_id)

    async def _delete_thread(self, thread_id: str) -> None:
        if self._checkpointer is None:
            await self.start()
        await self._checkpointer.adelete_thread(thread_id)

    async def purge_expired_explorations(self, *, max_age_days: int = 7) -> int:
        """删除超过保留期的探索运行记录（explorer 行 + 其子行）与对应 jsonl 文件。

        - 维护性全用户操作（同 ``mark_stale_turns_cancelled``），当前无 RLS 限制；
        - ``ended_at`` 为空（运行中 / 崩溃悬挂）不清理，7 天清理兜底；
        - 非 explorer 的 runs 行不动；结论不受影响（最终回答与引用在 messages / blob，
          ref 均不指向子 run）。
        返回删除的探索条数（0 表示本轮无事可做）。
        """
        cutoff = datetime.now(UTC) - timedelta(days=max_age_days)
        async with self.db.session() as s:
            rows = (
                (
                    await s.execute(
                        select(RunRow).where(
                            RunRow.component == "explorer",
                            RunRow.ended_at.is_not(None),
                            RunRow.ended_at < cutoff,
                        )
                    )
                )
                .scalars()
                .all()
            )
            ids = [r.id for r in rows]
            if not ids:
                return 0
            # 子行（model_call / tool / validation / event 挂在 explorer 行上）一并删除，
            # 避免父行删除后残留孤儿。
            await s.execute(delete(RunRow).where(RunRow.parent_run_id.in_(ids)))
            await s.execute(delete(RunRow).where(RunRow.id.in_(ids)))
        runs_dir = Path(self.settings.runs_dir)
        for run_id in ids:
            with suppress(FileNotFoundError):
                (runs_dir / f"{run_id}.jsonl").unlink()
        return len(ids)

    async def purge_conversation_thread(self, conversation_id: str) -> None:
        """取消一轮回复后清空该会话的 LangGraph checkpoint。

        checkpoint 里的 pending 节点若保留，下一轮 run() 会从断点续跑旧流程：
        新输入经 operator.add 追加到悬空的 tool-call 之后，违反消息成对协议。
        取消即丢弃该会话的 Agent 内部上下文（含此前轮次）；展示历史在 messages 表不受影响，
        下一轮从全新上下文开始积累。
        """
        with suppress(Exception):
            await self._delete_thread(conversation_id)

    async def _delete_document(self, document_id: str, *, user_id: str) -> int:
        return await self.documents().delete(document_id, user_id=user_id)

    def json_files(self) -> JsonFileService:
        if self._json_files is None:
            from drugpaper.json_files.patch import JsonLimits
            from drugpaper.json_files.service import JsonFileService

            s = self.settings
            self._json_files = JsonFileService(
                self.db,
                self.store_for,
                JsonLimits(
                    max_bytes=s.json_file_max_bytes,
                    max_patch_bytes=s.json_patch_max_bytes,
                    max_operations=s.json_patch_max_operations,
                    max_depth=s.json_file_max_depth,
                    max_changed_bytes=s.json_patch_max_changed_bytes,
                ),
            )
        return self._json_files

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
            from drugpaper.agent.runner import DEFAULT_AGENTS, AgentRunner
            from drugpaper.documents.explorer import explorer_definition
            from drugpaper.documents.figure_classification import classifier_definition
            from drugpaper.documents.route_extraction.tools import extractor_definition
            from drugpaper.documents.route_extraction.visualization import with_route_graph

            bundle = await self.skills()
            # explorer 子 agent 定义由宿主层（documents）注入合并：框架层不 import 业务
            # 模块，依赖方向保持 documents → agent（AGENTS.md §3）。
            self._runner = AgentRunner(
                self,
                bundle,
                tracer=self._tracer,
                checkpointer=self._checkpointer,
                model=self.model_override,
                agents={
                    "assistant": with_route_graph(DEFAULT_AGENTS["assistant"]),
                    "doc_qa": with_route_graph(DEFAULT_AGENTS["doc_qa"], scoped=True),
                    "explorer": explorer_definition(),
                    "figure_classifier": classifier_definition(),
                    "route_extractor": extractor_definition(),
                },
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
        for worker in self._figure_workers:
            worker.cancel()
        if self._figure_workers:
            await asyncio.gather(*self._figure_workers, return_exceptions=True)
        self._figure_workers.clear()
        if self._molecular is not None:
            await self._molecular.wait_idle()
            self._molecular = None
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
