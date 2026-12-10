"""会话（conversation）API：创建、详情、重命名、删除、消息列表、发送（SSE / 非流式）与取消。"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import suppress
from typing import Annotated, Any

from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, Field, model_validator

from drugpaper.agent.interfaces import StreamCallback
from drugpaper.api.deps import ServicesDep
from drugpaper.api.errors import ApiError, ErrorResponse
from drugpaper.api.principal import UserIdDep
from drugpaper.conversations.service import (
    ConversationError,
    conversation_dict,
    message_dict,
)
from drugpaper.conversations.text_context import MAX_TEXT_CONTEXT_CHARS, TextContext, text_context_input
from drugpaper.domain.ids import new_id
from drugpaper.gateway.base import ContentPart, ImagePart, TextPart, ToolCall
from drugpaper.services import RunningTurn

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
    # 可选：附加上下文文本（如前端生成的分子摘要）。后端只拼接不解释内容：
    # 拼接进送模型的 user_input（进 checkpoint 多轮历史），messages 表落库 content
    # 保持用户原文（前端气泡展示原文，不含注入文本）。
    context_note: str | None = Field(default=None, max_length=8000)
    text_contexts: list[TextContext] = Field(default_factory=list, max_length=16)

    @model_validator(mode="after")
    def check_text_budget(self) -> SendMessageRequest:
        if sum(len(item.text) for item in self.text_contexts) > MAX_TEXT_CONTEXT_CHARS:
            raise ValueError("文本上下文总计不能超过32000字符，请减少所选内容")
        if any(not item.text.strip() for item in self.text_contexts):
            raise ValueError("文本上下文不能为空白")
        return self


def _translate(exc: ConversationError) -> ApiError:
    return ApiError(exc.status, exc.code, str(exc))


# ---------------------------------------------------------------- SSE 辅助


def _sse(event: str, data: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False, default=str)}\n\n"


def _args_summary(call: ToolCall) -> str:
    text = (
        call.raw_arguments
        if call.arguments_error and call.raw_arguments
        else json.dumps(call.arguments, ensure_ascii=False)
    )
    return text[:120]


class _QueueStreamCallback(StreamCallback):
    """把运行时流式回调转成 (event, data) 队列项；全部同步 put_nowait，节点内无额外 await。

    ``explore.*`` 五方法覆盖协议默认空体：子 agent（探索）过程经同一队列直达 SSE 流；
    未覆盖的宿主（如测试 Fake）继承协议即得默认空实现，行为零改动。
    """

    def __init__(self, q: asyncio.Queue[tuple[str, dict[str, Any]] | None]) -> None:
        self.q = q

    def on_token(self, delta: str) -> None:
        self.q.put_nowait(("token", {"delta": delta}))

    def on_tool_start(self, call: ToolCall) -> None:
        self.q.put_nowait(
            ("tool.start", {"call_id": call.id, "name": call.name, "args_summary": _args_summary(call)})
        )

    def on_tool_end(self, call: ToolCall, *, ok: bool, refs_count: int) -> None:
        self.q.put_nowait(
            ("tool.end", {"call_id": call.id, "name": call.name, "ok": ok, "refs_count": refs_count})
        )

    def on_explore_start(self, explore_id: str, query: str) -> None:
        self.q.put_nowait(("explore.start", {"explore_id": explore_id, "query": query}))

    def on_explore_token(self, explore_id: str, delta: str) -> None:
        self.q.put_nowait(("explore.token", {"explore_id": explore_id, "delta": delta}))

    def on_explore_tool_start(self, explore_id: str, call_id: str, name: str, args_summary: str) -> None:
        self.q.put_nowait(
            (
                "explore.tool.start",
                {
                    "explore_id": explore_id,
                    "call_id": call_id,
                    "name": name,
                    "args_summary": args_summary,
                },
            )
        )

    def on_explore_tool_end(
        self, explore_id: str, call_id: str, name: str, ok: bool, refs_count: int
    ) -> None:
        self.q.put_nowait(
            (
                "explore.tool.end",
                {
                    "explore_id": explore_id,
                    "call_id": call_id,
                    "name": name,
                    "ok": ok,
                    "refs_count": refs_count,
                },
            )
        )

    def on_explore_end(
        self, explore_id: str, ok: bool, steps: int, conclusion: str, error: str | None
    ) -> None:
        self.q.put_nowait(
            (
                "explore.end",
                {
                    "explore_id": explore_id,
                    "ok": ok,
                    "steps": steps,
                    "conclusion": conclusion,
                    **({"error": error} if error else {}),
                },
            )
        )


# ---------------------------------------------------------------- CRUD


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


@router.get("/conversations")
async def list_conversations(
    services: ServicesDep,
    user_id: UserIdDep,
    limit: Annotated[int, Query(ge=1, le=500)] = 200,
) -> dict[str, Any]:
    """当前用户全部会话（updated_at 降序），前端按 workspace_id 分组渲染侧边栏。"""
    rows = await services.conversations().list_conversations(user_id=user_id, limit=limit)
    return {"conversations": [conversation_dict(r) for r in rows]}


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


# ---------------------------------------------------------------- 发送（SSE / 非流式）


@router.post("/conversations/{conversation_id}/messages")
async def send_message(
    conversation_id: str,
    body: SendMessageRequest,
    services: ServicesDep,
    user_id: UserIdDep,
    request: Request,
) -> Response:
    """发送一条用户消息并跑一轮 Agent。

    ``Accept: text/event-stream`` 时返回 SSE 流（事件序列见设计文档 §6.2）；
    否则同步返回完整结果（201 JSON）。同一会话已有进行中的回复时返回 409。
    多轮历史通过 ``thread_id=conversation_id`` 在 LangGraph checkpoint 中累积。
    """
    conv_svc = services.conversations()
    try:
        scope_id = await conv_svc.conversation_scope_id(conversation_id, user_id=user_id)
        if any(item.document_id != scope_id for item in body.text_contexts):
            raise ApiError(422, "CONTEXT_DOCUMENT_MISMATCH", "文本上下文必须属于当前会话绑定的文档")
        user_msg, assistant_msg = await conv_svc.begin_turn(
            conversation_id,
            body.content,
            user_id=user_id,
            image_blob_refs=body.image_blob_refs,
            text_contexts=[item.model_dump() for item in body.text_contexts],
        )
    except ConversationError as exc:
        raise _translate(exc) from exc

    # 组装多模态输入。context_note（若有）拼接进送模型的文本：后端零语义、只拼接；
    # content 保持用户原文；context_note 只进 checkpoint，text_contexts 另存消息附件快照。
    full_text = (
        body.content
        + (f"\n\n{body.context_note}" if body.context_note else "")
        + text_context_input(body.text_contexts)
    )
    if body.image_blob_refs:
        user_input: str | list[ContentPart] = [
            TextPart(text=full_text),
            *(ImagePart(blob_ref=ref, mime="image/jpeg") for ref in body.image_blob_refs),
        ]
    else:
        user_input = full_text

    if "text/event-stream" in (request.headers.get("accept") or ""):
        run_id = new_id("run")
        return StreamingResponse(
            _stream_turn(
                services,
                conv_svc,
                conversation_id,
                user_id,
                scope_id,
                user_input,
                user_msg,
                assistant_msg,
                run_id,
            ),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    # ---------------- 非流式路径 ----------------
    run_id = new_id("run")
    error: str | None = None
    content = ""
    citations: list[Any] = []
    result: Any = None  # runner.run 的返回；异常路径保持 None
    # 注册运行任务：cancel 端点能取消进行中的非流式轮次（否则只能动数据库，互斥被提前释放）
    current = asyncio.current_task()
    assert current is not None  # async 上下文内必有当前任务
    services.conversation_runs[conversation_id] = RunningTurn(
        task=current,
        user_id=user_id,
        assistant_message_id=assistant_msg.id,
    )
    try:
        runner = await services.runner()
        # 绑定文档的会话用 doc_qa（开放 search_document / lookup_figure）；普通会话用 assistant。
        agent_name = "doc_qa" if scope_id else "assistant"
        result = await runner.run(
            agent_name,
            user_input,
            user_id=user_id,
            scope_id=scope_id,
            thread_id=conversation_id,
            run_id=run_id,
        )
        answer = result.answer
        content = str(answer.get("answer", "") if isinstance(answer, dict) else answer)
        citations = result.answer.get("citations", []) if isinstance(result.answer, dict) else []
        if result.stop_reason in ("error", "validation_failed"):
            # 兜底答案也是失败：终态 error，content 保留兜底文本供前端展示
            error = result.error or f"运行未成功：{result.stop_reason}"
    except asyncio.CancelledError:
        with suppress(Exception):
            await conv_svc.finish_turn(
                conversation_id,
                assistant_msg.id,
                user_id=user_id,
                content="",
                run_id=run_id,
                error="用户取消",
                cancelled=True,
            )
        # 取消：清空 checkpoint（同 SSE 路径，见 _stream_turn 注释）
        with suppress(Exception):
            await services.purge_conversation_thread(conversation_id)
        raise
    except Exception as exc:  # noqa: BLE001 - 运行失败必须落到消息状态
        error = f"{type(exc).__name__}: {exc}"
        # runner.run 抛出异常：checkpoint 状态未知（可能含 pending 节点），
        # 清空以避免下一轮被 run() 的 pending 守卫拒绝；语义与 SSE 路径一致。
        with suppress(Exception):
            await services.purge_conversation_thread(conversation_id)
    finally:
        services.conversation_runs.pop(conversation_id, None)

    # stop_reason=error：节点异常可能残留 pending 节点，清空 checkpoint（与 SSE 路径一致）
    if result is not None and result.stop_reason == "error":
        with suppress(Exception):
            await services.purge_conversation_thread(conversation_id)
    try:
        row = await conv_svc.finish_turn(
            conversation_id,
            assistant_msg.id,
            user_id=user_id,
            content=content,
            citations=citations,
            run_id=run_id,
            error=error,
        )
    except ConversationError as exc:
        raise _translate(exc) from exc
    return JSONResponse(
        status_code=201,
        content={"user_message": message_dict(user_msg), "assistant_message": message_dict(row)},
    )


async def _stream_turn(
    services: Any,
    conv_svc: Any,
    conversation_id: str,
    user_id: str,
    scope_id: str | None,
    user_input: str | list[ContentPart],
    user_msg: Any,
    assistant_msg: Any,
    run_id: str,
) -> AsyncIterator[str]:
    """SSE 生成器：回调经队列转事件；客户端断开 / cancel 端点都会取消运行任务。"""
    q: asyncio.Queue[tuple[str, dict[str, Any]] | None] = asyncio.Queue()
    holder = {"finished": False}
    yield _sse(
        "message.start",
        {"user_message_id": user_msg.id, "assistant_message_id": assistant_msg.id, "run_id": run_id},
    )

    async def run_turn() -> None:
        try:
            runner = await services.runner()
            agent_name = "doc_qa" if scope_id else "assistant"
            result = await runner.run(
                agent_name,
                user_input,
                user_id=user_id,
                scope_id=scope_id,
                thread_id=conversation_id,
                run_id=run_id,
                stream=_QueueStreamCallback(q),
            )
            answer = result.answer
            content = str(answer.get("answer", "") if isinstance(answer, dict) else answer)
            citations = list(answer.get("citations", [])) if isinstance(answer, dict) else []
            # 运行失败（含兜底答案）：终态必须是 error，不能因有 fallback 文本就标 complete
            error = (
                result.error or f"运行未成功：{result.stop_reason}"
                if result.stop_reason in ("error", "validation_failed")
                else None
            )
            row = await conv_svc.finish_turn(
                conversation_id,
                assistant_msg.id,
                user_id=user_id,
                content=content,
                citations=citations,
                run_id=run_id,
                error=error,
            )
            holder["finished"] = True
            # 只有图完整到达 END 的终止（answered/budget_exhausted/validation_failed）才保留
            # checkpoint；stop_reason=error 来自节点异常，thread 可能残留 pending 节点，
            # 下一轮会被 run() 的 pending 守卫拒绝——必须清空（finally 统一处理）。
            if result.stop_reason != "error":
                holder["completed_normally"] = True
            if error is None:
                q.put_nowait(
                    (
                        "message.end",
                        {
                            "assistant_message": message_dict(row),
                            "citations": citations,
                            "usage": result.usage.model_dump(),
                            "stop_reason": result.stop_reason,
                        },
                    )
                )
            else:
                q.put_nowait(("error", {"message": error, "run_id": run_id}))
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - 失败必须进事件流并落库
            error = f"{type(exc).__name__}: {exc}"
            q.put_nowait(("error", {"message": error, "run_id": run_id}))
            try:
                await conv_svc.finish_turn(
                    conversation_id,
                    assistant_msg.id,
                    user_id=user_id,
                    content="",
                    run_id=run_id,
                    error=error,
                )
                holder["finished"] = True
            except Exception:  # noqa: BLE001 - 落库也失败时由生成器 finally 兜底
                pass
        finally:
            q.put_nowait(None)  # 任何退出路径都唤醒生成器

    task = asyncio.create_task(run_turn())
    services.conversation_runs[conversation_id] = RunningTurn(
        task=task, user_id=user_id, assistant_message_id=assistant_msg.id
    )
    try:
        while (item := await q.get()) is not None:
            yield _sse(*item)
        yield _sse("done", {})
    except asyncio.CancelledError:
        # 客户端断开：取消运行任务；NodeCancelledError 已被运行时还原为 CancelledError 上抛
        task.cancel()
        raise
    finally:
        services.conversation_runs.pop(conversation_id, None)
        # GeneratorExit（aclose）不经过 except 分支：这里统一守卫取消未完成的任务
        if not task.done() and not holder.get("completed_normally"):
            task.cancel()
        with suppress(asyncio.CancelledError, Exception):
            await task
        if not holder["finished"]:  # 安全网：run_turn 没能落库时兜底置 cancelled
            with suppress(Exception):
                await conv_svc.finish_turn(
                    conversation_id,
                    assistant_msg.id,
                    user_id=user_id,
                    content="",
                    run_id=run_id,
                    error="用户取消",
                    cancelled=True,
                )
        if not holder.get("completed_normally"):
            # 取消/断开：清空该会话的 checkpoint，否则 pending 节点会让下一轮
            # run() 从断点续跑旧流程（悬空 tool-call 违反消息成对协议）。
            # 展示历史在 messages 表不受影响；下一轮从全新上下文开始。
            await services.purge_conversation_thread(conversation_id)


# ---------------------------------------------------------------- 取消


@router.post("/conversations/{conversation_id}/cancel")
async def cancel_conversation(
    conversation_id: str, services: ServicesDep, user_id: UserIdDep
) -> dict[str, Any]:
    """取消当前运行中的回复。进程内有运行任务时取消它（SSE 流会随后收到 done）；
    没有时把数据库里悬挂的进行中消息直接置 cancelled（重启后兜底）。"""
    turn = services.conversation_runs.get(conversation_id)
    if turn is not None and turn.user_id == user_id:
        turn.task.cancel()
        return {"cancelled": True, "running": True}
    try:
        marked = await services.conversations().cancel_turn(conversation_id, user_id=user_id)
    except ConversationError as exc:
        raise _translate(exc) from exc
    return {"cancelled": marked, "running": False}
