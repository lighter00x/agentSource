"""Agent-facing graph presentation descriptor, backed by a persisted artifact."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from typing import TYPE_CHECKING
from urllib.parse import quote

from pydantic import Field

from drugpaper.documents.route_extraction.contracts import Strict
from drugpaper.documents.route_extraction.results import RouteResultError, read_route_artifact
from drugpaper.persistence.db import Database
from drugpaper.storage.base import BlobStore
from drugpaper.tools.protocol import Tool, ToolContext, ToolResult, tool

if TYPE_CHECKING:
    from drugpaper.agent.runner import AgentDefinition


def with_route_graph(definition: AgentDefinition, *, scoped: bool = False) -> AgentDefinition:
    """The host adds presentation to selected agents without changing runtime defaults."""
    prompt = definition.system_prompt + (
        "用户要求可视化已完成流程时，使用真实artifact_id调用show_route_graph，"
        "将工具返回url作为Markdown链接给用户，不自行重建图数据，不重新解析已有产物。"
    )
    names = list(
        dict.fromkeys([*(definition.scope_tools if scoped else definition.tools), "show_route_graph"])
    )
    if scoped:
        prompt += (
            "选图上下文的分子参考不包含完整流程。用户询问步骤、条件或通式成员关系时，"
            "通过explore_document交接图表锚点及问题，探索Agent会按需读取已有最终解析并针对缺口查阅全文。"
            "不要仅凭分子列表推断流程或自行生成SMILES。"
        )
        return replace(definition, system_prompt=prompt, scope_tools=names)
    return replace(definition, system_prompt=prompt, tools=names)


class ShowRouteGraphInput(Strict):
    artifact_id: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")


def show_route_graph_tool(db: Database, blobs_for: Callable[[str], BlobStore]) -> Tool:
    @tool(
        "show_route_graph",
        "按已保存的artifact_id打开流程节点图，不调用模型、不重新解析、不改写JSON。"
        "仅支持完成的single_route_extraction 2.0 inline_smiles产物；返回固定产物的url及版本/hash。"
        "将url作为Markdown链接提供给用户。未知、未完成、过期或越权产物明确失败，不能换用另一产物。",
        side_effect="read",
        timeout_s=30,
        max_output_chars=4000,
    )
    async def show(ctx: ToolContext, args: ShowRouteGraphInput) -> ToolResult:
        try:
            page = await read_route_artifact(
                db,
                blobs_for,
                user_id=ctx.user_id,
                artifact_id=args.artifact_id,
                scope_id=ctx.scope_id,
                session_id=ctx.session_id,
            )
        except RouteResultError as exc:
            return ToolResult(ok=False, error=f"{exc.code}: {exc}")
        if page["status"] != "ready":
            return ToolResult(ok=False, error=f"ROUTE_NOT_READY: {page['status']}")
        payload = page["result"]
        route = payload["route"]
        return ToolResult(
            ok=True,
            data={
                "artifact_id": args.artifact_id,
                "url": f"/graphs/routes/{quote(args.artifact_id, safe='')}",
                "renderer": "route_graph_v1",
                "schema_version": payload["schema_version"],
                "payload_sha256": page["payload_sha256"],
                "source": page["source"],
                "working_file": {"version": payload["file_version"], "sha256": payload["file_sha256"]},
                "historical": page.get("historical", False),
                "node_count": len(route["nodes"]),
                "step_count": len(route["steps"]),
                "member_count": sum(len(n.get("groups", [])) for n in route["nodes"].values()),
            },
            refs=[args.artifact_id],
        )

    return show
