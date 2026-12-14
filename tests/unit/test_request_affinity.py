"""Inspect actual serialized requests; do not infer cache hits from stable routing IDs."""

from __future__ import annotations

import json
from typing import Any

import httpx2
import pytest

from drugpaper.config.models_file import ModelsFile, ResolvedModel
from drugpaper.gateway.affinity import affinity_ids
from drugpaper.gateway.base import ChatRequest, Message, StreamFinal, Usage
from drugpaper.gateway.openai_compat import OpenAICompatClient
from drugpaper.gateway.task_router import RoutedModelClient, TaskRouter


def response_body(model: str, *, cached: bool = True) -> dict[str, Any]:
    usage: dict[str, Any] = {"input_tokens": 100, "output_tokens": 5, "total_tokens": 105}
    if cached:
        usage["input_tokens_details"] = {"cached_tokens": 80}
    return {
        "id": "resp_test",
        "object": "response",
        "created_at": 0,
        "status": "completed",
        "model": model,
        "output": [
            {
                "id": "message_test",
                "type": "message",
                "role": "assistant",
                "status": "completed",
                "content": [{"type": "output_text", "text": "ok", "annotations": []}],
            }
        ],
        "usage": usage,
    }


@pytest.mark.parametrize("streaming", [False, True])
@pytest.mark.parametrize("api", ["responses", "chat_completions"])
@pytest.mark.parametrize(
    "name,family,policy,enabled",
    [
        ("gpt-test", "openai", "auto", True),
        ("qwen-test", "qwen", "auto", False),
        ("claude-test", "openai", "auto", False),
        ("gpt-test", "openai", "none", False),
    ],
)
async def test_wire_identity_is_model_specific_and_usage_is_actual(
    streaming: bool,
    api: str,
    name: str,
    family: str,
    policy: str,
    enabled: bool,
) -> None:
    seen: list[tuple[dict[str, str], dict[str, Any]]] = []

    async def handle(request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content)
        seen.append((dict(request.headers), body))
        if api == "responses":
            event = {"type": "response.completed", "response": response_body(name)}
            return httpx2.Response(
                200,
                headers={"content-type": "text/event-stream"},
                content=("event: response.completed\ndata: " + json.dumps(event) + "\n\n").encode(),
            )
        usage = {
            "prompt_tokens": 100,
            "completion_tokens": 5,
            "total_tokens": 105,
            "prompt_tokens_details": {"cached_tokens": 80},
        }
        completion = {
            "id": "chat_test",
            "object": "chat.completion",
            "created": 0,
            "model": name,
            "choices": [
                {"index": 0, "message": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"}
            ],
            "usage": usage,
        }
        if not body.get("stream"):
            return httpx2.Response(200, json=completion)
        chunks = [
            {
                "id": "chat_test",
                "object": "chat.completion.chunk",
                "created": 0,
                "model": name,
                "choices": [{"index": 0, "delta": {"content": "ok"}, "finish_reason": None}],
            },
            {
                "id": "chat_test",
                "object": "chat.completion.chunk",
                "created": 0,
                "model": name,
                "choices": [],
                "usage": usage,
            },
        ]
        return httpx2.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=(
                "".join("data: " + json.dumps(c) + "\n\n" for c in chunks) + "data: [DONE]\n\n"
            ).encode(),
        )

    http = httpx2.AsyncClient(transport=httpx2.MockTransport(handle))
    spec = ResolvedModel(
        base_url="http://model/v1",
        api_key="test-key",
        model_name=name,
        family=family,
        api=api,
        request_affinity=policy,
        max_attempts=1,
    )
    client = OpenAICompatClient(spec, http_client=http)
    req = ChatRequest(
        messages=[Message(role="user", content="test")],
        session_id="session-one",
        thread_id="thread-one",
        prompt_cache_key="session-one",
    )
    try:
        if streaming:
            events = [event async for event in client.chat_stream(req)]
            result = next(event.response for event in events if isinstance(event, StreamFinal))
        else:
            result = await client.chat(req)
        assert result.content == "ok"
        assert result.usage.cached_tokens == 80 and result.usage.cached_tokens_reported
        headers, body = seen[-1]
        if enabled:
            assert headers["session-id"] == body["prompt_cache_key"] == "session-one"
            assert headers["thread-id"] == "thread-one"
            if api == "responses":
                assert result.request_identity == {
                    "session-id": "session-one",
                    "thread-id": "thread-one",
                    "prompt_cache_key": "session-one",
                }
        else:
            assert "session-id" not in headers and "thread-id" not in headers
            assert "prompt_cache_key" not in body and result.request_identity == {}
    finally:
        await client.aclose()


async def test_fallback_rechecks_model_before_adding_gpt_fields() -> None:
    seen: list[tuple[dict[str, str], dict[str, Any]]] = []

    async def handle(request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content)
        seen.append((dict(request.headers), body))
        if body["model"] == "gpt-test":
            return httpx2.Response(503, json={"error": {"message": "temporary", "type": "server_error"}})
        return httpx2.Response(
            200,
            json={
                "id": "c",
                "object": "chat.completion",
                "created": 0,
                "model": "qwen-test",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "fallback"},
                        "finish_reason": "stop",
                    }
                ],
            },
        )

    config = ModelsFile.model_validate(
        {
            "schema_version": 1,
            "providers": {
                "p": {
                    "type": "openai_compatible",
                    "base_url": "http://model/v1",
                    "auth": {"type": "none"},
                    "max_attempts": 1,
                }
            },
            "models": {
                "gpt": {"provider": "p", "model_name": "gpt-test", "family": "openai"},
                "qwen": {"provider": "p", "model_name": "qwen-test", "family": "qwen"},
            },
            "pools": {"both": ["gpt", "qwen"]},
            "stages": {"main": {"pool": "both", "fallback_on_retry_exhausted": True}},
            "tasks": {"default": {"stage": "main"}},
        }
    )
    model = RoutedModelClient(
        TaskRouter(config, {}),
        lambda spec: OpenAICompatClient(
            spec, http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(handle))
        ),
    )
    try:
        result = await model.chat(
            ChatRequest(
                messages=[Message(role="user", content="test")],
                session_id="same-session",
                thread_id="same-thread",
            )
        )
        assert result.content == "fallback" and len(seen) == 2
        assert seen[0][0]["session-id"] == seen[0][1]["prompt_cache_key"] == "same-session"
        assert "session-id" not in seen[1][0] and "prompt_cache_key" not in seen[1][1]
        assert not result.usage.cached_tokens_reported
    finally:
        await model.aclose()


def test_identity_boundaries_and_usage_accumulation() -> None:
    first = affinity_ids("alice", "session:a", "worker-one")
    assert first == affinity_ids("alice", "session:a", "worker-one")
    assert first[0] == affinity_ids("alice", "session:a", "worker-two")[0]
    assert first[1] != affinity_ids("alice", "session:a", "worker-two")[1]
    assert first[0] != affinity_ids("bob", "session:a", "worker-one")[0]
    assert first[0] != affinity_ids("alice", "session:b", "worker-one")[0]
    usage = Usage(input_tokens=100, cached_tokens=80, cached_tokens_reported=True) + Usage(input_tokens=20)
    assert usage.input_tokens == 120 and usage.cached_tokens == 80 and usage.cached_tokens_reported


def test_transport_affinity_does_not_invalidate_business_cache_identity() -> None:
    config = ModelsFile.model_validate(
        {
            "schema_version": 1,
            "providers": {
                "p": {"type": "openai_compatible", "base_url": "http://model/v1", "auth": {"type": "none"}}
            },
            "models": {"gpt": {"provider": "p", "model_name": "gpt-test", "family": "openai"}},
            "stages": {"main": {"model": "gpt"}},
            "tasks": {"default": {"stage": "main"}},
        }
    )
    first = TaskRouter(config, {})
    baseline = first.public_config("default")
    assert "request_affinity" not in baseline["candidates"][0]
    config.models["gpt"].request_affinity = "none"
    second = TaskRouter(config, {})
    assert baseline == second.public_config("default")
    assert first.resolve("default").request_affinity == "auto"
    assert second.resolve("default").request_affinity == "none"


async def test_shared_client_does_not_mix_request_identity_between_calls() -> None:
    import asyncio

    async def handle(request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content)
        assert request.headers["session-id"] == body["prompt_cache_key"]
        await asyncio.sleep(0.01)
        event = {"type": "response.completed", "response": response_body("gpt-test")}
        return httpx2.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=("event: response.completed\ndata: " + json.dumps(event) + "\n\n").encode(),
        )

    client = OpenAICompatClient(
        ResolvedModel(
            base_url="http://model/v1",
            api_key="test",
            model_name="gpt-test",
            family="openai",
            api="responses",
            extra_headers={"Session-Id": "static-must-not-override"},
            extra_body={"prompt_cache_key": "static-must-not-override"},
        ),
        http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(handle)),
    )
    try:
        results = await asyncio.gather(
            *[
                client.chat(
                    ChatRequest(
                        messages=[Message(role="user", content="test")],
                        session_id=key,
                        prompt_cache_key=key,
                        thread_id=key + "-thread",
                    )
                )
                for key in ("alice-session", "bob-session")
            ]
        )
        assert [r.request_identity["session-id"] for r in results] == ["alice-session", "bob-session"]
        assert client.model.extra_headers == {"Session-Id": "static-must-not-override"}
        assert client.model.extra_body == {"prompt_cache_key": "static-must-not-override"}
    finally:
        await client.aclose()
