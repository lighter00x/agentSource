"""Session-scoped JSON collaboration API."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Query
from pydantic import BaseModel, Field

from drugpaper.api.deps import ServicesDep
from drugpaper.api.errors import ApiError, ErrorResponse
from drugpaper.api.principal import UserIdDep
from drugpaper.collaboration.service import (
    CollaborationConflict,
    CollaborationError,
    CollaborationNotFound,
    SharedObjectValidationError,
)

router = APIRouter(
    prefix="/agent-sessions",
    tags=["agent-sessions"],
    responses={404: {"model": ErrorResponse}, 409: {"model": ErrorResponse}},
)


class CreateSessionRequest(BaseModel):
    goal: dict[str, Any]
    root_run_id: str | None = None
    scope_id: str | None = None
    config: dict[str, Any] = Field(default_factory=dict)


class CreateTaskRequest(BaseModel):
    agent_name: str
    description: str = ""
    output_schema: dict[str, Any]
    task_type: str = "general"
    topics: list[str] = Field(default_factory=list)
    input: dict[str, Any] = Field(default_factory=dict)
    parent_task_id: str | None = None
    run_id: str | None = None


class StartTaskRequest(BaseModel):
    run_id: str | None = None


class SubmitTaskResultRequest(BaseModel):
    payload: dict[str, Any]
    schema_name: str | None = None
    schema_version: str = "1"


def _translate(exc: CollaborationError) -> ApiError:
    if isinstance(exc, CollaborationNotFound):
        return ApiError(404, "NOT_FOUND", str(exc))
    if isinstance(exc, CollaborationConflict):
        return ApiError(409, "CONFLICT", str(exc))
    if isinstance(exc, SharedObjectValidationError):
        return ApiError(422, "INVALID_SHARED_OBJECT", str(exc), errors=exc.errors)
    return ApiError(400, "COLLABORATION_ERROR", str(exc))


@router.post("")
async def create_session(
    body: CreateSessionRequest, services: ServicesDep, user_id: UserIdDep
) -> dict[str, str]:
    try:
        session_id = await services.collaboration().create_session(
            goal=body.goal,
            user_id=user_id,
            root_run_id=body.root_run_id,
            scope_id=body.scope_id,
            config=body.config,
        )
    except CollaborationError as exc:
        raise _translate(exc) from exc
    return {"session_id": session_id}


@router.post("/{session_id}/tasks")
async def create_task(
    session_id: str, body: CreateTaskRequest, services: ServicesDep, user_id: UserIdDep
) -> dict[str, str]:
    try:
        task_id = await services.collaboration().create_task(
            session_id=session_id,
            agent_name=body.agent_name,
            description=body.description,
            output_schema=body.output_schema,
            user_id=user_id,
            task_type=body.task_type,
            topics=body.topics,
            input=body.input,
            parent_task_id=body.parent_task_id,
            run_id=body.run_id,
        )
    except CollaborationError as exc:
        raise _translate(exc) from exc
    return {"task_id": task_id}


@router.post("/{session_id}/tasks/{task_id}/start", status_code=204)
async def start_task(
    session_id: str,
    task_id: str,
    body: StartTaskRequest,
    services: ServicesDep,
    user_id: UserIdDep,
) -> None:
    try:
        await services.collaboration().start_task(session_id, task_id, user_id=user_id, run_id=body.run_id)
    except CollaborationError as exc:
        raise _translate(exc) from exc


@router.post("/{session_id}/tasks/{task_id}/result")
async def submit_result(
    session_id: str,
    task_id: str,
    body: SubmitTaskResultRequest,
    services: ServicesDep,
    user_id: UserIdDep,
) -> dict[str, Any]:
    try:
        result = await services.collaboration().submit_task_result(
            session_id=session_id,
            task_id=task_id,
            payload=body.payload,
            user_id=user_id,
            schema_name=body.schema_name,
            schema_version=body.schema_version,
        )
    except CollaborationError as exc:
        raise _translate(exc) from exc
    return result.model_dump(mode="json")


@router.get("/{session_id}/objects")
async def search_objects(
    session_id: str,
    services: ServicesDep,
    user_id: UserIdDep,
    query: str = "",
    topics: Annotated[list[str] | None, Query()] = None,
    schemas: Annotated[list[str] | None, Query()] = None,
    required_fields: Annotated[list[str] | None, Query()] = None,
    producer_agents: Annotated[list[str] | None, Query()] = None,
    kinds: Annotated[list[str] | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=50)] = 10,
) -> dict[str, Any]:
    try:
        rows = await services.collaboration().search_objects(
            session_id=session_id,
            user_id=user_id,
            query=query,
            topics=topics,
            schemas=schemas,
            required_fields=required_fields,
            producer_agents=producer_agents,
            kinds=kinds,
            limit=limit,
        )
    except CollaborationError as exc:
        raise _translate(exc) from exc
    return {"objects": [row.model_dump(mode="json") for row in rows]}


@router.get("/{session_id}/objects/{object_id}")
async def inspect_object(
    session_id: str,
    object_id: str,
    services: ServicesDep,
    user_id: UserIdDep,
    pointers: Annotated[list[str] | None, Query()] = None,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> dict[str, Any]:
    try:
        result = await services.collaboration().inspect_object(
            session_id=session_id,
            object_id=object_id,
            user_id=user_id,
            pointers=pointers,
            offset=offset,
            limit=limit,
        )
    except CollaborationError as exc:
        raise _translate(exc) from exc
    return result.model_dump(mode="json")


@router.get("/{session_id}/events")
async def read_events(
    session_id: str,
    services: ServicesDep,
    user_id: UserIdDep,
    consumer_id: str,
    topics: Annotated[list[str] | None, Query()] = None,
    after_event_id: int | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    advance_cursor: bool = True,
    supervisor: bool = False,
) -> dict[str, Any]:
    try:
        rows = await services.collaboration().read_events(
            session_id=session_id,
            consumer_id=consumer_id,
            user_id=user_id,
            topics=topics,
            after_event_id=after_event_id,
            limit=limit,
            advance_cursor=advance_cursor,
            supervisor=supervisor,
        )
    except CollaborationError as exc:
        raise _translate(exc) from exc
    return {"events": [row.model_dump(mode="json") for row in rows]}
