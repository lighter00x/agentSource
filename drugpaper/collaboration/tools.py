"""Model-facing tools for discovering and inspecting session JSON objects."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from drugpaper.collaboration.service import CollaborationError, CollaborationService
from drugpaper.tools.protocol import Tool, ToolContext, ToolResult, tool


class SearchSharedObjectsInput(BaseModel):
    query: str = Field(default="", max_length=500)
    topics: list[str] = Field(default_factory=list, max_length=16)
    schemas: list[str] = Field(default_factory=list, max_length=16)
    required_fields: list[str] = Field(default_factory=list, max_length=20)
    producer_agents: list[str] = Field(default_factory=list, max_length=16)
    kinds: list[str] = Field(default_factory=list, max_length=16)
    limit: int = Field(default=10, ge=1, le=50)


class InspectSharedObjectInput(BaseModel):
    object_id: str
    pointers: list[str] = Field(
        default_factory=lambda: [""],
        max_length=16,
        description="JSON Pointer 列表；空字符串表示根对象。优先只读取需要的字段。",
    )
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=50, ge=1, le=200)


class ReadSharedEventsInput(BaseModel):
    topics: list[str] = Field(default_factory=list, max_length=16)
    limit: int = Field(default=50, ge=1, le=200)
    advance_cursor: bool = True


class PublishSharedObjectInput(BaseModel):
    kind: Literal["finding", "decision", "request", "warning", "plan", "tool_result", "summary"]
    schema_name: str = Field(min_length=1, max_length=128)
    schema_version: str = Field(default="1", min_length=1, max_length=32)
    schema_definition: dict[str, Any]
    payload: dict[str, Any]
    topics: list[str] = Field(default_factory=list, max_length=16)
    audience: Literal["all", "supervisor", "task"] = "all"
    recipient_task_id: str | None = None
    supersedes_id: str | None = None


def collaboration_tools(service: CollaborationService) -> list[Tool]:
    """Create tools bound to an application-scoped collaboration service."""

    @tool(
        "search_shared_objects",
        "搜索本会话其他子智能体已经验证的 JSON 产物目录卡；目录卡只用于发现，不能作为事实证据。",
        timeout_s=20,
        max_output_chars=12000,
    )
    async def search(ctx: ToolContext, args: SearchSharedObjectsInput) -> ToolResult:
        if ctx.session_id is None:
            return ToolResult(ok=False, error="当前运行没有 session_id")
        rows = await service.search_objects(
            session_id=ctx.session_id,
            user_id=ctx.user_id,
            query=args.query,
            topics=args.topics,
            schemas=args.schemas,
            required_fields=args.required_fields,
            producer_agents=args.producer_agents,
            kinds=args.kinds,
            limit=args.limit,
        )
        return ToolResult(
            ok=True,
            data={
                "objects": [row.model_dump(mode="json") for row in rows],
                "notice": "目录卡不是证据；命中后请调用 inspect_shared_object 读取原始 JSON。",
            },
        )

    @tool(
        "inspect_shared_object",
        "按 JSON Pointer 或分页读取会话内已验证的权威 JSON；返回对象 hash，供最终结果记录来源。",
        timeout_s=20,
        max_output_chars=20000,
    )
    async def inspect(ctx: ToolContext, args: InspectSharedObjectInput) -> ToolResult:
        if ctx.session_id is None:
            return ToolResult(ok=False, error="当前运行没有 session_id")
        value = await service.inspect_object(
            session_id=ctx.session_id,
            object_id=args.object_id,
            user_id=ctx.user_id,
            pointers=args.pointers,
            offset=args.offset,
            limit=args.limit,
        )
        return ToolResult(ok=True, data=value.model_dump(mode="json"), refs=[args.object_id])

    @tool(
        "read_shared_events",
        "读取本会话新增的持久化公告。公告只用于发现相关 JSON，不替代原始 JSON。",
        timeout_s=20,
        max_output_chars=12000,
    )
    async def events(ctx: ToolContext, args: ReadSharedEventsInput) -> ToolResult:
        if ctx.session_id is None:
            return ToolResult(ok=False, error="当前运行没有 session_id")
        consumer = ctx.task_id or f"supervisor:{ctx.run_id}"
        rows = await service.read_events(
            session_id=ctx.session_id,
            consumer_id=consumer,
            user_id=ctx.user_id,
            topics=args.topics,
            limit=args.limit,
            advance_cursor=args.advance_cursor,
            supervisor=ctx.task_id is None,
        )
        return ToolResult(ok=True, data={"events": [row.model_dump(mode="json") for row in rows]})

    @tool(
        "publish_shared_object",
        "显式发布经 Schema 校验的中间 JSON 供同会话智能体发现；最终结果不要用此工具提交。",
        timeout_s=20,
        max_output_chars=8000,
        side_effect="write_fact",
    )
    async def publish(ctx: ToolContext, args: PublishSharedObjectInput) -> ToolResult:
        if ctx.session_id is None or ctx.task_id is None:
            return ToolResult(ok=False, error="发布共享对象需要 session_id 和 task_id")
        if args.audience == "task" and not args.recipient_task_id:
            return ToolResult(ok=False, error="audience=task 时必须提供 recipient_task_id")
        try:
            value = await service.publish_object(
                session_id=ctx.session_id,
                producer_task_id=ctx.task_id,
                kind=args.kind,
                schema_name=args.schema_name,
                schema_version=args.schema_version,
                schema=args.schema_definition,
                payload=args.payload,
                user_id=ctx.user_id,
                topics=args.topics,
                audience=args.audience,
                recipient_task_id=args.recipient_task_id,
                supersedes_id=args.supersedes_id,
            )
        except CollaborationError as exc:
            return ToolResult(ok=False, error=str(exc))
        return ToolResult(ok=True, data=value.model_dump(mode="json"), refs=[value.object_id])

    return [search, inspect, events, publish]
