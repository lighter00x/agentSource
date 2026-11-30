"""Transactional session collaboration service.

The event stream is only a discovery mechanism.  Canonical JSON lives in
``session_objects`` and consumers must inspect that object before relying on it.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

import orjson
from jsonpointer import JsonPointerException, resolve_pointer  # type: ignore[import-untyped]
from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from drugpaper.collaboration.models import (
    InspectedObject,
    ProducerDescriptor,
    SchemaDescriptor,
    SessionEvent,
    SharedObjectDescriptor,
    SubmittedObject,
)
from drugpaper.domain.ids import new_id
from drugpaper.persistence.db import Database
from drugpaper.persistence.models import (
    AgentSessionRow,
    AgentTaskRow,
    SessionCursorRow,
    SessionEventRow,
    SessionObjectRow,
    utcnow,
)

MAX_TOPICS = 16
MAX_DESCRIPTOR_FIELDS = 80
MAX_ABSTRACT_CHARS = 600
MAX_INSPECT_POINTERS = 16
MAX_INSPECT_ITEMS = 200


class CollaborationError(ValueError):
    pass


class CollaborationNotFound(CollaborationError):
    pass


class CollaborationConflict(CollaborationError):
    pass


class SharedObjectValidationError(CollaborationError):
    def __init__(self, errors: list[str]) -> None:
        self.errors = errors
        super().__init__("JSON 产物未通过 Schema 校验：" + "; ".join(errors[:8]))


def _canonical_bytes(value: Any) -> bytes:
    return orjson.dumps(value, option=orjson.OPT_SORT_KEYS)


def _hash_json(value: Any) -> str:
    return hashlib.sha256(_canonical_bytes(value)).hexdigest()


def _clean_topics(values: list[Any]) -> list[str]:
    out: list[str] = []
    for value in values:
        if not isinstance(value, str):
            continue
        topic = value.strip().lower()[:128]
        if topic and topic not in out:
            out.append(topic)
        if len(out) >= MAX_TOPICS:
            break
    return out


def _pointer_token(value: str) -> str:
    return value.replace("~", "~0").replace("/", "~1")


def _field_catalog(value: Any, path: str = "", depth: int = 0) -> list[str]:
    if not isinstance(value, dict) or depth >= 3:
        return []
    fields: list[str] = []
    for key, child in value.items():
        pointer = f"{path}/{_pointer_token(str(key))}"
        if len(pointer) > 512:
            continue
        fields.append(pointer)
        if isinstance(child, dict):
            fields.extend(_field_catalog(child, pointer, depth + 1))
        if len(fields) >= MAX_DESCRIPTOR_FIELDS:
            return fields[:MAX_DESCRIPTOR_FIELDS]
    return fields


def _statistics(value: Any, path: str = "", depth: int = 0) -> dict[str, int]:
    if not isinstance(value, dict) or depth >= 3:
        return {}
    result: dict[str, int] = {}
    for key, child in value.items():
        pointer = f"{path}/{_pointer_token(str(key))}"
        if len(pointer) > 512:
            continue
        if isinstance(child, (list, dict)):
            result[pointer] = len(child)
        if isinstance(child, dict):
            result.update(_statistics(child, pointer, depth + 1))
        if len(result) >= 40:
            break
    return result


def _format_schema_errors(schema: dict[str, Any], payload: dict[str, Any]) -> list[str]:
    try:
        Draft202012Validator.check_schema(schema)
    except SchemaError as exc:
        raise CollaborationError(f"无效的 JSON Schema：{exc.message}") from exc
    errors: list[str] = []
    for error in Draft202012Validator(schema).iter_errors(payload):
        path = "/" + "/".join(_pointer_token(str(p)) for p in error.absolute_path)
        errors.append(f"{path or '/'}: {error.message}")
        if len(errors) >= 20:
            break
    return errors


def _event_model(row: SessionEventRow) -> SessionEvent:
    return SessionEvent(
        id=row.id,
        event_type=row.event_type,
        topic=row.topic,
        audience=row.audience,
        producer_task_id=row.producer_task_id,
        recipient_task_id=row.recipient_task_id,
        object_id=row.object_id,
        envelope=row.envelope,
        priority=row.priority,
        created_at=row.created_at,
    )


class CollaborationService:
    def __init__(self, db: Database) -> None:
        self.db = db

    async def create_session(
        self,
        *,
        goal: dict[str, Any],
        user_id: str = "default",
        root_run_id: str | None = None,
        scope_id: str | None = None,
        config: dict[str, Any] | None = None,
        session_id: str | None = None,
    ) -> str:
        sid = session_id or new_id("sess")
        now = utcnow()
        async with self.db.session(user_id) as s:
            existing = await self._session(s, sid, user_id, required=False)
            if existing is not None:
                raise CollaborationConflict(f"session 已存在：{sid}")
            s.add(
                AgentSessionRow(
                    id=sid,
                    user_id=user_id,
                    root_run_id=root_run_id,
                    scope_id=scope_id,
                    goal=goal,
                    config=config or {},
                    created_at=now,
                    updated_at=now,
                )
            )
            await s.flush()
            await self._append_event(
                s,
                session_id=sid,
                user_id=user_id,
                event_type="session_created",
                topic="session",
                envelope={"goal": goal},
                idempotency_key="session:created",
            )
        return sid

    async def create_task(
        self,
        *,
        session_id: str,
        agent_name: str,
        description: str,
        output_schema: dict[str, Any],
        user_id: str = "default",
        task_type: str = "general",
        topics: list[str] | None = None,
        input: dict[str, Any] | None = None,
        parent_task_id: str | None = None,
        run_id: str | None = None,
        task_id: str | None = None,
    ) -> str:
        schema = output_schema or {"type": "object"}
        try:
            Draft202012Validator.check_schema(schema)
        except SchemaError as exc:
            raise CollaborationError(f"无效的任务输出 Schema：{exc.message}") from exc
        tid = task_id or new_id("task")
        now = utcnow()
        async with self.db.session(user_id) as s:
            await self._session(s, session_id, user_id)
            if parent_task_id is not None:
                parent = await self._task(s, session_id, parent_task_id, user_id, required=False)
                if parent is None:
                    raise CollaborationNotFound(f"父任务不存在：{parent_task_id}")
            s.add(
                AgentTaskRow(
                    id=tid,
                    user_id=user_id,
                    session_id=session_id,
                    parent_task_id=parent_task_id,
                    run_id=run_id,
                    agent_name=agent_name,
                    task_type=task_type,
                    description=description,
                    topics=_clean_topics(list(topics or [])),
                    input=input or {},
                    output_schema=schema,
                    output_schema_hash=_hash_json(schema),
                    created_at=now,
                )
            )
            await s.flush()
            await self._append_event(
                s,
                session_id=session_id,
                user_id=user_id,
                producer_task_id=parent_task_id,
                event_type="task_created",
                topic="task",
                envelope={
                    "task_id": tid,
                    "agent_name": agent_name,
                    "description": description,
                    "topics": _clean_topics(list(topics or [])),
                },
                idempotency_key=f"task:{tid}:created",
            )
        return tid

    async def start_task(
        self, session_id: str, task_id: str, *, user_id: str = "default", run_id: str | None = None
    ) -> None:
        async with self.db.session(user_id) as s:
            task = await self._task(s, session_id, task_id, user_id, lock=True)
            assert task is not None
            if task.status == "completed":
                raise CollaborationConflict(f"任务已完成：{task_id}")
            if task.status == "failed":
                task.attempt += 1  # 重试计数：新 attempt 使用新的 started/completed 幂等键
            task.status = "running"
            task.run_id = run_id or task.run_id
            task.started_at = task.started_at or utcnow()
            await self._append_event(
                s,
                session_id=session_id,
                user_id=user_id,
                producer_task_id=task_id,
                event_type="task_started",
                topic="task",
                envelope={"task_id": task_id, "run_id": task.run_id, "attempt": task.attempt},
                idempotency_key=f"task:{task_id}:attempt:{task.attempt}:started",
            )

    async def fail_task(
        self,
        *,
        session_id: str,
        task_id: str,
        error: dict[str, Any],
        user_id: str = "default",
    ) -> None:
        """将未完成任务显式标记为失败并广播 task_failed 事件。

        - 已完成任务保持原状（完成优先，幂等返回）；
        - 同一错误内容重复报告通过幂等键去重；不同错误会覆盖 error 并追加新事件；
        - 失败后可再次 start_task（attempt 递增形成新的生命周期幂等键）。
        """
        async with self.db.session(user_id) as s:
            task = await self._task(s, session_id, task_id, user_id, lock=True)
            assert task is not None
            if task.status == "completed":
                return
            clean_error = error if isinstance(error, dict) else {"message": str(error)}
            task.status = "failed"
            task.error = clean_error
            task.ended_at = utcnow()
            await self._append_event(
                s,
                session_id=session_id,
                user_id=user_id,
                producer_task_id=task_id,
                event_type="task_failed",
                topic="task",
                envelope={"task_id": task_id, "error": clean_error},
                idempotency_key=f"task:{task_id}:failed:{_hash_json(clean_error)}",
            )

    async def submit_task_result(
        self,
        *,
        session_id: str,
        task_id: str,
        payload: dict[str, Any],
        user_id: str = "default",
        schema_name: str | None = None,
        schema_version: str = "1",
    ) -> SubmittedObject:
        payload_hash = _hash_json(payload)
        async with self.db.session(user_id) as s:
            task = await self._task(s, session_id, task_id, user_id, lock=True)
            assert task is not None
            if task.result_object_id:
                existing = await self._object(s, session_id, task.result_object_id, user_id)
                if existing.payload_sha256 != payload_hash:
                    raise CollaborationConflict(f"任务 {task_id} 已提交不同的最终 JSON")
                event = await self._event_by_key(
                    s, session_id, f"task:{task_id}:attempt:{task.attempt}:completed", user_id
                )
                assert event is not None
                return SubmittedObject(
                    object_id=existing.id,
                    descriptor=SharedObjectDescriptor.model_validate(existing.descriptor),
                    event_id=event.id,
                    deduplicated=True,
                )

            errors = _format_schema_errors(task.output_schema, payload)
            if errors:
                raise SharedObjectValidationError(errors)
            result = await self._store_object(
                s,
                session_id=session_id,
                user_id=user_id,
                producer_task=task,
                kind="task_result",
                schema_name=schema_name or f"{task.agent_name}_result",
                schema_version=schema_version,
                schema=task.output_schema,
                payload=payload,
                topics=list(task.topics),
            )
            task.result_object_id = result.object_id
            task.status = "completed"
            task.ended_at = utcnow()
            event = await self._append_event(
                s,
                session_id=session_id,
                user_id=user_id,
                producer_task_id=task.id,
                event_type="task_completed",
                topic=str(result.descriptor.topics[0] if result.descriptor.topics else "task"),
                object_id=result.object_id,
                envelope={
                    "descriptor": result.descriptor.model_dump(mode="json"),
                    "notice": "目录卡仅用于发现；使用前必须读取原始 JSON。",
                },
                idempotency_key=f"task:{task_id}:attempt:{task.attempt}:completed",
            )
            result.event_id = event.id
            return result

    async def publish_object(
        self,
        *,
        session_id: str,
        producer_task_id: str,
        kind: str,
        schema_name: str,
        schema_version: str,
        schema: dict[str, Any],
        payload: dict[str, Any],
        user_id: str = "default",
        topics: list[str] | None = None,
        audience: str = "all",
        recipient_task_id: str | None = None,
        supersedes_id: str | None = None,
        idempotency_key: str | None = None,
    ) -> SubmittedObject:
        if kind == "task_result":
            raise CollaborationError("最终结果必须通过 submit_task_result 提交")
        if audience not in {"all", "supervisor", "task"}:
            raise CollaborationError(f"不支持的 audience：{audience}")
        if audience == "task" and recipient_task_id is None:
            raise CollaborationError("audience=task 时必须提供 recipient_task_id")
        errors = _format_schema_errors(schema, payload)
        if errors:
            raise SharedObjectValidationError(errors)
        async with self.db.session(user_id) as s:
            task = await self._task(s, session_id, producer_task_id, user_id)
            assert task is not None
            if recipient_task_id is not None:
                await self._task(s, session_id, recipient_task_id, user_id)
            if supersedes_id is not None:
                await self._object(s, session_id, supersedes_id, user_id)
            event_key = idempotency_key or (
                f"publish:{producer_task_id}:{kind}:{_hash_json(schema)}:{_hash_json(payload)}:"
                f"{supersedes_id or '-'}"
            )
            existing_event = await self._event_by_key(s, session_id, event_key, user_id)
            if existing_event is not None and existing_event.object_id is not None:
                existing = await self._object(s, session_id, existing_event.object_id, user_id)
                if (
                    existing.payload_sha256 != _hash_json(payload)
                    or existing.schema_hash != _hash_json(schema)
                    or existing.kind != kind
                ):
                    raise CollaborationConflict(f"幂等键已用于不同的共享对象：{event_key}")
                return SubmittedObject(
                    object_id=existing.id,
                    descriptor=SharedObjectDescriptor.model_validate(existing.descriptor),
                    event_id=existing_event.id,
                    deduplicated=True,
                )
            result = await self._store_object(
                s,
                session_id=session_id,
                user_id=user_id,
                producer_task=task,
                kind=kind,
                schema_name=schema_name,
                schema_version=schema_version,
                schema=schema,
                payload=payload,
                topics=_clean_topics(list(topics or task.topics)),
                supersedes_id=supersedes_id,
            )
            event = await self._append_event(
                s,
                session_id=session_id,
                user_id=user_id,
                producer_task_id=task.id,
                event_type="object_published",
                topic=str(result.descriptor.topics[0] if result.descriptor.topics else "general"),
                audience=audience,
                recipient_task_id=recipient_task_id,
                object_id=result.object_id,
                envelope={
                    "descriptor": result.descriptor.model_dump(mode="json"),
                    "notice": "目录卡仅用于发现；使用前必须读取原始 JSON。",
                },
                idempotency_key=event_key,
            )
            result.event_id = event.id
            return result

    async def search_objects(
        self,
        *,
        session_id: str,
        user_id: str = "default",
        query: str = "",
        topics: list[str] | None = None,
        schemas: list[str] | None = None,
        required_fields: list[str] | None = None,
        producer_agents: list[str] | None = None,
        kinds: list[str] | None = None,
        limit: int = 10,
    ) -> list[SharedObjectDescriptor]:
        async with self.db.session(user_id) as s:
            await self._session(s, session_id, user_id)
            stmt = select(SessionObjectRow).where(
                SessionObjectRow.session_id == session_id,
                SessionObjectRow.user_id == user_id,
                SessionObjectRow.validation_status == "validated",
            )
            if schemas:
                stmt = stmt.where(SessionObjectRow.schema_name.in_(schemas))
            if kinds:
                stmt = stmt.where(SessionObjectRow.kind.in_(kinds))
            rows = list(
                (await s.execute(stmt.order_by(SessionObjectRow.created_at.desc()).limit(500))).scalars()
            )

            superseded = {
                value
                for value in (
                    await s.execute(
                        select(SessionObjectRow.supersedes_id).where(
                            SessionObjectRow.session_id == session_id,
                            SessionObjectRow.user_id == user_id,
                            SessionObjectRow.supersedes_id.is_not(None),
                        )
                    )
                ).scalars()
                if value is not None
            }
            wanted_topics = set(_clean_topics(list(topics or [])))
            wanted_fields = set(required_fields or [])
            wanted_agents = set(producer_agents or [])
            terms = [t for t in re.findall(r"[\w.:-]+", query.lower()) if len(t) > 1]
            scored: list[tuple[int, SharedObjectDescriptor]] = []
            for row in rows:
                if row.id in superseded:
                    continue
                descriptor = SharedObjectDescriptor.model_validate(row.descriptor)
                if wanted_topics and not wanted_topics.intersection(descriptor.topics):
                    continue
                if wanted_fields and not wanted_fields.issubset(set(descriptor.fields)):
                    continue
                if wanted_agents and descriptor.producer.agent not in wanted_agents:
                    continue
                haystack = json.dumps(descriptor.model_dump(mode="json"), ensure_ascii=False).lower()
                score = sum(3 if term in descriptor.topics else 1 for term in terms if term in haystack)
                if terms and score == 0:
                    continue
                scored.append((score, descriptor))
            scored.sort(
                key=lambda item: (
                    item[0],
                    item[1].created_at.timestamp() if item[1].created_at is not None else 0.0,
                ),
                reverse=True,
            )
            return [descriptor for _, descriptor in scored[: max(1, min(limit, 50))]]

    async def inspect_object(
        self,
        *,
        session_id: str,
        object_id: str,
        user_id: str = "default",
        pointers: list[str] | None = None,
        offset: int = 0,
        limit: int = 50,
    ) -> InspectedObject:
        pointer_list = list(pointers or [""])
        if len(pointer_list) > MAX_INSPECT_POINTERS:
            raise CollaborationError(f"一次最多读取 {MAX_INSPECT_POINTERS} 个 JSON Pointer")
        async with self.db.session(user_id) as s:
            row = await self._object(s, session_id, object_id, user_id)
            if row.validation_status != "validated" or row.payload is None:
                raise CollaborationConflict("对象未通过校验或完整 JSON 已卸载，当前不可直接读取")
            values: dict[str, Any] = {}
            total: int | None = None
            returned = 0
            page_limit = max(1, min(limit, MAX_INSPECT_ITEMS))
            for pointer in pointer_list:
                if pointer and not pointer.startswith("/"):
                    raise CollaborationError(f"非法 JSON Pointer：{pointer}")
                try:
                    value = resolve_pointer(row.payload, pointer)
                except JsonPointerException as exc:
                    raise CollaborationNotFound(f"JSON Pointer 不存在：{pointer or '/'}") from exc
                if isinstance(value, list):
                    total = len(value) if len(pointer_list) == 1 else total
                    value = value[max(0, offset) : max(0, offset) + page_limit]
                    returned += len(value)
                else:
                    returned += 1
                values[pointer or "/"] = value
            return InspectedObject(
                object_id=row.id,
                schema_info=SchemaDescriptor(
                    name=row.schema_name, version=row.schema_version, hash=row.schema_hash
                ),
                payload_sha256=row.payload_sha256,
                values=values,
                offset=max(0, offset),
                returned=returned,
                total=total,
            )

    async def read_events(
        self,
        *,
        session_id: str,
        consumer_id: str,
        user_id: str = "default",
        after_event_id: int | None = None,
        topics: list[str] | None = None,
        limit: int = 50,
        advance_cursor: bool = True,
        supervisor: bool = False,
    ) -> list[SessionEvent]:
        async with self.db.session(user_id) as s:
            await self._session(s, session_id, user_id)
            cursor = await self._cursor(s, session_id, consumer_id, user_id)
            after = cursor.last_event_id if after_event_id is None else max(0, after_event_id)
            visibility = [SessionEventRow.audience == "all", SessionEventRow.recipient_task_id == consumer_id]
            if supervisor:
                visibility.append(SessionEventRow.audience == "supervisor")
            stmt = select(SessionEventRow).where(
                SessionEventRow.session_id == session_id,
                SessionEventRow.user_id == user_id,
                SessionEventRow.id > after,
                or_(*visibility),
            )
            clean_topics = _clean_topics(list(topics or []))
            if clean_topics:
                stmt = stmt.where(SessionEventRow.topic.in_(clean_topics))
            rows = list(
                (await s.execute(stmt.order_by(SessionEventRow.id).limit(max(1, min(limit, 200))))).scalars()
            )
            # topic 过滤会跳过未匹配事件；持久游标只在完整读取时推进，
            # 否则被跳过的事件会永久漏读，破坏至少一次投递语义。
            if advance_cursor and rows and not clean_topics:
                cursor.last_event_id = max(cursor.last_event_id, rows[-1].id)
                cursor.updated_at = utcnow()
            return [_event_model(row) for row in rows]

    async def _store_object(
        self,
        s: AsyncSession,
        *,
        session_id: str,
        user_id: str,
        producer_task: AgentTaskRow,
        kind: str,
        schema_name: str,
        schema_version: str,
        schema: dict[str, Any],
        payload: dict[str, Any],
        topics: list[str],
        supersedes_id: str | None = None,
    ) -> SubmittedObject:
        now = utcnow()
        object_id = new_id("sobj")
        schema_hash = _hash_json(schema)
        payload_hash = _hash_json(payload)
        raw_discovery = payload.get("discovery")
        discovery: dict[str, Any] = raw_discovery if isinstance(raw_discovery, dict) else {}
        allowed_topics = set(_clean_topics(list(producer_task.topics)))
        declared_topics = _clean_topics(list(discovery.get("topics", [])))
        if allowed_topics:
            declared_topics = [topic for topic in declared_topics if topic in allowed_topics]
        merged_topics = _clean_topics([*topics, *declared_topics])
        abstract = discovery.get("abstract")
        if not isinstance(abstract, str):
            abstract = payload.get("summary", "")
        if not isinstance(abstract, str):
            abstract = ""
        evidence_types = _clean_topics(list(discovery.get("evidence_types", [])))
        descriptor = SharedObjectDescriptor(
            object_id=object_id,
            producer=ProducerDescriptor(
                task_id=producer_task.id,
                agent=producer_task.agent_name,
                responsibility=producer_task.description[:600],
            ),
            schema_info=SchemaDescriptor(name=schema_name, version=schema_version, hash=schema_hash),
            kind=kind,
            abstract=abstract.strip()[:MAX_ABSTRACT_CHARS],
            topics=merged_topics,
            fields=_field_catalog(payload),
            statistics=_statistics(payload),
            evidence_types=evidence_types,
            payload_sha256=payload_hash,
            created_at=now,
        )
        s.add(
            SessionObjectRow(
                id=object_id,
                user_id=user_id,
                session_id=session_id,
                producer_task_id=producer_task.id,
                kind=kind,
                schema_name=schema_name,
                schema_version=schema_version,
                schema_hash=schema_hash,
                payload=payload,
                payload_sha256=payload_hash,
                descriptor=descriptor.model_dump(mode="json"),
                supersedes_id=supersedes_id,
                created_at=now,
            )
        )
        await s.flush()
        return SubmittedObject(object_id=object_id, descriptor=descriptor, event_id=0)

    async def _append_event(
        self,
        s: AsyncSession,
        *,
        session_id: str,
        user_id: str,
        event_type: str,
        topic: str,
        envelope: dict[str, Any],
        idempotency_key: str,
        producer_task_id: str | None = None,
        audience: str = "all",
        recipient_task_id: str | None = None,
        object_id: str | None = None,
        priority: int = 0,
    ) -> SessionEventRow:
        existing = await self._event_by_key(s, session_id, idempotency_key, user_id)
        if existing is not None:
            return existing
        row = SessionEventRow(
            user_id=user_id,
            session_id=session_id,
            producer_task_id=producer_task_id,
            event_type=event_type,
            topic=topic,
            audience=audience,
            recipient_task_id=recipient_task_id,
            object_id=object_id,
            envelope=envelope,
            priority=priority,
            idempotency_key=idempotency_key[:160],
            created_at=utcnow(),
        )
        s.add(row)
        await s.flush()
        return row

    @staticmethod
    async def _session(
        s: AsyncSession, session_id: str, user_id: str, *, required: bool = True
    ) -> AgentSessionRow | None:
        row = (
            (
                await s.execute(
                    select(AgentSessionRow).where(
                        AgentSessionRow.id == session_id, AgentSessionRow.user_id == user_id
                    )
                )
            )
            .scalars()
            .first()
        )
        if row is None and required:
            raise CollaborationNotFound(f"session 不存在：{session_id}")
        return row

    @staticmethod
    async def _task(
        s: AsyncSession,
        session_id: str,
        task_id: str,
        user_id: str,
        *,
        lock: bool = False,
        required: bool = True,
    ) -> AgentTaskRow | None:
        stmt = select(AgentTaskRow).where(
            AgentTaskRow.id == task_id,
            AgentTaskRow.session_id == session_id,
            AgentTaskRow.user_id == user_id,
        )
        if lock and s.get_bind().dialect.name == "postgresql":
            stmt = stmt.with_for_update()
        row = (await s.execute(stmt)).scalars().first()
        if row is None and required:
            raise CollaborationNotFound(f"任务不存在：{task_id}")
        return row

    @staticmethod
    async def _object(s: AsyncSession, session_id: str, object_id: str, user_id: str) -> SessionObjectRow:
        row = (
            (
                await s.execute(
                    select(SessionObjectRow).where(
                        SessionObjectRow.id == object_id,
                        SessionObjectRow.session_id == session_id,
                        SessionObjectRow.user_id == user_id,
                    )
                )
            )
            .scalars()
            .first()
        )
        if row is None:
            raise CollaborationNotFound(f"共享对象不存在：{object_id}")
        return row

    @staticmethod
    async def _event_by_key(
        s: AsyncSession, session_id: str, key: str, user_id: str
    ) -> SessionEventRow | None:
        return (
            (
                await s.execute(
                    select(SessionEventRow).where(
                        SessionEventRow.session_id == session_id,
                        SessionEventRow.user_id == user_id,
                        SessionEventRow.idempotency_key == key[:160],
                    )
                )
            )
            .scalars()
            .first()
        )

    @staticmethod
    async def _cursor(s: AsyncSession, session_id: str, consumer_id: str, user_id: str) -> SessionCursorRow:
        row = (
            (
                await s.execute(
                    select(SessionCursorRow).where(
                        SessionCursorRow.session_id == session_id,
                        SessionCursorRow.consumer_id == consumer_id,
                        SessionCursorRow.user_id == user_id,
                    )
                )
            )
            .scalars()
            .first()
        )
        if row is None:
            row = SessionCursorRow(
                session_id=session_id,
                consumer_id=consumer_id,
                user_id=user_id,
                last_event_id=0,
                updated_at=utcnow(),
            )
            s.add(row)
            await s.flush()
        return row
