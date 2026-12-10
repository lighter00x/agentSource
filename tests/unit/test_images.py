"""图像输入链路：网关显式拒绝未解析 blob_ref、运行时解析、load_image 注入、checkpoint 不含字节。"""

from __future__ import annotations

import base64
import json
from typing import Any

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from drugpaper.agent.config import AgentConfig
from drugpaper.agent.images import BlobStoreImageResolver
from drugpaper.agent.runtime import AgentRuntime
from drugpaper.agent.state import AgentAnswer, Budget
from drugpaper.gateway.base import (
    ChatRequest,
    ChatResponse,
    ImagePart,
    Message,
    ModelBadResponse,
    ModelUnavailable,
    TextPart,
    ToolCall,
    Usage,
)
from drugpaper.gateway.openai_compat import (
    _map_error,
    _message_to_openai,
    _parse_hermes_tool_calls,
)
from drugpaper.storage.base import sha256_hex
from drugpaper.storage.memory import MemoryBlobStore
from drugpaper.tools.images import image_from_tool_result, load_image_tool
from drugpaper.tools.protocol import ToolContext, ToolResult
from drugpaper.tools.registry import ToolRegistry

# 1x1 PNG
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
)
PNG_REF = sha256_hex(PNG)
NOT_IMAGE = b"just text"
NOT_IMAGE_REF = sha256_hex(NOT_IMAGE)


class Trace:
    def __init__(self) -> None:
        self.events: list[tuple[str, str, dict[str, Any]]] = []

    def event(self, run_id: str, kind: str, payload: dict[str, Any]) -> None:
        self.events.append((run_id, kind, payload))


class RecordingModel:
    """按脚本返回响应，并记录每次收到的请求。"""

    def __init__(self, responses: list[ChatResponse]) -> None:
        self.responses = responses
        self.requests: list[ChatRequest] = []

    async def chat(self, req: ChatRequest, *, task: str = "default") -> ChatResponse:
        self.requests.append(req)
        return self.responses[min(len(self.requests) - 1, len(self.responses) - 1)]


def _submit(answer: str) -> ChatResponse:
    return ChatResponse(
        tool_calls=[ToolCall(id="sub", name="submit_answer", arguments={"answer": answer})],
        usage=Usage(input_tokens=1, output_tokens=1),
        model="fake",
    )


def _load_image_call(ref: str = PNG_REF) -> ChatResponse:
    return ChatResponse(
        tool_calls=[ToolCall(id="li", name="load_image", arguments={"blob_ref": ref})],
        usage=Usage(input_tokens=1, output_tokens=1),
        model="fake",
    )


def _runtime(
    model: Any,
    blobs: MemoryBlobStore,
    *,
    with_resolver: bool = True,
    checkpointer: InMemorySaver | None = None,
) -> AgentRuntime:
    registry = ToolRegistry([load_image_tool(lambda _u: blobs)])
    return AgentRuntime(
        AgentConfig(
            name="viewer",
            system_prompt="看图",
            toolset=_StaticNames(registry, ["load_image"]),
            answer_model=AgentAnswer,
            budget=Budget(max_steps=4, max_model_calls=6, max_tool_calls=4),
        ),
        model=model,
        registry=registry,
        tracer=Trace(),
        checkpointer=checkpointer,
        image_resolver=BlobStoreImageResolver(lambda _u: blobs) if with_resolver else None,
    )


class _StaticNames:
    """只开放固定工具名的 Toolset；从 registry 取真实 Tool 以便生成 Schema 和通过白名单。"""

    def __init__(self, registry: ToolRegistry, names: list[str]) -> None:
        self.registry = registry
        self.names = names

    def tools_for(self, state: Any) -> list[Any]:
        return [self.registry.get(n) for n in self.names]


def _images_in(req: ChatRequest) -> list[ImagePart]:
    return [
        p for m in req.messages if isinstance(m.content, list) for p in m.content if isinstance(p, ImagePart)
    ]


# ---------------------------------------------------------------- 网关


def test_gateway_rejects_unresolved_blob_ref() -> None:
    """网关不访问存储：未解析的 blob_ref 显式报错，不再回退到文件路径。"""
    msg = Message(role="user", content=[TextPart(text="hi"), ImagePart(blob_ref=PNG_REF)])
    with pytest.raises(ValueError, match="未解析为 data_b64"):
        _message_to_openai(msg)


def test_gateway_accepts_data_b64() -> None:
    msg = Message(role="user", content=[ImagePart(data_b64=base64.b64encode(PNG).decode(), mime="image/png")])
    out = _message_to_openai(msg)
    assert out["content"][0]["type"] == "image_url"
    assert out["content"][0]["image_url"]["url"].startswith("data:image/png;base64,")


# ---------------------------------------------------------------- load_image 工具


async def test_load_image_tool_returns_metadata_only() -> None:
    blobs = MemoryBlobStore()
    await blobs.put(PNG)
    tool = load_image_tool(lambda _u: blobs)
    registry = ToolRegistry([tool])
    ctx = ToolContext(run_id="r", trace_id="t")
    result = await registry.invoke(ctx, ToolCall(id="c", name="load_image", arguments={"blob_ref": PNG_REF}))
    assert result.ok, result.error
    assert result.data is not None
    # 工具结果里只有元数据，没有字节
    assert result.data["image"] == {"blob_ref": PNG_REF, "mime": "image/png"}
    assert "data_b64" not in json.dumps(result.data)
    assert result.refs == [PNG_REF]
    img = image_from_tool_result("load_image", result)
    assert img is not None and img.blob_ref == PNG_REF and img.data_b64 is None


async def test_load_image_rejects_missing_and_non_image() -> None:
    blobs = MemoryBlobStore()
    await blobs.put(NOT_IMAGE)
    registry = ToolRegistry([load_image_tool(lambda _u: blobs)])
    ctx = ToolContext(run_id="r", trace_id="t")
    missing = await registry.invoke(
        ctx, ToolCall(id="c1", name="load_image", arguments={"blob_ref": "0" * 64})
    )
    assert missing.ok is False and "不存在" in (missing.error or "")
    not_image = await registry.invoke(
        ctx, ToolCall(id="c2", name="load_image", arguments={"blob_ref": NOT_IMAGE_REF})
    )
    assert not_image.ok is False and "不是受支持的图像" in (not_image.error or "")


def test_image_from_tool_result_rejects_tampered_or_foreign() -> None:
    # 不是 load_image 的结果
    assert (
        image_from_tool_result(
            "echo", ToolResult(ok=True, data={"image": {"blob_ref": PNG_REF, "mime": "image/png"}})
        )
        is None
    )
    # 失败结果
    assert image_from_tool_result("load_image", ToolResult(ok=False, error="x")) is None
    # 非法 ref
    assert (
        image_from_tool_result(
            "load_image", ToolResult(ok=True, data={"image": {"blob_ref": "nothex", "mime": "image/png"}})
        )
        is None
    )
    # 非图像 MIME
    assert (
        image_from_tool_result(
            "load_image",
            ToolResult(ok=True, data={"image": {"blob_ref": PNG_REF, "mime": "application/pdf"}}),
        )
        is None
    )


# ---------------------------------------------------------------- 运行时：首轮图像输入


async def test_first_turn_image_is_resolved_before_model_and_not_stored() -> None:
    """首轮带 ImagePart(blob_ref)：模型收到 data_b64；state / checkpoint 里只有 blob_ref。"""
    blobs = MemoryBlobStore()
    await blobs.put(PNG)
    model = RecordingModel([_submit("看到了")])
    saver = InMemorySaver()
    rt = _runtime(model, blobs, checkpointer=saver)

    result = await rt.run(
        [TextPart(text="这是什么"), ImagePart(blob_ref=PNG_REF, mime="image/png")],
        ToolContext(run_id="r1", trace_id="t1"),
    )
    assert result.stop_reason == "answered"
    assert result.answer["answer"] == "看到了"

    sent = model.requests[0]
    imgs = _images_in(sent)
    assert len(imgs) == 1
    assert imgs[0].data_b64 == base64.b64encode(PNG).decode()  # 发出去的有字节
    assert imgs[0].blob_ref == PNG_REF  # 引用保留

    # checkpoint 里不能有字节
    snap = await rt._graph.aget_state({"configurable": {"thread_id": "r1"}})
    dumped = json.dumps(snap.values, default=str)
    assert imgs[0].data_b64 not in dumped
    assert PNG_REF in dumped


async def test_unresolved_blob_ref_without_resolver_fails_explicitly() -> None:
    """没配 resolver 且有 blob_ref：不会静默丢图，而是显式失败（这里由 RecordingModel 不报错——
    真实网关会报错；我们断言请求里 blob_ref 仍未解析、data_b64 为空）。"""
    blobs = MemoryBlobStore()
    await blobs.put(PNG)
    model = RecordingModel([_submit("x")])
    rt = _runtime(model, blobs, with_resolver=False)
    await rt.run([ImagePart(blob_ref=PNG_REF)], ToolContext(run_id="r2", trace_id="t2"))
    imgs = _images_in(model.requests[0])
    assert imgs[0].blob_ref == PNG_REF and imgs[0].data_b64 is None


async def test_resolver_failure_becomes_explicit_model_error() -> None:
    """blob 不存在：解析失败转为模型调用失败，运行结果显式 error。"""
    blobs = MemoryBlobStore()  # 空
    model = RecordingModel([_submit("x")])
    rt = _runtime(model, blobs)
    result = await rt.run([ImagePart(blob_ref=PNG_REF)], ToolContext(run_id="r3", trace_id="t3"))
    assert result.stop_reason == "error"
    assert "解析失败" in (result.error or "")
    assert model.requests == []  # 没有把带未解析图像的请求发给模型


# ---------------------------------------------------------------- 运行时：load_image 注入


async def test_load_image_appends_image_message_after_tool_result() -> None:
    """模型调 load_image → tool 结果（字符串）→ 紧跟一条带 ImagePart 的 user 消息。"""
    blobs = MemoryBlobStore()
    await blobs.put(PNG)
    model = RecordingModel([_load_image_call(), _submit("图里有东西")])
    saver = InMemorySaver()
    rt = _runtime(model, blobs, checkpointer=saver)

    result = await rt.run("看看这张图", ToolContext(run_id="r4", trace_id="t4"))
    assert result.stop_reason == "answered"

    # 第二次请求（提交答案那次）里：有 tool 消息，后面紧跟带图像的 user 消息
    second = model.requests[1]
    roles = [m.role for m in second.messages]
    assert "tool" in roles
    tool_idx = roles.index("tool")
    after = second.messages[tool_idx + 1]
    assert after.role == "user"
    assert isinstance(after.content, list)
    imgs = _images_in(second)
    assert len(imgs) == 1 and imgs[0].data_b64 == base64.b64encode(PNG).decode()

    # 第二次请求里 tool 消息内容不含字节
    tool_msg = second.messages[tool_idx]
    assert isinstance(tool_msg.content, str) and "data_b64" not in tool_msg.content

    # checkpoint：有 ImagePart 且只有 blob_ref
    snap = await rt._graph.aget_state({"configurable": {"thread_id": "r4"}})
    dumped = json.dumps(snap.values, default=str)
    assert PNG_REF in dumped and imgs[0].data_b64 not in dumped


async def test_load_image_failure_does_not_inject_image() -> None:
    """load_image 失败（blob 不存在）时只有 tool 错误消息，不追加图像。"""
    blobs = MemoryBlobStore()
    model = RecordingModel([_load_image_call("0" * 64), _submit("加载失败")])
    rt = _runtime(model, blobs)
    result = await rt.run("看图", ToolContext(run_id="r5", trace_id="t5"))
    assert result.stop_reason == "answered"
    second = model.requests[1]
    assert _images_in(second) == []
    roles = [m.role for m in second.messages]
    assert roles.count("tool") == 1
    # tool 失败消息是最后一条：没有追加多余的 user 图像消息
    assert roles[-1] == "tool"
    assert "不存在" in (second.messages[-1].text() or "")


# ---------------------------------------------------------------- Hermes 文本工具调用


def test_parse_hermes_tool_calls_basic() -> None:
    """Qwen 系模型在端点未配工具解析器时把调用当文本输出；必须解析成结构化 ToolCall。"""
    text = "<function=load_image>\n<parameter=blob_ref>\n" + "a" * 64 + "\n</parameter>\n</function>"
    calls = _parse_hermes_tool_calls(text)
    assert len(calls) == 1
    assert calls[0].name == "load_image"
    assert calls[0].arguments == {"blob_ref": "a" * 64}
    assert calls[0].arguments_error is None


def test_parse_hermes_tool_calls_json_and_multiple() -> None:
    text = (
        '<function=search>\n<parameter=query>\n"figure 3"\n</parameter>\n<parameter=limit>\n5\n</parameter>\n</function>'
        "<function=other>\n<parameter=x>\n[1, 2]\n</parameter>\n</function>"
    )
    calls = _parse_hermes_tool_calls(text)
    assert [c.name for c in calls] == ["search", "other"]
    assert calls[0].arguments == {"query": "figure 3", "limit": 5}  # JSON 解析后的类型
    assert calls[1].arguments == {"x": [1, 2]}


def test_parse_hermes_tool_calls_ignores_plain_text() -> None:
    assert _parse_hermes_tool_calls("这是一段普通回答，没有工具调用。") == []


# ---------------------------------------------------------------- 上游错误分类


def test_upstream_timeout_is_retryable() -> None:
    """网关把上游超时包在 HTTP 200 的 SSE 错误里；必须归为可重试，才能回退到候选模型。"""
    import httpx2
    import openai

    req = httpx2.Request("POST", "http://x/v1/responses")
    e = openai.APIError(
        "Upstream request timed out.", req, body={"error": {"message": "Upstream request timed out."}}
    )
    mapped = _map_error(e)
    assert isinstance(mapped, ModelUnavailable)
    assert mapped.retryable is True


def test_arbitrary_api_error_is_not_retryable() -> None:
    import httpx2
    import openai

    req = httpx2.Request("POST", "http://x/v1/responses")
    mapped = _map_error(openai.APIError("something weird happened", req, body=None))
    assert isinstance(mapped, ModelBadResponse)
    assert mapped.retryable is False


def test_explicit_tool_context_image_contract() -> None:
    data = {"context_image": True, "image": {"blob_ref": PNG_REF, "mime": "image/png"}}
    part = image_from_tool_result("select_region", ToolResult(ok=True, data=data, refs=[PNG_REF]))
    assert part is not None and part.blob_ref == PNG_REF
    # 无显式声明时不能靠随意的image字段注入图像。
    assert (
        image_from_tool_result(
            "select_region", ToolResult(ok=True, data={"image": data["image"]}, refs=[PNG_REF])
        )
        is None
    )
    with pytest.raises(ValueError, match="refs"):
        image_from_tool_result("select_region", ToolResult(ok=True, data=data))
    with pytest.raises(ValueError, match="MIME"):
        image_from_tool_result(
            "select_region",
            ToolResult(
                ok=True,
                data={"context_image": True, "image": {"blob_ref": PNG_REF, "mime": "text/plain"}},
                refs=[PNG_REF],
            ),
        )
