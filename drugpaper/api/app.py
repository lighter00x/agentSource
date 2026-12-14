"""FastAPI 应用。前缀 `/api/v1`。

安全提示：当前 API **没有鉴权与多租户隔离**；`user_id` 通过 `api.principal` 预留，
后续接入鉴权时替换该依赖即可。只应在本机或受信任的内网中运行。
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI

from drugpaper import __version__
from drugpaper.api import (
    agent_sessions,
    agents,
    blobs,
    conversations,
    documents,
    figure_classifications,
    json_files,
    route_results,
    skills,
    workspaces,
)
from drugpaper.api.errors import install_error_handlers
from drugpaper.services import Services

API_PREFIX = "/api/v1"
logger = logging.getLogger(__name__)

# 探索过程保留期与清理周期（设计文档 §9：7 天清理，结论保留在 messages 主回答）。
EXPLORE_RETENTION_DAYS = 7
EXPLORE_CLEANUP_INTERVAL_S = 24 * 3600.0


async def _explore_cleanup_loop(sv: Services) -> None:
    """周期清理过期探索运行记录；单轮失败仅告警，不中断生命周期。"""
    while True:
        await asyncio.sleep(EXPLORE_CLEANUP_INTERVAL_S)
        try:
            removed = await sv.purge_expired_explorations(max_age_days=EXPLORE_RETENTION_DAYS)
            if removed:
                logger.info("已清理 %s 条超过 %s 天的探索运行记录", removed, EXPLORE_RETENTION_DAYS)
        except Exception:  # noqa: BLE001 - 维护任务失败不崩 lifespan
            logger.warning("探索运行清理失败", exc_info=True)


def create_app(services: Services | None = None) -> FastAPI:
    owns = services is None

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        sv = app.state.services if getattr(app.state, "services", None) else Services.from_settings()
        app.state.services = sv
        if not sv.db.is_postgres:
            await sv.db.create_all()  # 本地 SQLite 免迁移；PostgreSQL 请先 `drugpaper db upgrade`
        await sv.start()
        # 进程重启后把停留在进行中的 assistant 消息标为 cancelled，避免它们永远挂在 in_progress。
        await sv.conversations().mark_stale_turns_cancelled()
        bundle = await sv.skills()
        sv.start_classification_workers()
        stop = asyncio.Event()
        tasks = []
        if sv.settings.skills_watch_enabled:
            tasks.append(asyncio.create_task(bundle.watcher.watch(stop)))
        if sv.settings.redis_url:
            from redis.asyncio import Redis

            bundle.watcher.redis = Redis.from_url(sv.settings.redis_url)
            tasks.append(asyncio.create_task(bundle.watcher.subscribe(stop)))
        # 探索过程 7 天清理（每 24h 一轮）：runs 行 + 子行 + jsonl；结论不受影响。
        tasks.append(asyncio.create_task(_explore_cleanup_loop(sv)))
        try:
            yield
        finally:
            stop.set()
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            if bundle.watcher.redis:
                await bundle.watcher.redis.aclose()
            for worker in sv._figure_workers:
                worker.cancel()
            await asyncio.gather(*sv._figure_workers, return_exceptions=True)
            sv._figure_workers.clear()
            if owns:
                await sv.aclose()

    app = FastAPI(
        title="drugpaper API",
        version=__version__,
        description="通用 Agent 框架：Agent 运行、Skill 能力目录、会话协作与 Blob 存取。当前没有鉴权，只应在受信任网络中运行。",
        lifespan=lifespan,
    )
    if services is not None:
        app.state.services = services
    install_error_handlers(app)
    for r in (
        agents.router,
        blobs.router,
        documents.router,
        skills.router,
        agent_sessions.router,
        json_files.router,
        route_results.router,
        figure_classifications.router,
        workspaces.router,
        conversations.router,
    ):
        app.include_router(r, prefix=API_PREFIX)

    @app.get("/healthz", tags=["meta"])
    async def healthz() -> dict[str, Any]:
        return {"status": "ok", "version": __version__}

    return app


def export_openapi(path: Path | str) -> dict[str, Any]:
    spec = create_app(services=None).openapi()
    Path(path).write_text(json.dumps(spec, ensure_ascii=False, indent=2), encoding="utf-8")
    return spec
