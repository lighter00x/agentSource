"""ModelClient 协议、请求/响应模型与类型化异常。

所有模型调用方只依赖本模块；P1 的唯一实现是 `openai_compat.OpenAICompatClient`，
P3 起按任务名路由，P7 由模型网关实现同一协议。
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field


class TextPart(BaseModel):
    type: Literal["text"] = "text"
    text: str


class ImagePart(BaseModel):
    """图像内容。``blob_ref`` 是 BlobStore 内容引用，只作为 checkpoint / 消息里的稳定标识；
    到达网关前必须由运行时（``agent.runtime`` 的 ImageResolver）解析为 ``data_b64``。"""

    type: Literal["image"] = "image"
    blob_ref: str | None = None
    data_b64: str | None = None
    mime: str = "image/png"


ContentPart = TextPart | ImagePart


class ToolCall(BaseModel):
    id: str
    name: str
    arguments: dict[str, Any] = Field(default_factory=dict)  # 已解析的 JSON
    # 模型给出的参数不是合法 JSON 时：arguments 为空，保留原文并记录错误，交给运行时反馈给模型
    raw_arguments: str | None = None
    arguments_error: str | None = None


class Message(BaseModel):
    role: Literal["system", "user", "assistant", "tool"]
    content: str | list[ContentPart] | None = None
    tool_calls: list[ToolCall] = Field(default_factory=list)
    tool_call_id: str | None = None  # role=tool 时必填
    name: str | None = None
    response_items: list[dict[str, Any]] = Field(default_factory=list)

    def text(self) -> str:
        """纯文本视图（忽略图像部分）。"""
        if self.content is None:
            return ""
        if isinstance(self.content, str):
            return self.content
        return "".join(p.text for p in self.content if isinstance(p, TextPart))


class ToolSchema(BaseModel):
    name: str
    description: str
    parameters: dict[str, Any]  # JSON Schema


class Usage(BaseModel):
    input_tokens: int = 0
    output_tokens: int = 0
    image_count: int = 0
    cached_tokens: int = 0
    cached_tokens_reported: bool = False

    def __add__(self, other: Usage) -> Usage:
        return Usage(
            input_tokens=self.input_tokens + other.input_tokens,
            output_tokens=self.output_tokens + other.output_tokens,
            image_count=self.image_count + other.image_count,
            cached_tokens=self.cached_tokens + other.cached_tokens,
            cached_tokens_reported=self.cached_tokens_reported or other.cached_tokens_reported,
        )


class ChatRequest(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    messages: list[Message]
    tools: list[ToolSchema] = Field(default_factory=list)
    response_schema: type[BaseModel] | None = None
    temperature: float = 0.0
    max_tokens: int = 2048
    timeout_s: float = 60
    thinking: bool = False
    session_id: str | None = Field(default=None, min_length=1, max_length=256, pattern=r"^[A-Za-z0-9_.:-]+$")
    thread_id: str | None = Field(default=None, min_length=1, max_length=256, pattern=r"^[A-Za-z0-9_.:-]+$")
    prompt_cache_key: str | None = Field(
        default=None, min_length=1, max_length=256, pattern=r"^[A-Za-z0-9_.:-]+$"
    )


class ChatResponse(BaseModel):
    content: str | None = None
    tool_calls: list[ToolCall] = Field(default_factory=list)
    parsed: BaseModel | None = None  # response_schema 解析结果
    usage: Usage = Field(default_factory=Usage)
    model: str = ""
    latency_ms: int = 0
    response_items: list[dict[str, Any]] = Field(default_factory=list)
    request_identity: dict[str, str] = Field(default_factory=dict)


# ---------------------------------------------------------------- 流式事件


class StreamDelta(BaseModel):
    """模型文本增量（未清洗 think 块；最终 ChatResponse.content 才做 _THINK_RE 清理）。"""

    type: Literal["delta"] = "delta"
    text: str


class StreamToolCall(BaseModel):
    """一个已累积完整的工具调用（含 Hermes 文本兜底解析出的调用）。"""

    type: Literal["tool_call"] = "tool_call"
    call: ToolCall


class StreamFinal(BaseModel):
    """流末的完整响应，与 chat() 的 ChatResponse 等价（parsed 除外，由调用方决定是否解析）。"""

    type: Literal["final"] = "final"
    response: ChatResponse


StreamEvent = StreamDelta | StreamToolCall | StreamFinal


# ------------------------------------------------------------------ 异常


class ModelError(Exception):
    """模型调用失败的基类。retryable 表示同一端点值得重试。"""

    retryable: bool = False

    def __init__(self, message: str = "", *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class ModelTimeout(ModelError):
    retryable = True


class RateLimited(ModelError):
    retryable = True


class ModelBadResponse(ModelError):
    """4xx（429 除外）或响应无法解析。"""


class SchemaViolation(ModelError):
    def __init__(self, raw: str, errors: list[str]) -> None:
        super().__init__("结构化输出不符合 Schema：" + "; ".join(errors[:5]))
        self.raw = raw
        self.errors = errors


class ModelUnavailable(ModelError):
    """服务端 5xx、连接失败等。重试耗尽后仍以该类型抛出。"""

    retryable = True


class ModelClient(Protocol):
    async def chat(self, req: ChatRequest, *, task: str = "default") -> ChatResponse:
        """task 参数 P1 忽略；P3 起用于按任务路由，P7 由网关解析到阶段和模型。"""
        ...

    def chat_stream(self, req: ChatRequest, *, task: str = "default") -> AsyncIterator[StreamEvent]:
        """流式变体：delta 文本增量 → tool_call 完整调用 → final 完整响应。

        实现必须保证事件顺序（tool_call 先于 final）；未实现时调用方应回退 chat()。
        """
        ...
