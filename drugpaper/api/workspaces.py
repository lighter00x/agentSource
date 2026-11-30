"""任务（workspace）API：上传文档后升级、列表、详情、重命名、删除。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel, Field

from drugpaper.api.deps import ServicesDep
from drugpaper.api.errors import ApiError, ErrorResponse
from drugpaper.api.principal import UserIdDep
from drugpaper.conversations.service import ConversationError, workspace_dict

router = APIRouter(
    tags=["workspaces"],
    responses={404: {"model": ErrorResponse}, 409: {"model": ErrorResponse}},
)


class CreateWorkspaceRequest(BaseModel):
    document_id: str
    # 给定则该会话从普通会话升级为任务下会话；省略则只创建任务（不绑定会话）。
    conversation_id: str | None = None


class RenameWorkspaceRequest(BaseModel):
    title: str = Field(min_length=1, max_length=255)


def _translate(exc: ConversationError) -> ApiError:
    return ApiError(exc.status, exc.code, str(exc))


@router.post("/workspaces", status_code=201)
async def create_workspace(
    body: CreateWorkspaceRequest, services: ServicesDep, user_id: UserIdDep
) -> dict[str, Any]:
    try:
        workspace, created = await services.conversations().create_workspace(
            document_id=body.document_id,
            conversation_id=body.conversation_id,
            user_id=user_id,
        )
    except ConversationError as exc:
        raise _translate(exc) from exc
    return {"created": created, **workspace_dict(workspace)}


@router.get("/workspaces")
async def list_workspaces(services: ServicesDep, user_id: UserIdDep) -> dict[str, Any]:
    return {"workspaces": await services.conversations().list_workspaces(user_id=user_id)}


@router.get("/workspaces/{workspace_id}")
async def get_workspace(workspace_id: str, services: ServicesDep, user_id: UserIdDep) -> dict[str, Any]:
    try:
        return await services.conversations().get_workspace(workspace_id, user_id=user_id)
    except ConversationError as exc:
        raise _translate(exc) from exc


@router.patch("/workspaces/{workspace_id}")
async def rename_workspace(
    workspace_id: str, body: RenameWorkspaceRequest, services: ServicesDep, user_id: UserIdDep
) -> dict[str, Any]:
    try:
        return await services.conversations().rename_workspace(workspace_id, body.title, user_id=user_id)
    except ConversationError as exc:
        raise _translate(exc) from exc


@router.delete("/workspaces/{workspace_id}", status_code=204)
async def delete_workspace(workspace_id: str, services: ServicesDep, user_id: UserIdDep) -> None:
    try:
        await services.conversations().delete_workspace(workspace_id, user_id=user_id)
    except ConversationError as exc:
        raise _translate(exc) from exc
