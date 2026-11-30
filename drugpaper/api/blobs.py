"""Blob 代理：`POST /blobs` 上传、`GET /blobs/{ref}` 下载（不暴露本地路径）。"""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field

from drugpaper.api.deps import ServicesDep
from drugpaper.api.errors import ApiError, ErrorResponse
from drugpaper.api.principal import UserIdDep
from drugpaper.storage.base import BlobNotFound, is_valid_ref, sniff_content_type

router = APIRouter(tags=["blobs"], responses={404: {"model": ErrorResponse}})

# 测试阶段的上传上限；生产应改为按配置或反向代理限制。
MAX_UPLOAD_BYTES = 200 * 1024 * 1024
# 允许上传的类型：PDF 原件、图像（供 Skill 直接使用）和文本/JSON（便于灌入测试材料）。
ALLOWED_UPLOAD_TYPES = frozenset(
    {"application/pdf", "image/png", "image/jpeg", "image/gif", "image/webp", "application/json"}
)


class UploadedBlob(BaseModel):
    blob_ref: str = Field(description="内容 SHA-256（64 位十六进制），后续所有引用都用它")
    bytes: int
    content_type: str
    url: str = Field(description="下载地址（`GET /api/v1/blobs/{ref}`）")


@router.post("/blobs", response_model=UploadedBlob, status_code=201)
async def put_blob(request: Request, sv: ServicesDep, user_id: UserIdDep) -> UploadedBlob:
    data = await request.body()
    if not data:
        raise ApiError(400, "EMPTY_BODY", "请求体为空")
    if len(data) > MAX_UPLOAD_BYTES:
        raise ApiError(413, "PAYLOAD_TOO_LARGE", f"上传内容超过 {MAX_UPLOAD_BYTES} 字节")
    content_type = sniff_content_type(data)
    if content_type not in ALLOWED_UPLOAD_TYPES:
        raise ApiError(
            415, "UNSUPPORTED_TYPE", f"不支持的内容类型：{content_type}", content_type=content_type
        )
    ref = await sv.store_for(user_id).put(data, content_type)
    return UploadedBlob(
        blob_ref=ref,
        bytes=len(data),
        content_type=content_type,
        url=f"/api/v1/blobs/{ref}",
    )


@router.get("/blobs/{ref}", response_class=Response)
async def get_blob(sv: ServicesDep, user_id: UserIdDep, ref: str) -> Response:
    if not is_valid_ref(ref):
        raise ApiError(400, "BAD_REF", "blob_ref 必须为 64 位十六进制 sha256")
    try:
        data = await sv.store_for(user_id).get(ref)
    except BlobNotFound as e:
        raise ApiError(404, "NOT_FOUND", f"blob 不存在：{ref}") from e
    return Response(
        data,
        media_type=sniff_content_type(data),
        headers={"Cache-Control": "private, max-age=31536000, immutable", "ETag": f'"{ref}"'},
    )
