from __future__ import annotations

import asyncio
from typing import Any

from drugpaper.documents.figure_classification.schemas import (
    ClassificationError,
    ClassifyFigure,
    CreateJob,
    InspectClassification,
    ListClassifications,
)
from drugpaper.documents.figure_classification.service import TERMINAL, FigureClassificationService
from drugpaper.tools.protocol import Tool, ToolContext, ToolResult, tool


def classification_tools(service: FigureClassificationService) -> list[Tool]:
    def scope(ctx: ToolContext) -> str:
        if not ctx.scope_id:
            raise ClassificationError("NO_DOCUMENT", "document scope is required", 422)
        return ctx.scope_id

    def failure(exc: ClassificationError) -> ToolResult:
        return ToolResult(ok=False, error=f"{exc.code}: {exc}")

    @tool(
        "classify_figure",
        "分类当前文档的一个顶层合并图表。默认复用；可能调用外部VLM产生费用并写入数据库。需要已读layout版本。",
        side_effect="external_model",
        timeout_s=200,
        max_output_chars=6000,
    )
    async def classify(ctx: ToolContext, args: ClassifyFigure) -> ToolResult:
        job_id: str | None = None
        try:
            doc = scope(ctx)
            job = await service.create(
                ctx.user_id,
                doc,
                CreateJob(
                    request_id=args.request_id,
                    block_refs=[args.block_ref],
                    expected_layout_blob_ref=args.expected_layout_blob_ref,
                ),
            )
            job_id = job["job_id"]
            async with asyncio.timeout(195):
                while job["status"] not in TERMINAL:
                    await service.process_one(
                        user=ctx.user_id,
                        doc=doc,
                        job_id=job_id,
                        parent_run_id=ctx.run_id,
                        trace_id=ctx.trace_id,
                    )
                    job = await service.job(ctx.user_id, doc, job_id)
                    if job["status"] not in TERMINAL:
                        await asyncio.sleep(0.1)
            page = await service.listing(ctx.user_id, doc, ListClassifications(job_id=job_id))
            item: dict[str, Any] = page["items"][0]
            if item["status"] != "succeeded":
                return ToolResult(ok=False, error=item["error"] or job["status"], data={"job_id": job_id})
            return ToolResult(
                ok=True,
                data={"job_id": job_id, "source_layout_blob_ref": job["layout_blob_ref"], **item},
                refs=[item["classification_id"], item["block_ref"], item["source_image_blob_ref"]],
            )
        except ClassificationError as exc:
            return failure(exc)
        except (asyncio.CancelledError, TimeoutError):
            if job_id is not None and ctx.scope_id:
                await service.cancel(ctx.user_id, ctx.scope_id, job_id)
            raise

    @tool(
        "list_figure_classifications",
        "按类别分页发现当前文档的合并图表分类；翻页须固定job_id，完整依据用inspect读取。",
        side_effect="read",
        max_output_chars=18000,
    )
    async def listing(ctx: ToolContext, args: ListClassifications) -> ToolResult:
        try:
            data = await service.listing(ctx.user_id, scope(ctx), args)
            return ToolResult(
                ok=True,
                data=data,
                refs=[i["classification_id"] for i in data["items"] if i["classification_id"]],
            )
        except ClassificationError as exc:
            return failure(exc)

    @tool(
        "inspect_figure_classification",
        "读取持久化分类JSON、视觉依据、源版本、hash和复核状态。历史分类不可直接用于自动Skill路由。",
        side_effect="read",
        max_output_chars=30000,
    )
    async def inspect(ctx: ToolContext, args: InspectClassification) -> ToolResult:
        try:
            data = await service.inspect(ctx.user_id, scope(ctx), args.classification_id)
            return ToolResult(
                ok=True, data=data, refs=[data["classification_id"], data["source"]["source_image_blob_ref"]]
            )
        except ClassificationError as exc:
            return failure(exc)

    return [classify, listing, inspect]
