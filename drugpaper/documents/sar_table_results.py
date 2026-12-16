"""Stored OXR Markdown previews for classified SAR tables."""

from __future__ import annotations

import re
from typing import Annotated, Any

import orjson
from pydantic import BaseModel, StringConstraints
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from drugpaper.documents.figure_classification.schemas import ClassificationError, StrictInput
from drugpaper.documents.figure_classification.service import FigureClassificationService
from drugpaper.documents.figure_classification.targets import digest
from drugpaper.documents.sar_molecule_matching import (
    OxrImageResult,
    SarMoleculeLinks,
    catalog_fingerprint,
    find_catalog,
    match_molecules,
    unify_content_list,
)
from drugpaper.persistence.db import Database
from drugpaper.persistence.models import ArtifactRow, DocumentRow
from drugpaper.persistence.repos.artifacts import create_version
from drugpaper.storage.documents import DocumentStore, write_figure_result

SAR_ARTIFACT_TYPE = "sar_table_preview"


class SaveSarTablePreview(StrictInput):
    source_image_blob_ref: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
    markdown: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=250_000)]
    oxr: OxrImageResult | None = None


class SarTablePreview(BaseModel):
    artifact_id: str
    markdown: str
    molecule_links: SarMoleculeLinks | None = None
    content_list: OxrImageResult | None = None


async def sar_table_preview(
    classification: FigureClassificationService,
    *,
    user: str,
    document: str,
    classification_id: str,
    job_id: str,
    block_ref: str,
    save: SaveSarTablePreview | None = None,
    export_targets: tuple[DocumentStore, ...] = (),
) -> SarTablePreview | None:
    detail = await classification.inspect(
        user, document, classification_id, job_id=job_id, block_ref=block_ref
    )
    output = detail["output"]
    if not detail["is_current"] or len(detail["current_sources"]) != 1:
        raise ClassificationError("SOURCE_STALE", "SAR 表分类已更新或过期", 409)
    if (
        detail["review_required"]
        or output["decision"] != "classified"
        or output["primary_category"] != "SAR_Table"
    ):
        raise ClassificationError("CLASSIFICATION_NOT_ELIGIBLE", "当前分类未确认是 SAR 构效表", 409)
    source = detail["current_sources"][0]
    if save is not None and save.source_image_blob_ref != source["source_image_blob_ref"]:
        raise ClassificationError("SOURCE_MISMATCH", "提交的图片哈希与当前 SAR 表原图不一致", 409)
    identity = [
        user,
        document,
        classification_id,
        block_ref,
        source["generation"],
        source["layout_blob_ref"],
        source["source_image_blob_ref"],
    ]
    work_key = f"{SAR_ARTIFACT_TYPE}:{digest(identity)}"
    export_requested = save is not None and bool(export_targets)
    pdf_directory = None
    try:
        async with classification.db.session(user) as sql:
            artifact = await sql.scalar(
                select(ArtifactRow).where(
                    ArtifactRow.user_id == user,
                    ArtifactRow.scope_id == document,
                    ArtifactRow.artifact_type == SAR_ARTIFACT_TYPE,
                    ArtifactRow.work_unit_key == work_key,
                    ArtifactRow.is_active.is_(True),
                )
            )
            payload = (artifact.payload or {}) if artifact is not None else {}
            snapshot = payload.get("molecule_links")
            fingerprint = None
            needs_catalog = snapshot is not None or (save is not None and save.oxr is not None)
            row = None
            if export_requested or needs_catalog:
                row = await sql.scalar(
                    select(DocumentRow).where(
                        DocumentRow.user_id == user,
                        DocumentRow.id == document,
                        DocumentRow.parse_generation == source["generation"],
                        DocumentRow.status == "parsed",
                    )
                )
                if row is None:
                    raise ClassificationError("SOURCE_STALE", "SAR 表解析来源已更新", 409)
                pdf_directory = row.sha256[:16]
            if needs_catalog and row is not None:
                catalog = find_catalog(
                    row.molecular_result, source["source_image_blob_ref"], source["img_path"]
                )
                fingerprint = catalog_fingerprint(catalog)
                if save is not None and save.oxr is not None:
                    matched_links = match_molecules(save.oxr, catalog)
                    unified = unify_content_list(save.oxr, catalog, matched_links)
                    snapshot = {
                        "catalog_fingerprint": fingerprint,
                        "result": matched_links.model_dump(mode="json"),
                        "content_list": unified.model_dump(mode="json") if unified else None,
                    }
            if save is not None and save.oxr is None and payload.get("markdown") != save.markdown:
                snapshot = None
            if save is not None and (
                payload.get("markdown") != save.markdown or payload.get("molecule_links") != snapshot
            ):
                artifact = await create_version(
                    sql,
                    user_id=user,
                    scope_id=document,
                    artifact_type=SAR_ARTIFACT_TYPE,
                    target_ref=block_ref,
                    work_unit_key=work_key,
                    payload={
                        "markdown": save.markdown,
                        "classification_id": classification_id,
                        "source": source,
                        "molecule_links": snapshot,
                    },
                    status="needs_review",
                )
            if artifact is None:
                return None
            markdown = (artifact.payload or {}).get("markdown")
            if not isinstance(markdown, str) or not markdown.strip():
                raise ClassificationError("RESULT_CORRUPT", "已保存的 SAR 表预览缺少 Markdown", 500)
            links = None
            content_list = None
            if snapshot is not None:
                if snapshot["catalog_fingerprint"] == fingerprint:
                    links = SarMoleculeLinks.model_validate(snapshot["result"])
                    content_list = (
                        OxrImageResult.model_validate(snapshot["content_list"])
                        if snapshot.get("content_list") is not None
                        else None
                    )
                else:
                    links = SarMoleculeLinks(status="stale")
            preview = SarTablePreview(
                artifact_id=artifact.id, markdown=markdown, molecule_links=links, content_list=content_list
            )
    except IntegrityError as exc:
        raise ClassificationError("RESULT_CONFLICT", "SAR 表预览正在被更新，请重试", 409) from exc

    if export_requested and pdf_directory is not None:
        try:
            await _write_sar_files(
                export_targets,
                pdf_directory,
                block_ref=block_ref,
                artifact_id=preview.artifact_id,
                markdown=preview.markdown,
                content_list=snapshot.get("content_list") if snapshot is not None else None,
            )
        except OSError as exc:
            raise ClassificationError(
                "FIGURE_EXPORT_FAILED", "SAR 表预览已保存到数据库，图表文件写入失败，请重试导入", 503
            ) from exc
    return preview


async def _write_sar_files(
    targets: tuple[DocumentStore, ...],
    pdf_directory: str,
    *,
    block_ref: str,
    artifact_id: str,
    markdown: str,
    content_list: Any,
) -> tuple[str, ...]:
    region = re.fullmatch(r"blk:([0-9]{1,6}):([0-9]{1,6})", block_ref)
    if region is None:
        raise ClassificationError("RESULT_CORRUPT", "SAR 表产物缺少有效的图表区域", 500)
    files = {"markdown.md": markdown.encode("utf-8")}
    if content_list is not None:
        files["content_list.json"] = orjson.dumps(content_list, option=orjson.OPT_INDENT_2)
    return await write_figure_result(
        targets,
        pdf_directory,
        page_number=int(region[1]) + 1,
        region_number=int(region[2]),
        artifact_id=artifact_id,
        files=files,
    )


async def export_sar_table_artifact(
    db: Database, targets: tuple[DocumentStore, ...], artifact_id: str, *, user_id: str
) -> tuple[str, ...]:
    """Mirror an already saved SAR preview, including historical versions."""
    async with db.session(user_id) as sql:
        record = (
            await sql.execute(
                select(ArtifactRow, DocumentRow.sha256)
                .join(DocumentRow, ArtifactRow.scope_id == DocumentRow.id)
                .where(
                    ArtifactRow.id == artifact_id,
                    ArtifactRow.user_id == user_id,
                    ArtifactRow.artifact_type == SAR_ARTIFACT_TYPE,
                    DocumentRow.user_id == user_id,
                )
            )
        ).one_or_none()
    if record is None:
        raise ClassificationError("NOT_FOUND", "找不到与 PDF 绑定的 SAR 表产物", 404)
    artifact, pdf_sha256 = record
    payload = artifact.payload or {}
    source = payload.get("source")
    markdown = payload.get("markdown")
    if (
        not isinstance(source, dict)
        or source.get("block_ref") != artifact.target_ref
        or not isinstance(markdown, str)
        or not markdown.strip()
    ):
        raise ClassificationError("RESULT_CORRUPT", "SAR 表产物缺少有效的来源或 Markdown", 500)
    snapshot = payload.get("molecule_links") or {}
    return await _write_sar_files(
        targets,
        pdf_sha256[:16],
        block_ref=artifact.target_ref,
        artifact_id=artifact.id,
        markdown=markdown,
        content_list=snapshot.get("content_list"),
    )
