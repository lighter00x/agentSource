"""Agent 运行 API：列出 Agent，启动一次端到端运行，读取运行记录。"""

from __future__ import annotations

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
