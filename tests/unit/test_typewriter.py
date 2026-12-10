"""流式打字机：submit_answer 的 answer 字段增量提取与两条流式路径的透出。"""

from __future__ import annotations

from typing import Any

import orjson
from openai.types.chat.chat_completion_chunk import ChoiceDeltaToolCall, ChoiceDeltaToolCallFunction
from test_streaming import _chunk, _collect, _make_client

from drugpaper.gateway.base import ChatRequest, Message
from drugpaper.gateway.openai_compat import _extract_partial_answer

# JSON 转义与解码后的对照（显式构造，避免内联转义混乱）
ARGS_FULL = '{"answer": "第一段\\n第二\\"段", "citations": []}'  # 含 JSON 转义 \n 与 \"
DECODED_FULL = '第一段\n第二"段'  # 真实换行 + 真实引号
CHUNK_KEY = '{"ans'
CHUNK_KEY_DONE = 'wer": "第一段'
CHUNK_ESCAPES = '\\n第二\\"段'
CHUNK_TAIL = '", "citations": []}'
TRICKY = '{"answer": "文本说 \\"answer\\": \\" 在里面", "citations": []}'
TRICKY_DECODED = '文本说 "answer": " 在里面'


# ---------------------------------------------------------------- 提取器


def test_extract_partial_answer_basic() -> None:
    assert _extract_partial_answer(ARGS_FULL) == DECODED_FULL
    assert _extract_partial_answer('{"answer": "你好"}') == "你好"


def test_extract_partial_answer_incremental() -> None:
    """模拟分片到达：每次提取返回已流出部分的完整解码，调用方求增量。"""
    acc = ""
    seen: list[str] = []
    for c in (CHUNK_KEY, CHUNK_KEY_DONE, CHUNK_ESCAPES, CHUNK_TAIL):
        acc += c
        seen.append(_extract_partial_answer(acc))
    assert seen[0] == ""  # 键还没拼完
    assert seen[1] == "第一段"
    assert seen[2] == DECODED_FULL  # 不完整转义已在此分片补齐
    assert seen[3] == DECODED_FULL  # 闭合引号后不再增长


def test_extract_partial_answer_incomplete_escape_waits() -> None:
    """尾部不完整转义保持未消费，等下个分片补齐。"""
    assert _extract_partial_answer('{"answer": "\\u4f') == ""
    assert _extract_partial_answer('{"answer": "\\u4f60') == "你"
    assert _extract_partial_answer('{"answer": "a\\') == "a"  # 反斜杠后无内容
    assert _extract_partial_answer('{"answer": "a\\\\') == "a\\"  # \\ 已是完整转义


def test_extract_partial_answer_no_key_and_content_escaping() -> None:
    assert _extract_partial_answer('{"citations": []}') == ""
    assert _extract_partial_answer("") == ""
    # answer 内容里出现 "answer": " 之类文本不影响——值内引号总是转义的
    assert _extract_partial_answer(TRICKY) == TRICKY_DECODED


# ---------------------------------------------------------------- chat_completions 流式透出


def _tool_args_chunk(index: int, name: str, args: str) -> Any:
    return _chunk(
        tool_calls=[
            ChoiceDeltaToolCall(index=index, function=ChoiceDeltaToolCallFunction(name=name, arguments=args))
        ]
    )


async def test_stream_submit_answer_args_emit_deltas(monkeypatch: Any) -> None:
    """chat_completions 流式：submit_answer 的 answer 字段实时透出为 StreamDelta。"""
    chunks = [
        _tool_args_chunk(0, "submit_answer", CHUNK_KEY),
        _tool_args_chunk(0, "", CHUNK_KEY_DONE),
        _tool_args_chunk(0, "", CHUNK_ESCAPES),
        _tool_args_chunk(0, "", CHUNK_TAIL),
    ]
    client = _make_client(monkeypatch, chunks)
    req = ChatRequest(messages=[Message(role="user", content="q")])
    events = await _collect(client.chat_stream(req))
    deltas = [e.text for e in events if e.type == "delta"]
    # 键未闭合前无输出；之后每个分片产出增量；闭合引号后停止
    assert deltas == ["第一段", DECODED_FULL[3:]]
    # final 的 tool_calls 参数完整（打字机不影响结果拼装）
    final = next(e for e in events if e.type == "final")
    call = final.response.tool_calls[0]
    assert call.name == "submit_answer"
    assert call.arguments["answer"] == DECODED_FULL
    assert orjson.dumps(call.arguments)  # orjson 仅用于序列化确认


async def test_stream_other_tool_args_do_not_emit(monkeypatch: Any) -> None:
    """非 submit_answer 的工具参数不透出 delta。"""
    chunks = [
        _tool_args_chunk(0, "search_document", '{"query": "某'),
        _tool_args_chunk(0, "", '个问题"}'),
    ]
    client = _make_client(monkeypatch, chunks)
    req = ChatRequest(messages=[Message(role="user", content="q")])
    events = await _collect(client.chat_stream(req))
    assert [e.text for e in events if e.type == "delta"] == []
    final = next(e for e in events if e.type == "final")
    assert final.response.tool_calls[0].name == "search_document"
