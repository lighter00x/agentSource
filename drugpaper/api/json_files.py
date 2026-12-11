"""Host initialization and versioned JSON file access, scoped to a collaboration session."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Query
from pydantic import Field

from drugpaper.api.deps import ServicesDep
from drugpaper.api.errors import ApiError
from drugpaper.api.principal import UserIdDep
from drugpaper.json_files.patch import JsonFileError
from drugpaper.json_files.schemas import CreateFile, History, PatchFile, ReadFile, ReadOptions, ResetFile

router = APIRouter(prefix="/agent-sessions/{session_id}/json-files", tags=["json-files"])


class WriterPatch(PatchFile):
    writer_task_id: str = Field(min_length=1, max_length=64)


def _error(exc: JsonFileError) -> ApiError:
    return ApiError(exc.status, exc.code, str(exc))


@router.post("", status_code=201)
async def create(
    session_id: str, body: CreateFile, services: ServicesDep, user_id: UserIdDep
) -> dict[str, Any]:
    try:
        return await services.json_files().create(user_id, session_id, body)
    except JsonFileError as exc:
        raise _error(exc) from exc


@router.get("")
async def files(
    session_id: str,
    services: ServicesDep,
    user_id: UserIdDep,
    after: Annotated[str, Query(max_length=64)] = "",
    limit: Annotated[int, Query(ge=1, le=20)] = 10,
) -> dict[str, Any]:
    try:
        return await services.json_files().list_files(user_id, session_id, after, limit)
    except JsonFileError as exc:
        raise _error(exc) from exc


@router.get("/{file_id}")
async def read(
    session_id: str,
    file_id: str,
    args: Annotated[ReadOptions, Query()],
    services: ServicesDep,
    user_id: UserIdDep,
) -> dict[str, Any]:
    try:
        return await services.json_files().read(
            user_id, session_id, ReadFile(file_id=file_id, **args.model_dump())
        )
    except JsonFileError as exc:
        raise _error(exc) from exc


@router.get("/{file_id}/versions")
async def versions(
    session_id: str,
    file_id: str,
    services: ServicesDep,
    user_id: UserIdDep,
    before_version: Annotated[int | None, Query(ge=1)] = None,
    limit: Annotated[int, Query(ge=1, le=20)] = 10,
) -> dict[str, Any]:
    try:
        return await services.json_files().history(
            user_id, session_id, History(file_id=file_id, before_version=before_version, limit=limit)
        )
    except JsonFileError as exc:
        raise _error(exc) from exc


@router.post("/{file_id}/patch")
async def patch(
    session_id: str, file_id: str, body: WriterPatch, services: ServicesDep, user_id: UserIdDep
) -> dict[str, Any]:
    try:
        args = PatchFile.model_validate(body.model_dump(by_alias=True, exclude={"writer_task_id"}))
        return await services.json_files().patch(user_id, session_id, file_id, body.writer_task_id, args)
    except JsonFileError as exc:
        raise _error(exc) from exc


@router.post("/{file_id}/reset")
async def reset(
    session_id: str, file_id: str, body: ResetFile, services: ServicesDep, user_id: UserIdDep
) -> dict[str, Any]:
    try:
        return await services.json_files().reset(user_id, session_id, file_id, body)
    except JsonFileError as exc:
        raise _error(exc) from exc
