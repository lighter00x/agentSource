"""框架内置工具：最小、无业务语义，用于验证工具调用闭环。"""

from __future__ import annotations

from datetime import UTC, datetime

from pydantic import BaseModel, Field

from drugpaper.tools.protocol import Tool, ToolContext, tool


class EchoIn(BaseModel):
    text: str = Field(description="要原样返回的文本")


class NowIn(BaseModel):
    pass


@tool("echo", "原样返回输入文本；用于验证工具调用链路。", timeout_s=5, max_output_chars=4000)
async def echo(ctx: ToolContext, args: EchoIn) -> dict[str, str]:
    return {"text": args.text}


@tool("now", "返回当前 UTC 时间（ISO 8601）。", timeout_s=5, max_output_chars=200)
async def now(ctx: ToolContext, args: NowIn) -> dict[str, str]:
    return {"utc": datetime.now(UTC).isoformat(timespec="seconds")}


def builtin_tools() -> list[Tool]:
    return [echo, now]
