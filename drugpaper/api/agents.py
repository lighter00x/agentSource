"""Agent 运行 API：列出 Agent，启动一次端到端运行，读取运行记录。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel, Field
from sqlalchemy import select

from drugpaper.api.deps import ServicesDep
from drugpaper.api.errors import ApiError, ErrorResponse
from drugpaper.api.principal import UserIdDep
from drugpaper.persistence.models import RunRow

router = APIRouter(tags=["agents"], responses={404: {"model": ErrorResponse}})


class RunRequest(BaseModel):
    input: str = Field(min_length=1)
    run_id: str | None = None
    session_id: str | None = None
    task_id: str | None = None
    scope_id: str | None = None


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
            body.input,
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
