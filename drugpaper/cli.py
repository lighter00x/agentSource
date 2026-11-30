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
