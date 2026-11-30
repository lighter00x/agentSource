from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest

from drugpaper.agent.state import initial_state
from drugpaper.collaboration.context import SessionDiscoveryInjector
from drugpaper.collaboration.service import (
    CollaborationConflict,
    CollaborationNotFound,
    CollaborationService,
    SharedObjectValidationError,
)
from drugpaper.collaboration.sink import SessionResultSink
from drugpaper.collaboration.tools import (
    InspectSharedObjectInput,
    SearchSharedObjectsInput,
    collaboration_tools,
)
from drugpaper.persistence.db import Database
from drugpaper.persistence.models import AgentTaskRow
from drugpaper.tools.protocol import ToolContext


@pytest.fixture
async def collaboration(tmp_path: Any) -> AsyncIterator[CollaborationService]:
    db = Database(f"sqlite:///{tmp_path / 'collaboration.db'}")
    await db.create_all()
    try:
        yield CollaborationService(db)
    finally:
        await db.dispose()


RESULT_SCHEMA = {
    "type": "object",
    "properties": {
        "summary": {"type": "string"},
        "discovery": {
            "type": "object",
            "properties": {
                "abstract": {"type": "string"},
                "topics": {"type": "array", "items": {"type": "string"}},
            },
        },
        "data": {
            "type": "object",
            "properties": {"measurements": {"type": "array", "items": {"type": "object"}}},
            "required": ["measurements"],
        },
        "evidence_refs": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["summary", "data", "evidence_refs"],
}


async def _session_and_task(service: CollaborationService) -> tuple[str, str]:
    session_id = await service.create_session(goal={"task": "understand a paper"})
    task_id = await service.create_task(
        session_id=session_id,
        agent_name="table_reader",
        description="提取活性数据与测定条件",
        output_schema=RESULT_SCHEMA,
        topics=["assay_condition", "compound_activity"],
    )
    await service.start_task(session_id, task_id, run_id="run_child")
    return session_id, task_id


@pytest.mark.asyncio
async def test_submit_discover_then_inspect_canonical_json(
    collaboration: CollaborationService,
) -> None:
    session_id, task_id = await _session_and_task(collaboration)
    payload = {
        "summary": "找到两条 IC50 数据",
        "discovery": {
            "abstract": "Table 3 包含化合物 7a 和 7b 的 IC50",
            "topics": ["compound_activity", "not_allowed"],
        },
        "data": {
            "measurements": [
                {"compound": "7a", "value": 12, "unit": "nM"},
                {"compound": "7b", "value": 31, "unit": "nM"},
            ]
        },
        "evidence_refs": ["p012.table03.r07"],
    }

    submitted = await collaboration.submit_task_result(
        session_id=session_id, task_id=task_id, payload=payload
    )

    assert submitted.descriptor.abstract.startswith("Table 3")
    assert submitted.descriptor.topics == ["assay_condition", "compound_activity"]
    assert "/data/measurements" in submitted.descriptor.fields
    assert submitted.descriptor.statistics["/data/measurements"] == 2
    assert "schema" in submitted.descriptor.model_dump(mode="json")

    matches = await collaboration.search_objects(
        session_id=session_id,
        query="IC50",
        topics=["compound_activity"],
        required_fields=["/data/measurements"],
    )
    assert [item.object_id for item in matches] == [submitted.object_id]

    inspected = await collaboration.inspect_object(
        session_id=session_id,
        object_id=submitted.object_id,
        pointers=["/data/measurements"],
        offset=1,
        limit=1,
    )
    assert inspected.total == 2
    assert inspected.values["/data/measurements"] == [{"compound": "7b", "value": 31, "unit": "nM"}]
    assert inspected.payload_sha256 == submitted.descriptor.payload_sha256


@pytest.mark.asyncio
async def test_submit_is_idempotent_but_rejects_different_final_result(
    collaboration: CollaborationService,
) -> None:
    session_id, task_id = await _session_and_task(collaboration)
    payload = {"summary": "done", "data": {"measurements": []}, "evidence_refs": []}
    first = await collaboration.submit_task_result(session_id=session_id, task_id=task_id, payload=payload)
    second = await collaboration.submit_task_result(session_id=session_id, task_id=task_id, payload=payload)
    assert second.object_id == first.object_id
    assert second.event_id == first.event_id
    assert second.deduplicated is True

    with pytest.raises(CollaborationConflict):
        await collaboration.submit_task_result(
            session_id=session_id,
            task_id=task_id,
            payload={"summary": "changed", "data": {"measurements": []}, "evidence_refs": []},
        )


@pytest.mark.asyncio
async def test_invalid_json_is_not_shared(collaboration: CollaborationService) -> None:
    session_id, task_id = await _session_and_task(collaboration)
    with pytest.raises(SharedObjectValidationError):
        await collaboration.submit_task_result(
            session_id=session_id,
            task_id=task_id,
            payload={"summary": "missing required fields"},
        )
    assert await collaboration.search_objects(session_id=session_id) == []


@pytest.mark.asyncio
async def test_events_are_persistent_and_cursor_based(collaboration: CollaborationService) -> None:
    session_id, task_id = await _session_and_task(collaboration)
    await collaboration.submit_task_result(
        session_id=session_id,
        task_id=task_id,
        payload={"summary": "done", "data": {"measurements": []}, "evidence_refs": []},
    )
    first = await collaboration.read_events(
        session_id=session_id, consumer_id="task_consumer", advance_cursor=True
    )
    assert [event.event_type for event in first] == [
        "session_created",
        "task_created",
        "task_started",
        "task_completed",
    ]
    assert (
        await collaboration.read_events(
            session_id=session_id, consumer_id="task_consumer", advance_cursor=True
        )
        == []
    )


@pytest.mark.asyncio
async def test_objects_cannot_cross_session_boundary(collaboration: CollaborationService) -> None:
    session_id, task_id = await _session_and_task(collaboration)
    submitted = await collaboration.submit_task_result(
        session_id=session_id,
        task_id=task_id,
        payload={"summary": "done", "data": {"measurements": []}, "evidence_refs": []},
    )
    other_session = await collaboration.create_session(goal={"task": "other"})
    with pytest.raises(CollaborationNotFound):
        await collaboration.inspect_object(
            session_id=other_session,
            object_id=submitted.object_id,
        )


@pytest.mark.asyncio
async def test_model_tools_discover_then_read_source_json(
    collaboration: CollaborationService,
) -> None:
    session_id, task_id = await _session_and_task(collaboration)
    submitted = await collaboration.submit_task_result(
        session_id=session_id,
        task_id=task_id,
        payload={
            "summary": "assay result",
            "data": {"measurements": [{"compound": "7a", "value": 12}]},
            "evidence_refs": ["p012.table03.r07"],
        },
    )
    tools = {item.spec.name: item for item in collaboration_tools(collaboration)}
    ctx = ToolContext(
        run_id="run_consumer",
        session_id=session_id,
        task_id="consumer_task",
        trace_id="trace_consumer",
    )
    found = await tools["search_shared_objects"].run(
        ctx, SearchSharedObjectsInput(query="assay", required_fields=["/data/measurements"])
    )
    assert found.ok is True
    assert found.data is not None
    assert found.data["objects"][0]["object_id"] == submitted.object_id
    assert "目录卡不是证据" in found.data["notice"]

    inspected = await tools["inspect_shared_object"].run(
        ctx,
        InspectSharedObjectInput(
            object_id=submitted.object_id,
            pointers=["/data/measurements/0"],
        ),
    )
    assert inspected.ok is True
    assert inspected.data is not None
    assert inspected.data["values"]["/data/measurements/0"]["compound"] == "7a"
    assert inspected.data["payload_sha256"] == submitted.descriptor.payload_sha256


@pytest.mark.asyncio
async def test_runtime_result_sink_publishes_validated_json(
    collaboration: CollaborationService,
) -> None:
    session_id, task_id = await _session_and_task(collaboration)
    ctx = ToolContext(
        run_id="run_child",
        session_id=session_id,
        task_id=task_id,
        trace_id="trace_root",
    )
    state = initial_state(ctx.run_id, "extract", ctx.model_dump())
    payload = {"summary": "done", "data": {"measurements": []}, "evidence_refs": []}
    await SessionResultSink(collaboration, schema_name="table_result").publish(payload, state)

    rows = await collaboration.search_objects(
        session_id=session_id, schemas=["table_result"], kinds=["task_result"]
    )
    assert len(rows) == 1


@pytest.mark.asyncio
async def test_discovery_injector_projects_cards_not_payload(
    collaboration: CollaborationService,
) -> None:
    session_id, task_id = await _session_and_task(collaboration)
    submitted = await collaboration.submit_task_result(
        session_id=session_id,
        task_id=task_id,
        payload={
            "summary": "private canonical value marker",
            "data": {"measurements": [{"secret_detail": "not injected"}]},
            "evidence_refs": [],
        },
    )
    consumer_ctx = ToolContext(
        run_id="run_consumer",
        session_id=session_id,
        task_id="task_consumer",
        trace_id="trace_root",
    )
    state = initial_state(consumer_ctx.run_id, "continue", consumer_ctx.model_dump())
    injector = SessionDiscoveryInjector(collaboration)

    first = await injector.load(state)
    assert first.shared_event_cursor >= submitted.event_id
    assert len(first.messages) == 1
    assert first.messages[0].role == "user"
    content = first.messages[0].content
    assert isinstance(content, str)
    assert submitted.object_id in content
    assert "not injected" not in content
    assert "不能作为事实或证据" in content

    state["shared_event_cursor"] = first.shared_event_cursor
    second = await injector.load(state)
    assert second.messages == []


@pytest.mark.asyncio
async def test_explicit_idempotency_key_rejects_different_object(
    collaboration: CollaborationService,
) -> None:
    session_id, task_id = await _session_and_task(collaboration)
    schema = {
        "type": "object",
        "properties": {"value": {"type": "integer"}},
        "required": ["value"],
    }
    await collaboration.publish_object(
        session_id=session_id,
        producer_task_id=task_id,
        kind="finding",
        schema_name="finding",
        schema_version="1",
        schema=schema,
        payload={"value": 1},
        idempotency_key="stable-publication",
    )

    with pytest.raises(CollaborationConflict):
        await collaboration.publish_object(
            session_id=session_id,
            producer_task_id=task_id,
            kind="finding",
            schema_name="finding",
            schema_version="1",
            schema=schema,
            payload={"value": 2},
            idempotency_key="stable-publication",
        )


@pytest.mark.asyncio
async def test_bounded_discovery_injection_does_not_skip_deferred_cards(
    collaboration: CollaborationService,
) -> None:
    session_id, task_id = await _session_and_task(collaboration)
    schema = {
        "type": "object",
        "properties": {
            "value": {"type": "integer"},
            "discovery": {"type": "object"},
        },
        "required": ["value", "discovery"],
    }
    objects = []
    for value in (1, 2):
        objects.append(
            await collaboration.publish_object(
                session_id=session_id,
                producer_task_id=task_id,
                kind="finding",
                schema_name="large-finding",
                schema_version="1",
                schema=schema,
                payload={
                    "value": value,
                    "discovery": {"abstract": str(value) * 600},
                },
            )
        )

    ctx = ToolContext(
        run_id="run_bounded_consumer",
        session_id=session_id,
        task_id="bounded_consumer",
        trace_id="trace_root",
    )
    state = initial_state(ctx.run_id, "continue", ctx.model_dump())
    injector = SessionDiscoveryInjector(collaboration, max_chars=1000)

    first = await injector.load(state)
    assert objects[0].object_id in str(first.messages[0].content)
    assert objects[1].object_id not in str(first.messages[0].content)

    state["shared_event_cursor"] = first.shared_event_cursor
    second = await injector.load(state)
    assert objects[1].object_id in str(second.messages[0].content)


@pytest.mark.asyncio
async def test_fail_task_is_idempotent_and_allows_restart(
    collaboration: CollaborationService,
) -> None:
    session_id, task_id = await _session_and_task(collaboration)
    error = {"stop_reason": "error", "message": "模型调用失败"}

    await collaboration.fail_task(session_id=session_id, task_id=task_id, error=error)
    await collaboration.fail_task(session_id=session_id, task_id=task_id, error=error)  # 幂等重放

    async with collaboration.db.session() as s:
        task = await s.get(AgentTaskRow, task_id)
    assert task is not None
    assert task.status == "failed"
    assert task.error == error
    events = await collaboration.read_events(
        session_id=session_id, consumer_id="failure_checker", advance_cursor=False
    )
    assert [e.event_type for e in events].count("task_failed") == 1

    # 失败后可以重启（attempt 递增）并最终完成
    await collaboration.start_task(session_id, task_id, run_id="run_retry")
    submitted = await collaboration.submit_task_result(
        session_id=session_id,
        task_id=task_id,
        payload={"summary": "done", "data": {"measurements": []}, "evidence_refs": []},
    )
    events = await collaboration.read_events(
        session_id=session_id, consumer_id="failure_checker", advance_cursor=False
    )
    types = [e.event_type for e in events]
    assert types.count("task_started") == 2
    assert "task_completed" in types
    assert submitted.deduplicated is False
    async with collaboration.db.session() as s:
        task = await s.get(AgentTaskRow, task_id)
    assert task is not None and task.status == "completed"


@pytest.mark.asyncio
async def test_fail_task_keeps_completed_task_intact(collaboration: CollaborationService) -> None:
    session_id, task_id = await _session_and_task(collaboration)
    await collaboration.submit_task_result(
        session_id=session_id,
        task_id=task_id,
        payload={"summary": "done", "data": {"measurements": []}, "evidence_refs": []},
    )
    await collaboration.fail_task(session_id=session_id, task_id=task_id, error={"message": "late"})
    async with collaboration.db.session() as s:
        task = await s.get(AgentTaskRow, task_id)
    assert task is not None and task.status == "completed"
    events = await collaboration.read_events(
        session_id=session_id, consumer_id="late_checker", advance_cursor=False
    )
    assert "task_failed" not in [e.event_type for e in events]


@pytest.mark.asyncio
async def test_topic_filtered_reads_do_not_advance_cursor(collaboration: CollaborationService) -> None:
    session_id, task_id = await _session_and_task(collaboration)
    await collaboration.submit_task_result(
        session_id=session_id,
        task_id=task_id,
        payload={"summary": "done", "data": {"measurements": []}, "evidence_refs": []},
    )
    # 带 topic 过滤的读取是临时查询：不推进持久游标
    filtered = await collaboration.read_events(
        session_id=session_id, consumer_id="topic_reader", topics=["task"], advance_cursor=True
    )
    assert filtered and all(e.topic == "task" for e in filtered)

    # 无过滤完整读取仍能拿到被 topic 过滤跳过的 session 主题事件
    full = await collaboration.read_events(
        session_id=session_id, consumer_id="topic_reader", advance_cursor=True
    )
    types = [e.event_type for e in full]
    assert "session_created" in types
    assert "task_completed" in types

    # 完整读取推进游标后，后续读取为空
    assert await collaboration.read_events(session_id=session_id, consumer_id="topic_reader") == []
