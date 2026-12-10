"""文档 API：前端上传 PDF、查看列表与状态、触发解析。

解析是异步的：``POST /documents/{id}/parse`` 立即返回 ``parsing`` 状态，前端轮询
``GET /documents/{id}`` 直到 ``parsed`` 或 ``failed``。
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, File, Query, UploadFile

from drugpaper.api.deps import ServicesDep
from drugpaper.api.errors import ApiError, ErrorResponse
from drugpaper.api.principal import UserIdDep
from drugpaper.documents.service import DocumentError, to_dict

router = APIRouter(
    tags=["documents"],
    responses={404: {"model": ErrorResponse}, 409: {"model": ErrorResponse}},
)


def _translate(exc: DocumentError) -> ApiError:
    return ApiError(exc.status, exc.code, str(exc))


@router.post("/documents", status_code=201)
async def upload_document(
    services: ServicesDep,
    user_id: UserIdDep,
    file: Annotated[UploadFile, File(description="PDF 文件")],
) -> dict[str, Any]:
    """上传 PDF 并登记；同一用户重复上传相同内容返回已有记录。"""
    data = await file.read()
    try:
        row, created = await services.documents().upload(data, file.filename or "", user_id=user_id)
    except DocumentError as exc:
        raise _translate(exc) from exc
    return {"created": created, **to_dict(row)}


@router.get("/documents")
async def list_documents(
    services: ServicesDep,
    user_id: UserIdDep,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> dict[str, Any]:
    rows = await services.documents().list(user_id=user_id, limit=limit, offset=offset)
    return {"documents": [to_dict(r) for r in rows], "limit": limit, "offset": offset}


@router.get("/documents/{document_id}")
async def get_document(services: ServicesDep, user_id: UserIdDep, document_id: str) -> dict[str, Any]:
    """文档详情；``parsed`` 时附带 ``parse_result``（产物索引）。"""
    try:
        row = await services.documents().get(document_id, user_id=user_id)
    except DocumentError as exc:
        raise _translate(exc) from exc
    return to_dict(row, include_result=True)


@router.get("/documents/{document_id}/viewer")
async def get_document_viewer(services: ServicesDep, user_id: UserIdDep, document_id: str) -> dict[str, Any]:
    """查看器清单：渲染 PDF（``merged`` 默认渲染项 / ``origin`` 对照）+ 点击提取数据源
    （``layout_json``）+ 图片资产映射（``assets``：``path → blob``）。

    文件字节经 ``GET /blobs/{ref}`` 按用户隔离下载；本响应不含存储布局信息。
    未解析返回 409 ``NOT_PARSED``；缺少必需数据源返回 409 ``VIEWER_SOURCE_MISSING``。
    """
    try:
        return await services.documents().viewer_manifest(document_id, user_id=user_id)
    except DocumentError as exc:
        raise _translate(exc) from exc


@router.post("/documents/{document_id}/parse", status_code=202)
async def parse_document(services: ServicesDep, user_id: UserIdDep, document_id: str) -> dict[str, Any]:
    """触发后台解析。已在解析中返回 409。已解析过的文档可重新解析（覆盖结果）。

    重新解析会把分子流水线旧结果重置（解析成功后自动重跑分子流水线）。
    """
    try:
        row = await services.documents().start_parse(document_id, user_id=user_id)
    except DocumentError as exc:
        raise _translate(exc) from exc
    return to_dict(row)


@router.get("/documents/{document_id}/molecules")
async def get_document_molecules(
    services: ServicesDep, user_id: UserIdDep, document_id: str
) -> dict[str, Any]:
    """分子流水线结果：状态 + 树状 JSON（document → figures → molecules）+ 进度。

    ``molecular_status=none``（服务未配置）→ 200 且 ``result=null``；``running`` →
    200 已完成图的局部树 + ``progress``（前端轮询用）；``done``/``failed`` → 200 全量。
    未解析返回 409 ``NOT_PARSED``；不存在 / 跨用户返回 404。
    """
    try:
        return await services.molecular().result(document_id, user_id=user_id)
    except DocumentError as exc:
        raise _translate(exc) from exc


@router.post("/documents/{document_id}/molecules/rerun", status_code=202)
async def rerun_document_molecules(
    services: ServicesDep, user_id: UserIdDep, document_id: str
) -> dict[str, Any]:
    """手动重跑分子流水线（覆盖旧结果；存量文档的兜底入口）。

    已在 running → 409 ``ALREADY_RUNNING``；未 parsed → 409 ``NOT_PARSED``；
    服务未配置（YOLO_URL / MOLPARSER_URL 任一为空）→ 409 ``MOLECULAR_SERVICES_UNCONFIGURED``。
    """
    try:
        row = await services.molecular().rerun(document_id, user_id=user_id)
    except DocumentError as exc:
        raise _translate(exc) from exc
    return {
        "document_id": row.id,
        "molecular_status": row.molecular_status,
    }


@router.delete("/documents/{document_id}")
async def delete_document(services: ServicesDep, user_id: UserIdDep, document_id: str) -> dict[str, Any]:
    """删除文档及其全部派生数据（PDF blob、产物 blob、目录视图、记录）。

    文档若已绑定任务，级联删除该任务及其会话（FK ``ON DELETE CASCADE``）。
    只删除没有其他文档引用的 blob；返回实际删除的 blob 数。
    """
    try:
        removed = await services.documents().delete(document_id, user_id=user_id)
    except DocumentError as exc:
        raise _translate(exc) from exc
    return {"deleted": document_id, "blobs_removed": removed}
