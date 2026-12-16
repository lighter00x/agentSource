"""drugpaper 命令行。

drugpaper db upgrade [revision]   # 数据库迁移（DATABASE_URL，默认本地 SQLite）
drugpaper serve [--host 127.0.0.1] [--port 8000]   # 启动 API
drugpaper agents                   # 列出内置 Agent
drugpaper run "问题" [--agent assistant]           # 运行一次端到端 Agent
drugpaper resume RUN_ID [--session-id ... --task-id ...]  # 从检查点恢复中断的运行
"""

from __future__ import annotations

import asyncio
import json
from typing import Annotated

import typer

from drugpaper.agent.checkpoint import is_postgres_url, use_selector_loop_on_windows
from drugpaper.config.settings import get_settings

app = typer.Typer(help="通用 Agent 框架。", no_args_is_help=True, add_completion=False)
db_app = typer.Typer(help="数据库管理。", no_args_is_help=True)
app.add_typer(db_app, name="db")


@app.callback()
def main() -> None:
    """drugpaper 命令行工具。"""


@db_app.command("upgrade")
def db_upgrade(revision: Annotated[str, typer.Argument()] = "head") -> None:
    """运行 Alembic 迁移（DATABASE_URL）。"""
    from drugpaper.persistence.migrate import upgrade

    settings = get_settings()
    upgrade(settings.database_url, revision)
    typer.echo(f"已迁移到 {revision}：{settings.database_url.split('@')[-1]}")


@app.command()
def serve(
    host: Annotated[str, typer.Option()] = "127.0.0.1",
    port: Annotated[int, typer.Option()] = 8000,
) -> None:
    """启动 API（当前没有鉴权，只应绑定本机或内网地址）。"""
    import uvicorn

    settings = get_settings()
    if is_postgres_url(settings.database_url):
        use_selector_loop_on_windows()
    uvicorn.run("drugpaper.api.app:create_app", factory=True, host=host, port=port)


@app.command()
def agents() -> None:
    """列出内置 Agent。"""
    from drugpaper.agent.runner import DEFAULT_AGENTS

    for definition in DEFAULT_AGENTS.values():
        typer.echo(f"{definition.name}\t{definition.description}")


@app.command()
def run(
    input: Annotated[str, typer.Argument(help="本次运行的输入")],
    agent: Annotated[str, typer.Option(help="Agent 名称")] = "assistant",
    run_id: Annotated[str | None, typer.Option(help="指定 run_id（默认自动生成）")] = None,
    session_id: Annotated[str | None, typer.Option(help="加入已有协作 session")] = None,
    task_id: Annotated[str | None, typer.Option(help="协作 session 内的 task")] = None,
    scope_id: Annotated[str | None, typer.Option(help="可选的外部作用域 ID")] = None,
    user_id: Annotated[str, typer.Option(help="用户 ID（多租户预留）")] = "default",
) -> None:
    """运行一次端到端 Agent，并打印结构化结果。"""
    from drugpaper.services import Services

    settings = get_settings()
    if is_postgres_url(settings.database_url):
        use_selector_loop_on_windows()

    async def _run() -> None:
        services = Services.from_settings(settings)
        try:
            await services.start()
            runner = await services.runner()
            result = await runner.run(
                agent,
                input,
                user_id=user_id,
                run_id=run_id,
                session_id=session_id,
                task_id=task_id,
                scope_id=scope_id,
            )
            typer.echo(json.dumps(result.model_dump(mode="json"), ensure_ascii=False, indent=2))
        finally:
            await services.aclose()

    asyncio.run(_run())


@app.command()
def resume(
    run_id: Annotated[str, typer.Argument(help="要恢复的 run_id")],
    session_id: Annotated[str | None, typer.Option(help="原运行的协作 session")] = None,
    task_id: Annotated[str | None, typer.Option(help="原运行的协作 task")] = None,
    user_id: Annotated[str, typer.Option(help="用户 ID（多租户预留）")] = "default",
) -> None:
    """从检查点恢复一次中断的 Agent 运行（Agent 名取自运行记录）。"""
    from sqlalchemy import select

    from drugpaper.persistence.models import RunRow
    from drugpaper.services import Services

    settings = get_settings()
    if is_postgres_url(settings.database_url):
        use_selector_loop_on_windows()

    async def _resume() -> None:
        services = Services.from_settings(settings)
        try:
            await services.start()
            async with services.db.session(user_id) as s:
                row = (
                    (await s.execute(select(RunRow).where(RunRow.id == run_id, RunRow.user_id == user_id)))
                    .scalars()
                    .first()
                )
            if row is None or row.run_type != "agent":
                typer.echo(f"运行不存在或不可恢复：{run_id}", err=True)
                raise typer.Exit(code=1)
            runner = await services.runner()
            result = await runner.resume(
                row.component,
                run_id=run_id,
                user_id=user_id,
                session_id=session_id,
                task_id=task_id,
                scope_id=row.scope_id,
            )
            typer.echo(json.dumps(result.model_dump(mode="json"), ensure_ascii=False, indent=2))
        finally:
            await services.aclose()

    asyncio.run(_resume())


@app.command("classify-figures")
def classify_figures(
    document_id: str,
    request_id: Annotated[str | None, typer.Option(help="幂等请求ID")] = None,
    job_id: Annotated[str | None, typer.Option(help="恢复已有作业")] = None,
    force: Annotated[bool, typer.Option(help="强制重新分类并保留历史")] = False,
    user_id: str = "default",
) -> None:
    """分类文档全部合并图表，或恢复数据库中的中断作业。"""
    from drugpaper.documents.figure_classification.schemas import CreateJob, ListClassifications
    from drugpaper.documents.figure_classification.service import TERMINAL
    from drugpaper.domain.ids import new_id
    from drugpaper.services import Services

    async def execute() -> None:
        services = Services.from_settings()
        try:
            svc = services.figure_classification()
            rid = request_id or new_id("classify")
            job = (
                await svc.resume(user_id, document_id, job_id, rid)
                if job_id
                else await svc.create(user_id, document_id, CreateJob(request_id=rid, force=force))
            )
            while job["status"] not in TERMINAL:
                await svc.process_one(user=user_id, doc=document_id, job_id=job["job_id"])
                job = await svc.job(user_id, document_id, job["job_id"])
                if job["status"] not in TERMINAL:
                    await asyncio.sleep(0.1)
            typer.echo(
                json.dumps(
                    await svc.listing(
                        user_id, document_id, ListClassifications(job_id=job["job_id"], limit=20)
                    ),
                    ensure_ascii=False,
                    indent=2,
                )
            )
            if job["status"] != "completed":
                raise typer.Exit(code=1)
        finally:
            await services.aclose()

    asyncio.run(execute())


@app.command("export-route-results")
def export_route_results(
    document_id: Annotated[str | None, typer.Option(help="只补写指定 PDF")] = None,
    user_id: Annotated[str, typer.Option(help="PDF 和产物所属用户")] = "default",
) -> None:
    """将已保存的流程图产物补写到 PDF 的 figure_results 目录。"""
    _export_figure_results(document_id, user_id, routes_only=True)


@app.command("export-figure-results")
def export_figure_results(
    document_id: Annotated[str | None, typer.Option(help="只补写指定 PDF")] = None,
    user_id: Annotated[str, typer.Option(help="PDF 和产物所属用户")] = "default",
) -> None:
    """将已保存的表格和流程图产物补写到配置的文档存储。"""
    _export_figure_results(document_id, user_id)


def _export_figure_results(document_id: str | None, user_id: str, *, routes_only: bool = False) -> None:
    from sqlalchemy import select

    from drugpaper.documents.figure_classification.schemas import ClassificationError
    from drugpaper.documents.route_extraction.export import ROUTE_ARTIFACT_TYPE, export_route_artifact
    from drugpaper.documents.route_extraction.results import RouteResultError
    from drugpaper.documents.sar_table_results import SAR_ARTIFACT_TYPE, export_sar_table_artifact
    from drugpaper.persistence.models import ArtifactRow
    from drugpaper.services import Services

    settings = get_settings()
    if settings.documents_root is None and not settings.s3_endpoint_url:
        raise typer.BadParameter("请先配置 DOCUMENTS_ROOT 或 S3_ENDPOINT_URL")
    if is_postgres_url(settings.database_url):
        use_selector_loop_on_windows()
    types = (ROUTE_ARTIFACT_TYPE,) if routes_only else (ROUTE_ARTIFACT_TYPE, SAR_ARTIFACT_TYPE)

    async def execute() -> None:
        services = Services.from_settings(settings)
        try:
            documents = services.document_stores_for(user_id)
            stmt = (
                select(ArtifactRow.id, ArtifactRow.artifact_type)
                .where(ArtifactRow.user_id == user_id, ArtifactRow.artifact_type.in_(types))
                .order_by(ArtifactRow.id)
            )
            if document_id is not None:
                stmt = stmt.where(ArtifactRow.scope_id == document_id)
            async with services.db.session(user_id) as sql:
                artifacts = (await sql.execute(stmt)).all()
            failed = 0
            for artifact_id, artifact_type in artifacts:
                try:
                    if artifact_type == SAR_ARTIFACT_TYPE:
                        paths = await export_sar_table_artifact(
                            services.db, documents, artifact_id, user_id=user_id
                        )
                    else:
                        paths = await export_route_artifact(
                            services.db, services.store_for, documents, artifact_id, user_id=user_id
                        )
                except (ClassificationError, RouteResultError, OSError) as exc:
                    failed += 1
                    typer.echo(f"{artifact_id}  补写失败  {exc}", err=True)
                else:
                    for path in paths:
                        typer.echo(path)
            typer.echo(f"已补写 {len(artifacts) - failed} 份，失败 {failed} 份")
            if failed:
                raise typer.Exit(code=1)
        finally:
            await services.aclose()

    asyncio.run(execute())
