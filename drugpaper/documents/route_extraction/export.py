"""Write saved route artifacts to the server's local document directory."""

from __future__ import annotations

import re
from collections.abc import Callable

import orjson
from sqlalchemy import select

from drugpaper.documents.route_extraction.results import RouteResultError, _read_object
from drugpaper.persistence.db import Database
from drugpaper.persistence.models import ArtifactRow, DocumentRow, JsonFileRow, JsonFileVersionRow
from drugpaper.storage.base import BlobStore
from drugpaper.storage.documents import DocumentStore, write_figure_result

ROUTE_ARTIFACT_TYPE = "single_route_extraction"


async def export_route_artifact(
    db: Database,
    blobs_for: Callable[[str], BlobStore],
    documents: tuple[DocumentStore, ...],
    artifact_id: str,
    *,
    user_id: str,
) -> tuple[str, ...]:
    """Mirror a version using its frozen figure source, including historical deliveries."""
    async with db.session(user_id) as sql:
        record = (
            await sql.execute(
                select(ArtifactRow, DocumentRow.sha256)
                .join(DocumentRow, ArtifactRow.scope_id == DocumentRow.id)
                .where(
                    ArtifactRow.id == artifact_id,
                    ArtifactRow.user_id == user_id,
                    ArtifactRow.artifact_type == ROUTE_ARTIFACT_TYPE,
                    DocumentRow.user_id == user_id,
                )
            )
        ).one_or_none()
    if record is None:
        raise RouteResultError("NOT_FOUND", "找不到与 PDF 绑定的流程图产物", 404)
    artifact, pdf_sha256 = record
    store = blobs_for(user_id)
    payload = artifact.payload
    if payload is None and artifact.blob_ref:
        payload = await _read_object(store, artifact.blob_ref)
    if not isinstance(payload, dict):
        raise RouteResultError("INVALID_RESULT", "流程图产物缺少 JSON")
    file_id = payload.get("file_id")
    version = payload.get("file_version")
    if not isinstance(file_id, str) or type(version) is not int or version < 1:
        raise RouteResultError("INVALID_RESULT", "流程图产物缺少工作文件或版本")
    async with db.session(user_id) as sql:
        rows = (
            await sql.execute(
                select(JsonFileRow.session_id, JsonFileVersionRow.version, JsonFileVersionRow.blob_ref)
                .join(JsonFileVersionRow, JsonFileRow.id == JsonFileVersionRow.file_id)
                .where(
                    JsonFileRow.id == file_id,
                    JsonFileRow.user_id == user_id,
                    JsonFileVersionRow.user_id == user_id,
                    JsonFileVersionRow.session_id == JsonFileRow.session_id,
                    JsonFileVersionRow.version.in_([1, version]),
                )
            )
        ).all()
    refs = {row.version: row for row in rows}
    if 1 not in refs or version not in refs or refs[version].blob_ref != payload.get("file_sha256"):
        raise RouteResultError("INVALID_RESULT", "流程图产物与已保存的工作版本不一致")
    initial = await _read_object(store, refs[1].blob_ref)
    source = initial.get("source")
    identity = initial.get("identity")
    if (
        not isinstance(source, dict)
        or not isinstance(identity, dict)
        or source.get("document_id") != artifact.scope_id
        or identity.get("session_id") != refs[1].session_id
    ):
        raise RouteResultError("INVALID_RESULT", "流程图产物来源与 PDF 或会话不一致")
    block_ref = source.get("block_ref")
    region = re.fullmatch(r"blk:([0-9]{1,6}):([0-9]{1,6})", block_ref) if isinstance(block_ref, str) else None
    if region is None or artifact.target_ref not in {file_id, block_ref}:
        raise RouteResultError("INVALID_RESULT", "流程图产物无法定位到冻结的图表区域")
    page_number = int(region[1]) + 1
    region_number = int(region[2])
    pdf_prefix = pdf_sha256[:16]
    folders = await write_figure_result(
        documents,
        pdf_prefix,
        page_number=page_number,
        region_number=region_number,
        artifact_id=artifact_id,
        files={
            "route_result.json": orjson.dumps(
                {
                    "artifact_id": artifact_id,
                    "artifact_version": artifact.version,
                    "source": source,
                    "result": payload,
                },
                option=orjson.OPT_INDENT_2 | orjson.OPT_SORT_KEYS,
            )
        },
    )
    return tuple(f"{folder}/route_result.json" for folder in folders)
