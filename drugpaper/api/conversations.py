"""会话（conversation）API：创建、详情、重命名、删除、消息列表与发送。"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Query
from pydantic import BaseModel, Field

from drugpaper.api.deps import ServicesDep
from drugpaper.api.errors import ApiError, ErrorResponse
from drugpaper.api.principal import UserIdDep
from drugpaper.conversations.service import (
    ConversationError,
    conversation_dict,
    message_dict,
)
from drugpaper.gateway.base import ContentPart, ImagePart, TextPart

router = APIRouter(
    tags=["conversations"],
    responses={404: {"model": ErrorResponse}, 409: {"model": ErrorResponse}},
)


class CreateConversationRequest(BaseModel):
    workspace_id: str | None = None
    title: str | None = None


class RenameConversationRequest(BaseModel):
    title: str = Field(min_length=1, max_length=255)


class SendMessageRequest(BaseModel):
    content: str = Field(min_length=1)
    # 可选：随消息一起送入模型的图像（BlobStore 内容引用）。
    image_blob_refs: list[str] = Field(default_factory=list, max_length=16)


def _translate(exc: ConversationError) -> ApiError:
    return ApiError(exc.status, exc.code, str(exc))


@router.post("/conversations", status_code=201)
async def create_conversation(
    body: CreateConversationRequest, services: ServicesDep, user_id: UserIdDep
) -> dict[str, Any]:
    try:
        conv = await services.conversations().create_conversation(
            workspace_id=body.workspace_id, user_id=user_id, title=body.title
        )
    except ConversationError as exc:
        raise _translate(exc) from exc
    return conversation_dict(conv)


@router.get("/conversations/{conversation_id}")
async def get_conversation(conversation_id: str, services: ServicesDep, user_id: UserIdDep) -> dict[str, Any]:
    try:
        conv = await services.conversations().get_conversation(conversation_id, user_id=user_id)
    except ConversationError as exc:
        raise _translate(exc) from exc
    return conversation_dict(conv)


@router.patch("/conversations/{conversation_id}")
async def rename_conversation(
    conversation_id: str, body: RenameConversationRequest, services: ServicesDep, user_id: UserIdDep
) -> dict[str, Any]:
    try:
        conv = await services.conversations().rename_conversation(
            conversation_id, body.title, user_id=user_id
        )
    except ConversationError as exc:
        raise _translate(exc) from exc
    return conversation_dict(conv)


@router.delete("/conversations/{conversation_id}", status_code=204)
async def delete_conversation(conversation_id: str, services: ServicesDep, user_id: UserIdDep) -> None:
    try:
        await services.conversations().delete_conversation(conversation_id, user_id=user_id)
    except ConversationError as exc:
        raise _translate(exc) from exc


@router.get("/conversations/{conversation_id}/messages")
async def list_messages(
    conversation_id: str,
    services: ServicesDep,
    user_id: UserIdDep,
    before: str | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> dict[str, Any]:
    try:
        rows = await services.conversations().list_messages(
            conversation_id, user_id=user_id, before=before, limit=limit
        )
    except ConversationError as exc:
        raise _translate(exc) from exc
    return {"messages": [message_dict(r) for r in rows]}


@router.post("/conversations/{conversation_id}/messages", status_code=201)
async def send_message(
    conversation_id: str,
    body: SendMessageRequest,
    services: ServicesDep,
    user_id: UserIdDep,
) -> dict[str, Any]:
    """发送一条用户消息并同步跑一轮 Agent，返回完整 assistant 消息。

    非流式闭环（SSE 流式在后续阶段接入）：同一会话已有进行中的回复时返回 409。
    多轮历史通过 ``thread_id=conversation_id`` 在 LangGraph checkpoint 中累积。
    """
    conv_svc = services.conversations()
    try:
        scope_id = await conv_svc.conversation_scope_id(conversation_id, user_id=user_id)
        user_msg, assistant_msg = await conv_svc.begin_turn(
            conversation_id,
            body.content,
            user_id=user_id,
            image_blob_refs=body.image_blob_refs,
        )
    except ConversationError as exc:
        raise _translate(exc) from exc

    # 组装多模态首轮输入
    if body.image_blob_refs:
        user_input: str | list[ContentPart] = [
            TextPart(text=body.content),
            *(ImagePart(blob_ref=ref, mime="image/jpeg") for ref in body.image_blob_refs),
        ]
    else:
        user_input = body.content

    run_id: str | None = None
    error: str | None = None
    content = ""
    citations: list[Any] = []
    cancelled = False
    try:
        runner = await services.runner()
        # 绑定文档的会话用 doc_qa（开放 search_document / lookup_figure）；普通会话用 assistant。
        # 后续 Skill 补齐后两者可能收敛为同一 Agent，届时只改这里。
        agent_name = "doc_qa" if scope_id else "assistant"
        result = await runner.run(
            agent_name,
            user_input,
            user_id=user_id,
            scope_id=scope_id,
            thread_id=conversation_id,
        )
        run_id = result.run_id
        answer = result.answer
        content = str(answer.get("answer", "") if isinstance(answer, dict) else answer)
        citations = result.answer.get("citations", []) if isinstance(result.answer, dict) else []
        if result.stop_reason in ("error", "validation_failed") and not content:
            error = result.error or f"运行未成功：{result.stop_reason}"
    except Exception as exc:  # noqa: BLE001 - 运行失败必须落到消息状态
        error = f"{type(exc).__name__}: {exc}"

    try:
        row = await conv_svc.finish_turn(
            conversation_id,
            assistant_msg.id,
            user_id=user_id,
            content=content,
            citations=citations,
            run_id=run_id,
            error=error,
            cancelled=cancelled,
        )
    except ConversationError as exc:
        raise _translate(exc) from exc
    return {"user_message": message_dict(user_msg), "assistant_message": message_dict(row)}
