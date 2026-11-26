"""drugpaper 命令行。

drugpaper db upgrade [revision]   # 数据库迁移（DATABASE_URL，默认本地 SQLite）
drugpaper serve [--host 127.0.0.1] [--port 8000]   # 启动 API
"""

from __future__ import annotations

from typing import Annotated

import typer

from drugpaper.agent.checkpoint import is_postgres_url, use_selector_loop_on_windows
from drugpaper.config.settings import get_settings

app = typer.Typer(help="药物论文理解 Agent。", no_args_is_help=True, add_completion=False)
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
    """启动 API（本阶段没有鉴权，只应绑定本机或内网地址）。"""
    import uvicorn

    settings = get_settings()
    if is_postgres_url(settings.database_url):
        use_selector_loop_on_windows()
    uvicorn.run("drugpaper.api.app:create_app", factory=True, host=host, port=port)
