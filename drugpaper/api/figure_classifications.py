from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Query
from pydantic import Field

from drugpaper.api.deps import ServicesDep
from drugpaper.api.errors import ApiError
from drugpaper.api.principal import UserIdDep
from drugpaper.documents.figure_classification.schemas import (
    BlockRef,
    ClassificationError,
    CreateJob,
    ListClassifications,
    StrictInput,
)
from drugpaper.documents.sar_table_results import SarTablePreview, SaveSarTablePreview, sar_table_preview

router = APIRouter(prefix="/documents/{document_id}/figure-classifications", tags=["figure-classifications"])


class ResumeJob(StrictInput):
    request_id: str = Field(min_length=1, max_length=96)


@router.post("", status_code=202)
async def create(
    document_id: str, body: CreateJob, services: ServicesDep, user_id: UserIdDep
) -> dict[str, Any]:
    try:
        return await services.figure_classification().create(user_id, document_id, body)
    except ClassificationError as exc:
        raise ApiError(exc.status, exc.code, str(exc)) from exc


# Query parameters need HTTP coercion; Tool schemas stay strict.
class ListQuery(ListClassifications):
    model_config = {"extra": "forbid", "strict": False}


@router.get("")
async def listing(
    document_id: str, args: Annotated[ListQuery, Query()], services: ServicesDep, user_id: UserIdDep
) -> dict[str, Any]:
    try:
        return await services.figure_classification().listing(
            user_id, document_id, ListClassifications.model_validate(args.model_dump())
        )
    except ClassificationError as exc:
        raise ApiError(exc.status, exc.code, str(exc)) from exc


@router.get("/results/{classification_id}")
async def inspect(
    document_id: str,
    classification_id: str,
    services: ServicesDep,
    user_id: UserIdDep,
    job_id: Annotated[str | None, Query(max_length=64)] = None,
    block_ref: Annotated[BlockRef | None, Query()] = None,
) -> dict[str, Any]:
    try:
        return await services.figure_classification().inspect(
            user_id, document_id, classification_id, job_id=job_id, block_ref=block_ref
        )
    except ClassificationError as exc:
        raise ApiError(exc.status, exc.code, str(exc)) from exc


@router.get("/results/{classification_id}/table-preview")
async def read_table_preview(
    document_id: str,
    classification_id: str,
    job_id: Annotated[str, Query(min_length=1, max_length=64)],
    block_ref: Annotated[BlockRef, Query()],
    services: ServicesDep,
    user_id: UserIdDep,
) -> SarTablePreview | None:
    try:
        return await sar_table_preview(
            services.figure_classification(),
            user=user_id,
            document=document_id,
            classification_id=classification_id,
            job_id=job_id,
            block_ref=block_ref,
        )
    except ClassificationError as exc:
        raise ApiError(exc.status, exc.code, str(exc)) from exc


@router.post("/results/{classification_id}/table-preview")
async def save_table_preview(
    document_id: str,
    classification_id: str,
    job_id: Annotated[str, Query(min_length=1, max_length=64)],
    block_ref: Annotated[BlockRef, Query()],
    body: SaveSarTablePreview,
    services: ServicesDep,
    user_id: UserIdDep,
) -> SarTablePreview | None:
    try:
        return await sar_table_preview(
            services.figure_classification(),
            user=user_id,
            document=document_id,
            classification_id=classification_id,
            job_id=job_id,
            block_ref=block_ref,
            save=body,
            export_targets=services.document_stores_for(user_id),
        )
    except ClassificationError as exc:
        raise ApiError(exc.status, exc.code, str(exc)) from exc


@router.get("/jobs/{job_id}")
async def job(document_id: str, job_id: str, services: ServicesDep, user_id: UserIdDep) -> dict[str, Any]:
    try:
        return await services.figure_classification().job(user_id, document_id, job_id)
    except ClassificationError as exc:
        raise ApiError(exc.status, exc.code, str(exc)) from exc


@router.post("/jobs/{job_id}/resume", status_code=202)
async def resume(
    document_id: str, job_id: str, body: ResumeJob, services: ServicesDep, user_id: UserIdDep
) -> dict[str, Any]:
    try:
        return await services.figure_classification().resume(user_id, document_id, job_id, body.request_id)
    except ClassificationError as exc:
        raise ApiError(exc.status, exc.code, str(exc)) from exc


@router.post("/jobs/{job_id}/cancel")
async def cancel(document_id: str, job_id: str, services: ServicesDep, user_id: UserIdDep) -> dict[str, Any]:
    try:
        return await services.figure_classification().cancel(user_id, document_id, job_id)
    except ClassificationError as exc:
        raise ApiError(exc.status, exc.code, str(exc)) from exc
