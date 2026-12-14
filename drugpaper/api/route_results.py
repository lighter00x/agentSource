"""Read-only final route delivery for the document viewer. Never starts extraction."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Query

from drugpaper.api.deps import ServicesDep
from drugpaper.api.errors import ApiError
from drugpaper.api.principal import UserIdDep
from drugpaper.documents.route_extraction.results import (
    RouteResultError,
    read_route_artifact,
)
from drugpaper.documents.route_extraction.views import read_route_view

router = APIRouter(tags=["route-results"])


@router.get("/route-graphs/{artifact_id}")
async def artifact_graph(artifact_id: str, services: ServicesDep, user_id: UserIdDep) -> dict[str, Any]:
    try:
        return await read_route_artifact(
            services.db,
            services.store_for,
            user_id=user_id,
            artifact_id=artifact_id,
        )
    except RouteResultError as exc:
        raise ApiError(exc.status, exc.code, str(exc)) from exc


@router.get("/documents/{document_id}/route-result")
async def route_result(
    document_id: str,
    block_ref: Annotated[str, Query(pattern=r"^blk:[0-9]{1,6}:[0-9]{1,6}$")],
    services: ServicesDep,
    user_id: UserIdDep,
) -> dict[str, Any]:
    try:
        return await read_route_view(
            services.db,
            services.store_for,
            user_id=user_id,
            document_id=document_id,
            block_ref=block_ref,
        )
    except RouteResultError as exc:
        raise ApiError(exc.status, exc.code, str(exc)) from exc
