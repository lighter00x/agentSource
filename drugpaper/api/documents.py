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


@router.post("/documents/{document_id}/parse", status_code=202)
async def parse_document(services: ServicesDep, user_id: UserIdDep, document_id: str) -> dict[str, Any]:
    """触发后台解析。已在解析中返回 409。已解析过的文档可重新解析（覆盖结果）。"""
    try:
        row = await services.documents().start_parse(document_id, user_id=user_id)
    except DocumentError as exc:
        raise _translate(exc) from exc
    return to_dict(row)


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
