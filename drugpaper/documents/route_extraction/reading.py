"""Bounded discovery and authoritative reads of saved route artifacts for document agents."""

from __future__ import annotations

import asyncio
from collections.abc import Callable

from pydantic import Field, field_validator

from drugpaper.documents.route_extraction.contracts import Strict
from drugpaper.documents.route_extraction.results import (
    RouteResultError,
    read_route_artifact,
    read_route_result,
)
from drugpaper.json_files.patch import JsonFileError, resolve, tokens
from drugpaper.json_files.service import fragment
from drugpaper.persistence.db import Database
from drugpaper.storage.base import BlobStore
from drugpaper.tools.protocol import Tool, ToolContext, ToolResult, tool


class LookupRouteResult(Strict):
    block_ref: str = Field(pattern=r"^blk:\d+:\d+$", max_length=100)


class InspectRouteResult(Strict):
    artifact_id: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    pointer: str = Field(default="/route", max_length=2048)
    offset: int = Field(default=0, ge=0, strict=True)
    limit: int = Field(default=10, ge=1, le=20, strict=True)

    @field_validator("pointer")
    @classmethod
    def valid_pointer(cls, value: str) -> str:
        tokens(value)
        return value


def route_reading_tools(db: Database, blobs_for: Callable[[str], BlobStore]) -> list[Tool]:
    @tool(
        "lookup_route_result",
        "按当前文档blk:p:i查找该图已保存的最新流程解析，只返回状态和产物目录卡。"
        "目录卡不能作为结论证据；ready后用inspect_route_result按artifact_id和JSON Pointer读取权威JSON。"
        "没有选图位置时先用inspect_layout_block/list_figures定位。只读，不调用模型或重新解析。",
        side_effect="read",
        max_output_chars=4000,
    )
    async def lookup(ctx: ToolContext, args: LookupRouteResult) -> ToolResult:
        if not ctx.scope_id:
            return ToolResult(ok=False, error="NO_DOCUMENT: 当前会话未绑定文档")
        try:
            page = await read_route_result(
                db,
                blobs_for,
                user_id=ctx.user_id,
                document_id=ctx.scope_id,
                block_ref=args.block_ref,
                session_id=ctx.session_id,
            )
        except RouteResultError as exc:
            return ToolResult(ok=False, error=f"{exc.code}: {exc}")
        payload = page.pop("result", None)
        if payload is not None:
            route = payload["route"]
            page.update(
                step_count=len(route["steps"]),
                node_count=len(route["nodes"]),
                member_count=sum(len(n.get("groups", [])) for n in route["nodes"].values()),
                schema_version=payload["schema_version"],
            )
        return ToolResult(ok=True, data=page, refs=[page["artifact_id"]] if page.get("artifact_id") else [])

    @tool(
        "inspect_route_result",
        "按artifact_id读取已完成流程解析的权威JSON片段，默认pointer=/route。"
        "用/route/nodes、/route/steps及实际节点/成员路径逐层读取。value_omitted表示只有目录，"
        "不可把目录当事实；有has_more时用next_offset继续。返回固定版本、来源、hash和JSON Pointer供引用。"
        "节点ID不等于分子index；SMILES只复用保存值，不自行生成。仅当前文档，越权/过期/未完成明确失败。",
        side_effect="read",
        max_output_chars=12000,
    )
    async def inspect(ctx: ToolContext, args: InspectRouteResult) -> ToolResult:
        if not ctx.scope_id:
            return ToolResult(ok=False, error="NO_DOCUMENT: 当前会话未绑定文档")
        try:
            page = await read_route_artifact(
                db,
                blobs_for,
                user_id=ctx.user_id,
                artifact_id=args.artifact_id,
                scope_id=ctx.scope_id,
                session_id=ctx.session_id,
            )
            if page["status"] != "ready":
                return ToolResult(ok=False, error=f"ROUTE_NOT_READY: {page['status']}")
            payload = page["result"]
            view = await asyncio.to_thread(fragment, resolve(payload, args.pointer), args.offset, args.limit)
            return ToolResult(
                ok=True,
                data={
                    "source_object_id": args.artifact_id,
                    "source_pointer": args.pointer,
                    "source_payload_sha256": page["payload_sha256"],
                    "source": page["source"],
                    "file_version": payload["file_version"],
                    "file_sha256": payload["file_sha256"],
                    "historical": page.get("historical", False),
                    "chemical_content_reviewed": payload.get("chemical_content_reviewed", False),
                    **view,
                },
                refs=[args.artifact_id],
            )
        except (RouteResultError, JsonFileError) as exc:
            return ToolResult(ok=False, error=f"{exc.code}: {exc}")

    return [lookup, inspect]
