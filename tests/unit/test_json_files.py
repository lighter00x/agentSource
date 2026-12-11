from __future__ import annotations

import asyncio
import copy
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx2
import pytest
from pydantic import TypeAdapter, ValidationError

from drugpaper.agent.state import AgentAnswer
from drugpaper.api.app import create_app
from drugpaper.config.settings import Settings
from drugpaper.gateway.base import ChatRequest, ChatResponse, ToolCall, Usage
from drugpaper.json_files.patch import JsonFileError, JsonLimits, Operation, apply, decode, encode
from drugpaper.json_files.schemas import CreateFile, History, PatchFile, ReadFile, ResetFile
from drugpaper.json_files.service import JsonFileService
from drugpaper.json_files.tools import json_file_tools
from drugpaper.services import Services
from drugpaper.storage.base import sha256_hex
from drugpaper.tools.protocol import ToolContext
from drugpaper.tools.registry import ToolRegistry

ROOT = Path(__file__).resolve().parents[2]
INITIAL: dict[str, Any] = {
    "base": {"image_id": "image-1", "bbox": [0, 0, 100, 100]},
    "data": {"status": "pending", "items": [], "nodes": {}, "flag": True},
}
OPS = TypeAdapter(list[Operation])


@pytest.fixture
async def env(tmp_path: Path) -> AsyncIterator[tuple[Services, str, str, dict[str, Any]]]:
    sv = Services.from_settings(
        Settings(
            _env_file=None,
            database_url=f"sqlite:///{tmp_path}/json.sqlite",
            blob_root=tmp_path / "blobs",
            runs_dir=tmp_path / "runs",
            skills_root=ROOT / "skills",
            models_config_path=ROOT / "config/models.yaml",
            skills_watch_enabled=False,
            S3_ENDPOINT_URL="",
            redis_url="",
            trace_jsonl=False,
            MINERU_URL="",
            YOLO_URL="",
            MOLPARSER_URL="",
        )
    )
    await sv.db.create_all()
    session = await sv.collaboration().create_session(goal={"summary": "JSON test"}, user_id="default")
    task = await sv.collaboration().create_task(
        session_id=session,
        agent_name="json_editor",
        description="JSON editing",
        output_schema=AgentAnswer.model_json_schema(),
        user_id="default",
    )
    initial = await sv.json_files().create(
        "default",
        session,
        CreateFile(
            logical_key="image-1",
            writer_task_id=task,
            editable_paths=["/data"],
            initial=copy.deepcopy(INITIAL),
        ),
    )
    try:
        yield sv, session, task, initial
    finally:
        await sv.aclose()


def patch(
    initial: dict[str, Any], request: str = "change-1", operations: list[dict[str, Any]] | None = None
) -> PatchFile:
    return PatchFile(
        request_id=request,
        expected_version=initial["version"],
        expected_sha256=initial["blob_ref"],
        operations=operations or [{"op": "add", "path": "/data/items/-", "value": {"name": "new"}}],
    )


async def test_versions_idempotency_and_history(env: Any) -> None:
    sv, session, task, initial = env
    service = sv.json_files()
    first = await service.patch("default", session, initial["file_id"], task, patch(initial), run_id="run1")
    replay = await service.patch("default", session, initial["file_id"], task, patch(initial), run_id="run2")
    assert first["version"] == 2 and replay["version_id"] == first["version_id"] and replay["replayed"]
    old = await service.read("default", session, ReadFile(file_id=initial["file_id"], version=1))
    current = await service.read("default", session, ReadFile(file_id=initial["file_id"]))
    assert old["value"] == INITIAL and current["value"]["data"]["items"] == [{"name": "new"}]
    assert current["value"]["base"] == INITIAL["base"]
    audit = await service.read(
        "default", session, ReadFile(file_id=initial["file_id"], version=2, part="patch")
    )
    assert audit["value"]["operations"][0]["path"] == "/data/items/-"
    with pytest.raises(JsonFileError, match="request_id"):
        await service.patch(
            "default",
            session,
            initial["file_id"],
            task,
            patch(initial, operations=[{"op": "replace", "path": "/data/status", "value": "other"}]),
        )
    with pytest.raises(JsonFileError) as conflict:
        await service.patch("default", session, initial["file_id"], task, patch(initial, "stale"))
    assert conflict.value.code == "VERSION_CONFLICT"
    history = await service.history("default", session, History(file_id=initial["file_id"], limit=1))
    assert history["versions"][0]["run_id"] == "run1" and history["next_before_version"] == 2
    older = await service.history("default", session, History(file_id=initial["file_id"], before_version=2))
    assert [v["version"] for v in older["versions"]] == [1]
    for v in [initial, first]:
        for key in ("blob_ref", "patch_blob_ref"):
            raw = await sv.store_for("default").get(v[key])
            assert sha256_hex(raw) == v[key]


@pytest.mark.parametrize(
    "operations,code",
    [
        ([{"op": "replace", "path": "/base/image_id", "value": "bad"}], "PATH_DENIED"),
        ([{"op": "add", "path": "", "value": {}}], "PATH_DENIED"),
        ([{"op": "replace", "path": "/data", "value": {}}], "PATH_DENIED"),
        ([{"op": "add", "path": "/data/nodes", "value": {}}], "PATH_DENIED"),
        (
            [
                {"op": "replace", "path": "/data/status", "value": "changed"},
                {"op": "remove", "path": "/data/missing"},
            ],
            "POINTER_NOT_FOUND",
        ),
        ([{"op": "test", "path": "/data/flag", "value": 1}], "TEST_FAILED"),
        ([{"op": "test", "path": "/data", "value": {"flag": 1}}], "TEST_FAILED"),
        ([{"op": "move", "from": "/base", "path": "/data/copied"}], "PATH_DENIED"),
    ],
)
async def test_atomic_failure_and_policy(env: Any, operations: Any, code: str) -> None:
    sv, session, task, initial = env
    with pytest.raises(JsonFileError) as error:
        await sv.json_files().patch(
            "default", session, initial["file_id"], task, patch(initial, operations=operations)
        )
    assert error.value.code == code
    value = await sv.json_files().read("default", session, ReadFile(file_id=initial["file_id"]))
    assert value["version"] == 1 and value["value"] == INITIAL


async def test_complete_operations_and_schema() -> None:
    initial = {"base": {"id": 1}, "data": {"list": ["a", "b"], "x/y": {"~key": 1}, "empty": None}}
    ops = OPS.validate_python(
        [
            {"op": "test", "path": "/data/x~1y/~0key", "value": 1.0},
            {"op": "replace", "path": "/data/list/0", "value": "changed"},
            {"op": "add", "path": "/data/list/1", "value": {"nested": True}},
            {"op": "copy", "from": "/data/x~1y", "path": "/data/copy"},
            {"op": "move", "from": "/data/copy/~0key", "path": "/data/moved"},
            {"op": "remove", "path": "/data/empty"},
        ]
    )
    value, raw = apply(initial, ops, ["/data"], JsonLimits())
    assert initial["data"]["list"] == ["a", "b"]
    assert value["data"]["list"] == ["changed", {"nested": True}, "b"]
    assert value["data"]["moved"] == 1 and json.loads(raw) == value
    for bad in [
        {"op": "remove", "path": "/x", "value": 1},
        {"op": "add", "path": "/x"},
        {"op": "replace", "path": "/bad~2", "value": None},
        {"op": "unknown", "path": "/x"},
    ]:
        with pytest.raises(ValidationError):
            OPS.validate_python([bad])


@pytest.mark.parametrize("raw", [b'{"a":1,"a":2}', b'{"n":NaN}', b'{"n":Infinity}', b"not json", b'"\xff"'])
def test_strict_source_json(raw: bytes) -> None:
    with pytest.raises(JsonFileError):
        decode(raw, JsonLimits())


async def test_writer_and_session_isolation(env: Any) -> None:
    sv, session, task, initial = env
    service = sv.json_files()
    reader = await sv.collaboration().create_task(
        session_id=session, agent_name="reader", description="Read JSON", output_schema={}, user_id="default"
    )
    value = await service.read("default", session, ReadFile(file_id=initial["file_id"]))
    assert value["value"] == INITIAL
    with pytest.raises(JsonFileError) as denied:
        await service.patch("default", session, initial["file_id"], reader, patch(initial))
    assert denied.value.code == "WRITER_DENIED"
    for user, sid in [("other", session), ("default", "other-session")]:
        with pytest.raises(JsonFileError) as hidden:
            await service.read(user, sid, ReadFile(file_id=initial["file_id"]))
        assert hidden.value.status == 404
    replay = await service.create(
        "default",
        session,
        CreateFile(logical_key="image-1", writer_task_id=task, editable_paths=["/data"], initial=INITIAL),
    )
    assert replay["replayed"]
    with pytest.raises(JsonFileError):
        await service.create(
            "default",
            session,
            CreateFile(
                logical_key="image-1", writer_task_id=reader, editable_paths=["/data"], initial=INITIAL
            ),
        )


async def test_simultaneous_requests_and_restart(env: Any) -> None:
    sv, session, task, initial = env
    other = JsonFileService(sv.db, sv.store_for)
    results = await asyncio.gather(
        sv.json_files().patch("default", session, initial["file_id"], task, patch(initial)),
        other.patch("default", session, initial["file_id"], task, patch(initial)),
    )
    assert results[0]["version_id"] == results[1]["version_id"]
    head = await other.read("default", session, ReadFile(file_id=initial["file_id"]))
    results = await asyncio.gather(
        other.patch("default", session, initial["file_id"], task, patch(head, "a")),
        sv.json_files().patch("default", session, initial["file_id"], task, patch(head, "b")),
        return_exceptions=True,
    )
    assert sum(isinstance(r, dict) for r in results) == 1
    assert sum(isinstance(r, JsonFileError) and r.code == "VERSION_CONFLICT" for r in results) == 1


async def test_reset_retains_history_and_freezes_policy(env: Any) -> None:
    sv, session, task, initial = env
    service = sv.json_files()
    changed = await service.patch("default", session, initial["file_id"], task, patch(initial))
    new_writer = await sv.collaboration().create_task(
        session_id=session,
        agent_name="json_editor",
        description="JSON editing",
        output_schema={},
        user_id="default",
    )
    body = ResetFile(
        request_id="new-attempt",
        expected_version=2,
        expected_sha256=changed["blob_ref"],
        writer_task_id=new_writer,
    )
    reset = await service.reset("default", session, initial["file_id"], body)
    replay = await service.reset("default", session, initial["file_id"], body)
    assert reset["version"] == 3 and reset["blob_ref"] == initial["blob_ref"] and replay["replayed"]
    assert (
        len((await service.history("default", session, History(file_id=initial["file_id"])))["versions"]) == 3
    )
    with pytest.raises(JsonFileError):
        await service.patch("default", session, initial["file_id"], task, patch(reset, "old-writer"))
    await service.patch("default", session, initial["file_id"], new_writer, patch(reset, "new-writer"))


async def test_read_large_values_and_pinned_pagination(env: Any) -> None:
    sv, session, task, initial = env
    service = sv.json_files()
    head = await service.patch(
        "default",
        session,
        initial["file_id"],
        task,
        patch(
            initial,
            operations=[
                {"op": "add", "path": "/data/large", "value": "x" * 10000},
                {"op": "add", "path": "/data/rows", "value": [{"text": "a" * 300} for _ in range(30)]},
            ],
        ),
    )
    page = await service.read(
        "default", session, ReadFile(file_id=initial["file_id"], pointer="/data/rows", limit=3)
    )
    assert page["has_more"] and len(page["entries"]) == 3
    await service.patch("default", session, initial["file_id"], task, patch(head, "advance"))
    pinned = await service.read(
        "default",
        session,
        ReadFile(
            file_id=initial["file_id"],
            version=page["version"],
            pointer="/data/rows",
            offset=page["next_offset"],
            limit=3,
        ),
    )
    assert pinned["version"] == 2 and pinned["offset"] == 3
    scalar = await service.read(
        "default", session, ReadFile(file_id=initial["file_id"], pointer="/data/large")
    )
    assert scalar["value_omitted"] and "value" not in scalar


async def test_limits_and_persistence_failure(env: Any, monkeypatch: Any) -> None:
    sv, session, task, initial = env
    service = sv.json_files()
    small = JsonFileService(sv.db, sv.store_for, JsonLimits(max_changed_bytes=10))
    with pytest.raises(JsonFileError) as error:
        await small.patch("default", session, initial["file_id"], task, patch(initial))
    assert error.value.code == "LIMIT_EXCEEDED"

    async def fail(user: str, raw: bytes) -> str:
        raise OSError("disk unavailable")

    monkeypatch.setattr(service, "_put", fail)
    with pytest.raises(OSError):
        await service.patch("default", session, initial["file_id"], task, patch(initial))
    assert (await service.read("default", session, ReadFile(file_id=initial["file_id"])))["version"] == 1
    with pytest.raises(JsonFileError):
        encode({"nested": {"again": {}}}, JsonLimits(max_depth=1))


async def test_tool_registry_and_api_entry(env: Any, monkeypatch: Any) -> None:
    sv, session, task, initial = env
    registry = ToolRegistry(json_file_tools(sv.json_files()))
    ctx = ToolContext(run_id="run", trace_id="run", session_id=session, task_id=task)
    call = ToolCall(id="read", name="read_json", arguments={"file_id": initial["file_id"]})
    result = await registry.invoke(ctx, call)
    assert result.ok and initial["blob_ref"] in result.refs
    assert not (await registry.invoke(ctx, call, allowed=set())).ok
    assert not (await registry.invoke(ctx.model_copy(update={"session_id": None}), call)).ok
    assert not (await registry.invoke(ctx, ToolCall(id="bad", name="patch_json", arguments={}))).ok
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=create_app(sv)), base_url="http://t"
    ) as http:
        prefix = f"/api/v1/agent-sessions/{session}/json-files"
        data = (await http.get(prefix + f"/{initial['file_id']}")).json()
        assert data["value"] == INITIAL
        numbered = await http.get(
            prefix + f"/{initial['file_id']}", params={"version": 1, "offset": 0, "limit": 1}
        )
        assert numbered.status_code == 200, numbered.text
        assert numbered.json()["version"] == 1
        response = await http.post(
            prefix + f"/{initial['file_id']}/patch",
            json={**patch(initial).model_dump(by_alias=True), "writer_task_id": task},
        )
        assert response.status_code == 200, response.text
        assert (await http.get(prefix)).json()["files"][0]["version"] == 2
        assert len((await http.get(prefix + f"/{initial['file_id']}/versions")).json()["versions"]) == 2
        assert (
            await http.get(prefix + f"/{initial['file_id']}", params={"pointer": "bad"})
        ).status_code == 422

    async def crash(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("unexpected failure")

    monkeypatch.setattr(sv.json_files(), "read", crash)
    failed = await registry.invoke(ctx, call)
    assert not failed.ok and not failed.refs


async def test_runner_json_editor_real_tools(env: Any) -> None:
    sv, session, task, initial = env

    class Model:
        calls = 0

        async def chat(self, req: ChatRequest, *, task: str = "default") -> ChatResponse:
            self.calls += 1
            if self.calls == 1:
                tool = ToolCall(id="read", name="read_json", arguments={"file_id": initial["file_id"]})
            elif self.calls == 2:
                data = json.loads(next(m.content for m in reversed(req.messages) if m.role == "tool"))["data"]
                tool = ToolCall(
                    id="patch",
                    name="patch_json",
                    arguments={"file_id": initial["file_id"], **patch(data).model_dump(by_alias=True)},
                )
            else:
                tool = ToolCall(
                    id="done",
                    name="submit_answer",
                    arguments={
                        "answer": "JSON updated",
                        "citations": [{"ref": initial["file_id"]}],
                        "warnings": [],
                    },
                )
            return ChatResponse(tool_calls=[tool], model="fake", usage=Usage(input_tokens=1, output_tokens=1))

    sv.model_override = Model()
    await sv.collaboration().start_task(session, task, user_id="default", run_id="run-json")
    runner = await sv.runner()
    result = await runner.run(
        "json_editor", f"Edit {initial['file_id']}", session_id=session, task_id=task, run_id="run-json"
    )
    assert result.stop_reason == "answered", result.error
    assert (await sv.json_files().read("default", session, ReadFile(file_id=initial["file_id"])))[
        "version"
    ] == 2


async def test_sql_failure_rolls_back_head_and_revision(env: Any) -> None:
    from sqlalchemy import event

    sv, session, task, initial = env

    def fail(conn: Any, cursor: Any, statement: str, parameters: Any, context: Any, many: bool) -> None:
        if statement.startswith("INSERT INTO json_file_versions"):
            raise RuntimeError("simulated version insert failure")

    event.listen(sv.db.engine.sync_engine, "before_cursor_execute", fail)
    try:
        with pytest.raises(RuntimeError, match="version insert"):
            await sv.json_files().patch("default", session, initial["file_id"], task, patch(initial))
    finally:
        event.remove(sv.db.engine.sync_engine, "before_cursor_execute", fail)
    value = await sv.json_files().read("default", session, ReadFile(file_id=initial["file_id"]))
    assert value["version"] == 1 and value["value"] == INITIAL
    assert (
        len(
            (await sv.json_files().history("default", session, History(file_id=initial["file_id"])))[
                "versions"
            ]
        )
        == 1
    )


async def test_source_document_deletion_preserves_json_snapshots(env: Any) -> None:
    from drugpaper.persistence.models import DocumentRow

    sv, session, task, initial = env
    pdf = await sv.store_for("default").put(b"%PDF-fake-source", "application/pdf")
    async with sv.db.session() as sql:
        sql.add(
            DocumentRow(
                id="doc-json-source",
                user_id="default",
                filename="source.pdf",
                pdf_blob_ref=pdf,
                sha256=pdf,
                bytes=16,
                status="parsed",
                parse_result={"files": [{"path": "original.json", "blob_ref": initial["blob_ref"]}]},
            )
        )
    await sv.documents().delete("doc-json-source", user_id="default")
    assert (await sv.json_files().read("default", session, ReadFile(file_id=initial["file_id"])))[
        "value"
    ] == INITIAL


async def test_sqlite_incremental_migration(tmp_path: Path) -> None:
    from drugpaper.persistence.db import Database
    from drugpaper.persistence.migrate import upgrade_async

    url = f"sqlite:///{tmp_path}/migration.sqlite"
    await upgrade_async(url, "0005_text_contexts")
    await upgrade_async(url)
    db = Database(url)
    try:
        from sqlalchemy import inspect

        async with db.engine.connect() as sql:
            tables = await sql.run_sync(lambda c: inspect(c).get_table_names())
            assert "json_files" in tables and "json_file_versions" in tables
    finally:
        await db.dispose()


def test_read_cursor_advances_for_large_combined_entry() -> None:
    from drugpaper.json_files.service import fragment

    value = {"k" * 1945: "x" * 3998, "other": "x" * 5000}
    page = fragment(value, 0, 10)
    assert page["entries"]
    assert page["next_offset"] > 0 if page["has_more"] else len(page["entries"]) == len(value)
    assert page["entries"][0]["value_omitted"]
