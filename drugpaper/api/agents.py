"""Agent 运行 API：列出 Agent，启动一次端到端运行，读取运行记录。"""

from __future__ import annotations

import ast
from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel, Field
from sqlalchemy import select

from drugpaper.api.deps import ServicesDep
from drugpaper.api.errors import ApiError, ErrorResponse
from drugpaper.api.principal import UserIdDep
from drugpaper.gateway.base import ContentPart, ImagePart, TextPart
from drugpaper.persistence.models import RunRow

router = APIRouter(tags=["agents"], responses={404: {"model": ErrorResponse}})


class RunRequest(BaseModel):
    input: str = Field(min_length=1)
    # 可选：随输入一起送入模型的图像（BlobStore 内容引用）。图像只以引用形式进入 checkpoint，
    # 发请求前才解析为字节；Agent 必须路由到多模态模型才能看到图。
    image_blob_refs: list[str] = Field(
        default_factory=list, max_length=16, description="BlobStore 中图像的 SHA-256 引用"
    )
    run_id: str | None = None
    session_id: str | None = None
    task_id: str | None = None
    scope_id: str | None = None


def _user_input(body: RunRequest) -> str | list[ContentPart]:
    if not body.image_blob_refs:
        return body.input
    return [
        TextPart(text=body.input),
        *(ImagePart(blob_ref=ref, mime="image/jpeg") for ref in body.image_blob_refs),
    ]


class ResumeRequest(BaseModel):
    """恢复中断的运行；提供与原运行一致的 session/task 才能重新发布任务结果。"""

    session_id: str | None = None
    task_id: str | None = None


@router.get("/agents")
async def list_agents(services: ServicesDep) -> list[dict[str, str]]:
    runner = await services.runner()
    return runner.definitions()


@router.post("/agents/{agent_name}/runs")
async def run_agent(
    agent_name: str,
    body: RunRequest,
    services: ServicesDep,
    user_id: UserIdDep,
) -> dict[str, Any]:
    runner = await services.runner()
    try:
        result = await runner.run(
            agent_name,
            _user_input(body),
            user_id=user_id,
            run_id=body.run_id,
            session_id=body.session_id,
            task_id=body.task_id,
            scope_id=body.scope_id,
        )
    except KeyError as exc:
        raise ApiError(404, "AGENT_NOT_FOUND", str(exc)) from exc
    except ValueError as exc:
        raise ApiError(400, "INVALID_RUN", str(exc)) from exc
    return result.model_dump(mode="json")


@router.post("/runs/{run_id}/resume")
async def resume_run(
    run_id: str,
    body: ResumeRequest,
    services: ServicesDep,
    user_id: UserIdDep,
) -> dict[str, Any]:
    async with services.db.session(user_id) as session:
        row = (
            (await session.execute(select(RunRow).where(RunRow.id == run_id, RunRow.user_id == user_id)))
            .scalars()
            .first()
        )
    if row is None:
        raise ApiError(404, "RUN_NOT_FOUND", f"运行不存在：{run_id}")
    if row.run_type != "agent":
        raise ApiError(400, "NOT_RESUMABLE", f"运行类型 {row.run_type} 不可恢复")
    if (body.session_id is None) != (body.task_id is None):
        raise ApiError(400, "INVALID_RESUME", "session_id 与 task_id 必须同时提供或同时省略")
    runner = await services.runner()
    try:
        result = await runner.resume(
            row.component,
            run_id=run_id,
            user_id=user_id,
            session_id=body.session_id,
            task_id=body.task_id,
            scope_id=row.scope_id,
        )
    except KeyError as exc:
        raise ApiError(404, "NOT_FOUND", str(exc)) from exc
    return result.model_dump(mode="json")


@router.get("/runs/{run_id}")
async def get_run(run_id: str, services: ServicesDep, user_id: UserIdDep) -> dict[str, Any]:
    async with services.db.session(user_id) as session:
        row = (
            (await session.execute(select(RunRow).where(RunRow.id == run_id, RunRow.user_id == user_id)))
            .scalars()
            .first()
        )
    if row is None:
        raise ApiError(404, "RUN_NOT_FOUND", f"运行不存在：{run_id}")
    return {
        "run_id": row.id,
        "run_type": row.run_type,
        "component": row.component,
        "status": row.status,
        "scope_id": row.scope_id,
        "inputs": row.inputs,
        "outputs": row.outputs,
        "metrics": row.metrics,
        "error": row.error,
        "started_at": row.started_at,
        "ended_at": row.ended_at,
    }


def _trace_args(raw: Any) -> Any:
    """旧追踪曾保存 Python repr；有界安全解析，截断或非法内容原样保留。"""
    if isinstance(raw, str) and len(raw) <= 2048:
        try:
            parsed = ast.literal_eval(raw)
        except (ValueError, SyntaxError, RecursionError):
            return raw
        if isinstance(parsed, dict):
            return parsed
    return raw


def _step_dict(r: RunRow) -> dict[str, Any] | None:
    """runs 子行 → children 步骤字典（tool_call / model_call / validation；其余类型跳过）。"""
    if r.run_type == "tool":
        return {
            "run_id": r.id,
            "run_type": "tool_call",
            "name": r.component,
            "args": _trace_args((r.inputs or {}).get("args")),
            "ok": r.status == "ok",
            "started_at": r.started_at,
            "outputs": r.outputs,
            # 工具失败原因（error 列，DbTracer 落库；成功为 None）
            "error": (r.error or {}).get("message"),
        }
    if r.run_type == "model_call":
        return {
            "run_id": r.id,
            "run_type": "model_call",
            "text": (r.outputs or {}).get("content"),
            # 该轮模型发起的工具调用名（含 submit_answer）——前端按此
            # 还原"每一步"：模型轮（发起 X）→ 工具执行 → … → 提交答案
            "tool_calls": (r.outputs or {}).get("tool_calls") or [],
            "started_at": r.started_at,
        }
    if r.run_type == "validation":
        # 提交校验（submit_answer 之后）：status ok=通过 / failed=校验失败
        return {
            "run_id": r.id,
            "run_type": "validation",
            "ok": r.status == "ok",
            "started_at": r.started_at,
        }
    return None


async def _child_steps(session: Any, parent_id: str, user_id: str) -> list[dict[str, Any]]:
    """parent run 的直接子行 → 步骤列表（按 started_at 序）。"""
    rows = (
        (
            await session.execute(
                select(RunRow)
                .where(RunRow.parent_run_id == parent_id, RunRow.user_id == user_id)
                .order_by(RunRow.started_at)
            )
        )
        .scalars()
        .all()
    )
    return [d for r in rows if (d := _step_dict(r)) is not None]


@router.get("/runs/{run_id}/children")
async def list_run_children(run_id: str, services: ServicesDep, user_id: UserIdDep) -> dict[str, Any]:
    """该 run 的完整过程树（主 agent 流程 + 探索子运行），供前端回看渲染层级叙事：

    - ``agent_steps``：主 run 的模型轮与工具调用（含 explore_document——前端据此把
      探索区块嵌套在其下）；explorer 子 run 行（run_type="agent"）天然不在其中；
    - ``explorations``：explorer 子 run 的探索树（步骤摘要 + 最终 findings）；
    - 无探索的 run 返回空列表；跨用户与不存在统一 404（不泄漏存在性）；
    - 步骤文本 / 参数是 DbTracer 的摘要（追踪层不保存全文）；
    - 7 天清理后子行被删，该 run 自然回到空列表（结论保留在 messages 主回答里）。
    """
    async with services.db.session(user_id) as session:
        row = (
            (await session.execute(select(RunRow).where(RunRow.id == run_id, RunRow.user_id == user_id)))
            .scalars()
            .first()
        )
        if row is None:
            raise ApiError(404, "RUN_NOT_FOUND", f"运行不存在：{run_id}")
        agent_steps = await _child_steps(session, run_id, user_id)
        children = (
            (
                await session.execute(
                    select(RunRow)
                    .where(
                        RunRow.parent_run_id == run_id,
                        RunRow.user_id == user_id,
                        RunRow.component == "explorer",
                    )
                    .order_by(RunRow.started_at)
                )
            )
            .scalars()
            .all()
        )
        explorations: list[dict[str, Any]] = []
        for index, child in enumerate(children):
            outputs = child.outputs or {}
            findings = outputs.get("findings") if isinstance(outputs.get("findings"), dict) else None
            explorations.append(
                {
                    "explore_id": outputs.get("explore_id") or f"explore-{run_id}-{index}",
                    "query": (findings or {}).get("query")
                    or str((child.inputs or {}).get("user_input") or ""),
                    "status": child.status,
                    "steps": await _child_steps(session, child.id, user_id),
                    "findings": findings,
                }
            )
    return {"run_id": run_id, "agent_steps": agent_steps, "explorations": explorations}
