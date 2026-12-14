"""Read immutable delivered routes; never reconstruct graph facts from recognition data."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError
from sqlalchemy import and_, select

from drugpaper.documents.figure_classification.schemas import ClassificationError
from drugpaper.documents.figure_classification.targets import collect_targets
from drugpaper.documents.route_extraction.presentation_v21 import inline_route_schema
from drugpaper.persistence.db import Database
from drugpaper.persistence.models import ArtifactRow, DocumentRow, JsonFileRow, JsonFileVersionRow
from drugpaper.storage.base import BlobNotFound, BlobStore


class RouteResultError(Exception):
    def __init__(self, code: str, message: str, status: int = 409) -> None:
        super().__init__(message)
        self.code, self.status = code, status


async def _read_object(store: BlobStore, ref: str) -> dict[str, Any]:
    try:
        raw = await store.get(ref)
    except BlobNotFound as exc:
        raise RouteResultError("SOURCE_UNAVAILABLE", "已保存的解析来源不存在") from exc
    if len(raw) > 2 * 1024 * 1024:
        raise RouteResultError("RESULT_TOO_LARGE", "解析结果超出可视化读取上限", 413)
    if hashlib.sha256(raw).hexdigest() != ref:
        raise RouteResultError("CORRUPT_RESULT", "解析结果来源校验失败")
    try:
        value = json.loads(raw)
    except (ValueError, UnicodeError) as exc:
        raise RouteResultError("INVALID_RESULT", "已保存的解析来源不是有效JSON") from exc
    if not isinstance(value, dict):
        raise RouteResultError("INVALID_RESULT", "解析结果不是JSON对象")
    return value


async def read_route_source(
    db: Database,
    blobs_for: Callable[[str], BlobStore],
    *,
    user_id: str,
    document_id: str,
    block_ref: str,
) -> tuple[dict[str, Any], bool]:
    async with db.session(user_id) as sql:
        doc = await sql.scalar(
            select(DocumentRow).where(DocumentRow.id == document_id, DocumentRow.user_id == user_id)
        )
        if doc is None:
            raise RouteResultError("NOT_FOUND", "文档不存在", 404)
        if doc.status != "parsed":
            raise RouteResultError("SOURCE_STALE", "文档尚未解析完成或正在重新解析")
        files = (doc.parse_result or {}).get("files", [])
        layouts = [f for f in files if str(f.get("path", "")).endswith("_layout.json")]
        if len(layouts) != 1:
            raise RouteResultError("SOURCE_UNAVAILABLE", "当前文档版面来源缺失或不唯一")
        layout_ref = layouts[0]["blob_ref"]
        generation = doc.parse_generation
    store = blobs_for(user_id)

    try:
        targets = collect_targets(await store.get(layout_ref), files)
    except (BlobNotFound, ClassificationError) as exc:
        raise RouteResultError("SOURCE_UNAVAILABLE", "当前图表版面来源无法读取") from exc
    target = next((t for t in targets if t["block_ref"] == block_ref), None)
    if target is None:
        raise RouteResultError("NOT_FOUND", "当前版面中不存在该图表区域", 404)
    source = {
        "document_id": document_id,
        "block_ref": block_ref,
        "layout_blob_ref": layout_ref,
        "source_image_blob_ref": target["source_image_blob_ref"],
        "parse_generation": generation,
    }
    return source, bool(target["source_error"])


async def read_route_result(
    db: Database,
    blobs_for: Callable[[str], BlobStore],
    *,
    user_id: str,
    document_id: str,
    block_ref: str,
    artifact_id: str | None = None,
    session_id: str | None = None,
) -> dict[str, Any]:
    """Return the latest delivered artifact for a region, including explicit non-ready states.

    Scope is derived from the document and immutable V1 of each authorized session
    file. Newer failed/partial deliveries never fall back to an older successful one.
    The bounded scan fails explicitly rather than reporting a false absence.
    """
    source, source_error = await read_route_source(
        db, blobs_for, user_id=user_id, document_id=document_id, block_ref=block_ref
    )
    async with db.session(user_id) as sql:
        filters = [
            ArtifactRow.user_id == user_id,
            ArtifactRow.scope_id == document_id,
            ArtifactRow.artifact_type == "single_route_extraction",
        ]
        if artifact_id is None:
            filters.append(ArtifactRow.is_active.is_(True))
        else:
            filters.append(ArtifactRow.id == artifact_id)
        if session_id is not None:
            filters.append(JsonFileRow.session_id == session_id)
        rows = list(
            (
                await sql.execute(
                    select(ArtifactRow, JsonFileRow, JsonFileVersionRow)
                    .join(
                        JsonFileRow,
                        and_(ArtifactRow.target_ref == JsonFileRow.id, JsonFileRow.user_id == user_id),
                    )
                    .join(
                        JsonFileVersionRow,
                        and_(
                            JsonFileVersionRow.file_id == JsonFileRow.id,
                            JsonFileVersionRow.user_id == user_id,
                            JsonFileVersionRow.session_id == JsonFileRow.session_id,
                            JsonFileVersionRow.version == 1,
                        ),
                    )
                    .where(*filters)
                    .order_by(ArtifactRow.created_at.desc(), ArtifactRow.id.desc())
                    .limit(201 if artifact_id is None else 1)
                )
            ).all()
        )
    store = blobs_for(user_id)
    for artifact, file, initial in rows[:200]:
        original = await _read_object(store, initial.blob_ref)
        origin = original.get("source", {})
        # A file can only be read in its own session/user, including the V1 identity.
        if original.get("identity", {}).get("session_id") != file.session_id:
            raise RouteResultError("INVALID_RESULT", "解析文件会话来源不一致")
        if origin.get("document_id") != document_id or origin.get("block_ref") != block_ref:
            continue
        result: dict[str, Any] = {
            "status": "not_ready",
            "source": source,
            "artifact_id": artifact.id,
            "created_at": artifact.created_at.isoformat(),
            "result": None,
        }
        if source_error or any(origin.get(k) != v for k, v in source.items()):
            result["status"] = "stale"
            return result
        payload = (
            artifact.payload
            if artifact.payload is not None
            else (await _read_object(store, artifact.blob_ref) if artifact.blob_ref else None)
        )
        if payload is None:
            raise RouteResultError("INVALID_RESULT", "解析产物没有已保存的JSON")
        if len(json.dumps(payload, ensure_ascii=False).encode()) > 2 * 1024 * 1024:
            raise RouteResultError("RESULT_TOO_LARGE", "解析结果超出可视化读取上限", 413)
        at_head = (
            payload.get("file_version") == file.head_version
            and payload.get("file_sha256") == file.head_sha256
        )
        if payload.get("file_id") != file.id or (artifact_id is None and not at_head):
            result["status"] = "stale"
            return result
        if artifact_id is not None:
            version_number = payload.get("file_version")
            if type(version_number) is not int:
                raise RouteResultError("INVALID_RESULT", "产物缺少有效工作版本")
            async with db.session(user_id) as sql:
                version = await sql.scalar(
                    select(JsonFileVersionRow).where(
                        JsonFileVersionRow.user_id == user_id,
                        JsonFileVersionRow.session_id == file.session_id,
                        JsonFileVersionRow.file_id == file.id,
                        JsonFileVersionRow.version == version_number,
                    )
                )
            if version is None or version.blob_ref != payload.get("file_sha256"):
                raise RouteResultError("INVALID_RESULT", "产物与已保存的工作版本不一致")
            result["historical"] = not at_head or not artifact.is_active
        if payload.get("status") == "structure_completed":
            result["status"] = "structure_only"
            return result
        is_inference = (
            payload.get("schema_version") == "2.1"
            and artifact.status == "needs_review"
            and payload.get("status") == "needs_review"
        )
        if not is_inference and (artifact.status != "completed" or payload.get("status") != "completed"):
            result["status"] = "needs_review"
            return result
        if (
            payload.get("schema_version") not in {"2.0", "2.1"}
            or payload.get("representation") != "inline_smiles"
        ):
            result["status"] = "unsupported"
            return result
        try:
            Draft202012Validator(
                inline_route_schema(include_notes=payload["schema_version"] == "2.1")
            ).validate(payload.get("route"))
        except ValidationError as exc:
            raise RouteResultError("INVALID_RESULT", "最终流程JSON不符合交付格式") from exc
        contains_note = any(
            n.get("assembly_note") or any(g.get("assembly_note") for g in n.get("groups", []))
            for n in payload["route"]["nodes"].values()
        )
        if contains_note and not is_inference:
            raise RouteResultError("INVALID_RESULT", "VLM推理结果必须保留待复核状态")
        if is_inference and not contains_note:
            result["status"] = "needs_review"
            return result
        payload_hash = hashlib.sha256(
            json.dumps(
                payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False
            ).encode()
        ).hexdigest()
        result.update(
            status="needs_review" if is_inference else "ready", result=payload, payload_sha256=payload_hash
        )
        return result
    if len(rows) > 200:
        raise RouteResultError("RESULT_SCAN_LIMIT", "解析历史过多，请缩小结果查询范围")
    return {"status": "not_found", "source": source, "artifact_id": None, "result": None}


async def read_route_artifact(
    db: Database,
    blobs_for: Callable[[str], BlobStore],
    *,
    user_id: str,
    artifact_id: str,
    scope_id: str | None = None,
    session_id: str | None = None,
) -> dict[str, Any]:
    """Read an explicitly requested immutable delivery, including labeled historical versions.

    An explicit artifact never changes to another artifact when a newer result exists.
    Model-supplied user/session/document identities are not accepted.
    """
    filters = [
        ArtifactRow.id == artifact_id,
        ArtifactRow.user_id == user_id,
        ArtifactRow.artifact_type == "single_route_extraction",
        JsonFileRow.user_id == user_id,
        JsonFileVersionRow.user_id == user_id,
        JsonFileVersionRow.session_id == JsonFileRow.session_id,
        JsonFileVersionRow.version == 1,
    ]
    if scope_id is not None:
        filters.append(ArtifactRow.scope_id == scope_id)
    if session_id is not None:
        filters.append(JsonFileRow.session_id == session_id)
    async with db.session(user_id) as sql:
        row = (
            await sql.execute(
                select(ArtifactRow.scope_id, JsonFileVersionRow.blob_ref)
                .join(JsonFileRow, ArtifactRow.target_ref == JsonFileRow.id)
                .join(JsonFileVersionRow, JsonFileVersionRow.file_id == JsonFileRow.id)
                .where(*filters)
            )
        ).one_or_none()
    if row is None:
        raise RouteResultError("NOT_FOUND", "没有可访问的流程解析产物", 404)
    original = await _read_object(blobs_for(user_id), row.blob_ref)
    source = original.get("source")
    if (
        not isinstance(source, dict)
        or source.get("document_id") != row.scope_id
        or not isinstance(source.get("block_ref"), str)
    ):
        raise RouteResultError("INVALID_RESULT", "产物文档来源不一致")
    result = await read_route_result(
        db,
        blobs_for,
        user_id=user_id,
        document_id=row.scope_id,
        block_ref=source["block_ref"],
        artifact_id=artifact_id,
        session_id=session_id,
    )
    if result.get("artifact_id") != artifact_id:
        raise RouteResultError("NOT_FOUND", "没有可访问的流程解析产物", 404)
    return result
