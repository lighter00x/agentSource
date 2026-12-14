"""Read saved workflow structure independently from final molecular delivery."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from typing import Any

from pydantic import ValidationError
from sqlalchemy import and_, select

from drugpaper.documents.route_extraction.contracts import Route
from drugpaper.documents.route_extraction.results import (
    RouteResultError,
    _read_object,
    read_route_artifact,
    read_route_result,
    read_route_source,
)
from drugpaper.documents.route_extraction.review_consistency import digest
from drugpaper.persistence.db import Database
from drugpaper.persistence.models import ArtifactRow, JsonFileRow, JsonFileVersionRow, RouteExtractionRow
from drugpaper.storage.base import BlobStore


async def read_route_view(
    db: Database,
    blobs_for: Callable[[str], BlobStore],
    *,
    user_id: str,
    document_id: str,
    block_ref: str,
    session_id: str | None = None,
) -> dict[str, Any]:
    source, source_error = await read_route_source(
        db, blobs_for, user_id=user_id, document_id=document_id, block_ref=block_ref
    )
    filters = [
        RouteExtractionRow.user_id == user_id,
        JsonFileRow.user_id == user_id,
        JsonFileVersionRow.user_id == user_id,
    ]
    if session_id is not None:
        filters.append(RouteExtractionRow.session_id == session_id)
    async with db.session(user_id) as sql:
        rows = list(
            (
                await sql.execute(
                    select(RouteExtractionRow, JsonFileRow, JsonFileVersionRow)
                    .join(
                        JsonFileRow,
                        and_(
                            RouteExtractionRow.id == JsonFileRow.id,
                            RouteExtractionRow.session_id == JsonFileRow.session_id,
                            RouteExtractionRow.task_id == JsonFileRow.writer_task_id,
                        ),
                    )
                    .join(
                        JsonFileVersionRow,
                        and_(
                            JsonFileVersionRow.file_id == JsonFileRow.id,
                            JsonFileVersionRow.session_id == JsonFileRow.session_id,
                            JsonFileVersionRow.version == 1,
                        ),
                    )
                    .where(*filters)
                    .order_by(JsonFileRow.created_at.desc(), JsonFileRow.id.desc())
                    .limit(201)
                )
            ).all()
        )
    store = blobs_for(user_id)
    for control, file, initial in rows[:200]:
        original = await _read_object(store, initial.blob_ref)
        origin = original.get("source", {})
        if origin.get("document_id") != document_id or origin.get("block_ref") != block_ref:
            continue
        page: dict[str, Any] = {
            "status": "working",
            "source": source,
            "artifact_id": None,
            "result": None,
            "preview": None,
        }
        if source_error or any(origin.get(k) != v for k, v in source.items()):
            return {**page, "status": "stale"}
        head = await _read_object(store, file.head_sha256)
        identity = head.get("identity", {})
        if identity.get("schema_version") != "route-draft-1":
            return {**page, "status": "unsupported"}
        if (
            head.get("source") != origin
            or identity.get("session_id") != file.session_id
            or identity.get("task_id") != file.writer_task_id
            or original.get("identity", {}).get("session_id") != file.session_id
            or original.get("identity", {}).get("task_id") != file.writer_task_id
        ):
            raise RouteResultError("INVALID_RESULT", "工作文件身份或冻结来源不一致")
        # Deliver only an artifact bound to this newest work file and its exact head.
        async with db.session(user_id) as sql:
            artifacts = list(
                (
                    await sql.scalars(
                        select(ArtifactRow)
                        .where(
                            ArtifactRow.user_id == user_id,
                            ArtifactRow.scope_id == document_id,
                            ArtifactRow.target_ref == file.id,
                            ArtifactRow.artifact_type == "single_route_extraction",
                            ArtifactRow.is_active.is_(True),
                        )
                        .order_by(ArtifactRow.created_at.desc())
                        .limit(2)
                    )
                ).all()
            )
        if artifacts:
            artifact_page = await read_route_artifact(
                db,
                blobs_for,
                user_id=user_id,
                artifact_id=artifacts[0].id,
                scope_id=document_id,
                session_id=file.session_id,
            )
            payload = artifact_page.get("result")
            if (
                artifact_page["status"] in {"ready", "needs_review"}
                and payload
                and payload["file_version"] == file.head_version
                and payload["file_sha256"] == file.head_sha256
            ):
                return artifact_page
        state = control.state or {}
        route = head.get("route", {})
        approved = (
            bool(state.get("approved_route_digest")) and digest(route) == state["approved_route_digest"]
        )
        page["progress"] = {
            "phase": state.get("phase", "structure"),
            "status": state.get("status", "prepared"),
            "structure_approved": approved,
            "structure_reviews": state.get("structure_reviews", 0),
            "format_checks": state.get("format_checks", 0),
            "run_id": control.owner_run_id,
            "error": str(state.get("feedback", {}).get("interrupted", ""))[:1000] or None,
            "hydration_members": dict(
                Counter(
                    m.get("status", "pending") for m in head.get("hydration", {}).get("members", {}).values()
                )
            ),
        }
        try:
            Route.model_validate(route)
        except ValidationError:
            return {**page, "status": "invalid_structure"}
        nodes, steps = route["nodes"], route["steps"]
        if not nodes or not steps:
            return page
        if any(n not in nodes for step in steps.values() for n in step["reactants"] + step["products"]):
            return {**page, "status": "invalid_structure"}
        page["preview"] = {
            "schema_version": "route-draft-1",
            "representation": "indexed",
            "file_id": file.id,
            "file_version": file.head_version,
            "file_sha256": file.head_sha256,
            "route": route,
        }
        return page
    if len(rows) > 200:
        raise RouteResultError("WORK_SCAN_LIMIT", "工作历史过多，无法在读取上限内确定最新结构")
    return await read_route_result(
        db, blobs_for, user_id=user_id, document_id=document_id, block_ref=block_ref, session_id=session_id
    )
