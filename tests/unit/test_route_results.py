"""The viewer reads the final artifact, with scoped source/version checks and no inference."""

from __future__ import annotations

import asyncio
import copy
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import delete, select

from drugpaper.api.app import create_app
from drugpaper.config.settings import Settings
from drugpaper.documents.route_extraction.export import export_route_artifact
from drugpaper.documents.route_extraction.results import RouteResultError
from drugpaper.documents.route_extraction.visualization import show_route_graph_tool
from drugpaper.domain.ids import new_id
from drugpaper.gateway.base import ChatRequest, ChatResponse, ToolCall
from drugpaper.json_files.schemas import CreateFile
from drugpaper.persistence.models import ArtifactRow, DocumentRow, JsonFileRow, JsonFileVersionRow
from drugpaper.services import Services
from drugpaper.storage.documents import LocalDocumentStore
from drugpaper.tools.protocol import ToolContext
from drugpaper.tools.registry import ToolRegistry

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
async def env(tmp_path: Path) -> AsyncIterator[Any]:
    sv = Services.from_settings(
        Settings(
            _env_file=None,
            database_url=f"sqlite:///{tmp_path}/viewer.db",
            blob_root=tmp_path / "blobs",
            runs_dir=tmp_path / "runs",
            redis_url="",
            trace_jsonl=False,
            skills_watch_enabled=False,
            S3_ENDPOINT_URL="",
            MINERU_URL="",
            YOLO_URL="",
            MOLPARSER_URL="",
        )
    )
    await sv.db.create_all()
    store = sv.store_for("default")
    image = await store.put(b"original image", "image/jpeg")
    layout = [
        {
            "page_idx": 0,
            "para_blocks": [
                {
                    "type": "image_body",
                    "confirmed_index": 0,
                    "bbox": [0, 0, 100, 100],
                    "merged_img_path": "merged_images/a.jpg",
                }
            ],
        }
    ]
    layout_ref = await store.put(json.dumps(layout).encode(), "application/json")
    source = {
        "document_id": "doc",
        "block_ref": "blk:0:0",
        "layout_blob_ref": layout_ref,
        "source_image_blob_ref": image,
        "parse_generation": 0,
    }
    async with sv.db.session("default") as sql:
        sql.add(
            DocumentRow(
                id="doc",
                user_id="default",
                filename="paper.pdf",
                pdf_blob_ref="a" * 64,
                sha256="a" * 64,
                bytes=10,
                status="parsed",
                parse_generation=0,
                parse_result={
                    "files": [
                        {"path": "paper_layout.json", "blob_ref": layout_ref},
                        {"path": "merged_images/a.jpg", "blob_ref": image, "content_type": "image/jpeg"},
                    ]
                },
            )
        )
    route = json.loads((ROOT / "docs/validation/figure2-route-and-molecules-2026-12-12.json").read_text())[
        "route"
    ]

    async def deliver(
        *, status: str = "completed", artifact_status: str = "completed", **changes: Any
    ) -> str:
        session = await sv.collaboration().create_session(goal={"summary": "viewer"})
        task = await sv.collaboration().create_task(
            session_id=session,
            agent_name="route_extractor",
            description="viewer",
            output_schema={"type": "object"},
        )
        frozen = {**source, **changes.pop("source", {})}
        receipt = await sv.json_files().create(
            "default",
            session,
            CreateFile(
                logical_key=new_id("key"),
                writer_task_id=task,
                editable_paths=["/route"],
                initial={"identity": {"session_id": session, "task_id": task}, "source": frozen, "route": {}},
            ),
        )
        artifact_id = new_id("art")
        payload = {
            "schema_version": "2.0",
            "representation": "inline_smiles",
            "status": status,
            "file_id": receipt["file_id"],
            "file_version": receipt["version"],
            "file_sha256": receipt["blob_ref"],
            "chemical_content_reviewed": False,
            "route": copy.deepcopy(route),
            **changes,
        }
        async with sv.db.session("default") as sql:
            sql.add(
                ArtifactRow(
                    id=artifact_id,
                    user_id="default",
                    scope_id="doc",
                    target_ref=receipt["file_id"],
                    artifact_type="single_route_extraction",
                    work_unit_key=new_id("work"),
                    version=1,
                    payload=payload,
                    status=artifact_status,
                    is_active=True,
                )
            )
        return artifact_id

    aid = await deliver()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=create_app(sv)), base_url="http://test"
    ) as client:
        yield sv, client, source, route, aid, deliver
    await sv.aclose()


async def test_reads_actual_final_json_without_changing_it(env: Any) -> None:
    sv, client, source, route, aid, _ = env
    r = await client.get("/api/v1/documents/doc/route-result", params={"block_ref": "blk:0:0"})
    assert r.status_code == 200, r.text
    result = r.json()
    assert result["status"] == "ready" and result["artifact_id"] == aid
    assert result["source"] == source
    assert result["result"]["route"] == route
    assert sum(len(n.get("groups", [])) for n in route["nodes"].values()) == 25
    async with sv.db.session("default") as sql:
        artifact = await sql.get(ArtifactRow, aid)
        assert artifact.payload["route"] == route


async def test_exports_routes_by_frozen_region_and_artifact_version(env: Any, tmp_path: Path) -> None:
    sv, _, _, _, single, deliver = env
    multi = await deliver(source={"block_ref": "blk:4:3"}, schema_version="1.0", status="needs_review")
    invalid = await deliver(file_sha256="b" * 64)
    async with sv.db.session("default") as sql:
        old = await sql.get(ArtifactRow, multi)
        old.target_ref = "blk:4:3"  # Older delivery stored the region as target.
        old.is_active = False
        old.status = "superseded"
        expected_payload = old.payload
    documents = (LocalDocumentStore(tmp_path / "documents", "default"),)
    base = tmp_path / "documents" / "default" / ("a" * 16) / "figure_results"
    (current,) = await export_route_artifact(sv.db, sv.store_for, documents, single, user_id="default")
    (historical,) = await export_route_artifact(sv.db, sv.store_for, documents, multi, user_id="default")
    assert Path(current) == base / "page-1-region-0" / single / "route_result.json"
    assert Path(historical) == base / "page-5-region-3" / multi / "route_result.json"
    contents = await asyncio.to_thread(Path(historical).read_bytes)
    saved = json.loads(contents)
    assert saved["source"]["block_ref"] == "blk:4:3"
    assert saved["result"] == expected_payload
    assert await export_route_artifact(sv.db, sv.store_for, documents, multi, user_id="default") == (
        historical,
    )
    assert await asyncio.to_thread(Path(historical).read_bytes) == contents
    with pytest.raises(RouteResultError, match="工作版本不一致"):
        await export_route_artifact(sv.db, sv.store_for, documents, invalid, user_id="default")
    with pytest.raises(RouteResultError, match="找不到"):
        await export_route_artifact(sv.db, sv.store_for, documents, single, user_id="other")


@pytest.mark.parametrize(
    "changes,expected",
    [
        ({"status": "needs_review", "artifact_status": "needs_review"}, "needs_review"),
        ({"status": "structure_completed", "representation": "indexed"}, "structure_only"),
        ({"schema_version": "1.0"}, "unsupported"),
        ({"file_sha256": "b" * 64}, "stale"),
        ({"source": {"layout_blob_ref": "c" * 64}}, "stale"),
        ({"source": {"parse_generation": 1}}, "stale"),
        ({"source": {"source_image_blob_ref": "d" * 64}}, "stale"),
    ],
)
async def test_never_falls_back_to_older_success(env: Any, changes: dict[str, Any], expected: str) -> None:
    _, client, _, _, old, deliver = env
    new = await deliver(**changes)
    r = await client.get("/api/v1/documents/doc/route-result", params={"block_ref": "blk:0:0"})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == expected
    assert r.json()["artifact_id"] == new != old
    assert r.json()["result"] is None


async def test_newer_file_head_invalidates_artifact(env: Any) -> None:
    sv, client, _, _, _, _ = env
    async with sv.db.session("default") as sql:
        file = await sql.scalar(select(JsonFileRow))
        file.head_version += 1
    r = await client.get("/api/v1/documents/doc/route-result", params={"block_ref": "blk:0:0"})
    assert r.json()["status"] == "stale" and r.json()["result"] is None


async def test_absence_scope_and_query_validation(env: Any) -> None:
    sv, client, _, _, _, _ = env
    for path, params, status in [
        ("doc", {"block_ref": "bad"}, 422),
        ("doc", {"block_ref": "blk:0:9"}, 404),
        ("missing", {"block_ref": "blk:0:0"}, 404),
    ]:
        assert (
            await client.get(f"/api/v1/documents/{path}/route-result", params=params)
        ).status_code == status
    async with sv.db.session("default") as sql:
        await sql.execute(delete(ArtifactRow))
    r = await client.get("/api/v1/documents/doc/route-result", params={"block_ref": "blk:0:0"})
    assert r.json()["status"] == "not_found"
    async with sv.db.session("default") as sql:
        doc = await sql.get(DocumentRow, "doc")
        doc.user_id = "other"
    assert (
        await client.get("/api/v1/documents/doc/route-result", params={"block_ref": "blk:0:0"})
    ).status_code == 404


async def test_other_region_and_other_user_artifacts_are_not_used(env: Any) -> None:
    sv, client, _, _, aid, deliver = env
    await deliver(source={"block_ref": "blk:0:9"})
    foreign = await deliver()
    async with sv.db.session("default") as sql:
        artifact = await sql.get(ArtifactRow, foreign)
        artifact.user_id = "other"
    r = await client.get("/api/v1/documents/doc/route-result", params={"block_ref": "blk:0:0"})
    assert r.json()["artifact_id"] == aid


async def test_invalid_final_route_fails_explicitly(env: Any) -> None:
    _, client, _, _, _, deliver = env
    await deliver(route={"nodes": "broken", "steps": {}})
    r = await client.get("/api/v1/documents/doc/route-result", params={"block_ref": "blk:0:0"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "INVALID_RESULT"


async def test_missing_snapshot_and_reparse_are_explicit(env: Any) -> None:
    sv, client, _, _, _, _ = env
    async with sv.db.session("default") as sql:
        version = await sql.scalar(select(JsonFileVersionRow))
        ref = version.blob_ref
    await sv.store_for("default").delete(ref)
    r = await client.get("/api/v1/documents/doc/route-result", params={"block_ref": "blk:0:0"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "SOURCE_UNAVAILABLE"
    async with sv.db.session("default") as sql:
        doc = await sql.get(DocumentRow, "doc")
        doc.status = "parsing"
    r = await client.get("/api/v1/documents/doc/route-result", params={"block_ref": "blk:0:0"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "SOURCE_STALE"


async def test_artifact_id_never_switches_to_newer_result(env: Any) -> None:
    _, client, _, route, aid, deliver = env
    await deliver(status="needs_review", artifact_status="needs_review")
    r = await client.get(f"/api/v1/route-graphs/{aid}")
    assert r.status_code == 200, r.text
    assert r.json()["artifact_id"] == aid and r.json()["result"]["route"] == route
    assert len(r.json()["payload_sha256"]) == 64


async def test_explicit_historical_artifact_binds_saved_version(env: Any) -> None:
    sv, client, _, _, aid, _ = env
    async with sv.db.session("default") as sql:
        file = await sql.scalar(select(JsonFileRow))
        file.head_version += 1
        artifact = await sql.get(ArtifactRow, aid)
        artifact.is_active = False
    latest = await client.get("/api/v1/documents/doc/route-result", params={"block_ref": "blk:0:0"})
    assert latest.json()["status"] == "not_found"
    pinned = await client.get(f"/api/v1/route-graphs/{aid}")
    assert pinned.status_code == 200, pinned.text
    assert pinned.json()["status"] == "ready" and pinned.json()["historical"]
    assert pinned.json()["result"]["file_version"] == 1


@pytest.mark.parametrize(
    "changes,code",
    [
        ({"file_sha256": "b" * 64}, "INVALID_RESULT"),
        ({"file_version": 99}, "INVALID_RESULT"),
        ({"file_version": True}, "INVALID_RESULT"),
    ],
)
async def test_explicit_artifact_rejects_missing_or_forged_version(
    env: Any, changes: dict[str, Any], code: str
) -> None:
    _, client, _, _, _, deliver = env
    aid = await deliver(**changes)
    r = await client.get(f"/api/v1/route-graphs/{aid}")
    assert r.status_code == 409 and r.json()["error"]["code"] == code


async def test_show_tool_registry_contract_and_real_refs(env: Any) -> None:
    sv, client, _, route, aid, _ = env
    registry = ToolRegistry([show_route_graph_tool(sv.db, sv.store_for)])
    ctx = ToolContext(run_id="graph-test", trace_id="graph-test", scope_id="doc")
    call = ToolCall(id="graph", name="show_route_graph", arguments={"artifact_id": aid})
    result = await registry.invoke(ctx, call, allowed={"show_route_graph"})
    assert result.ok and result.refs == [aid]
    assert result.data["url"] == f"/graphs/routes/{aid}"
    assert result.data["node_count"] == len(route["nodes"])
    assert result.data["step_count"] == len(route["steps"])
    assert "route" not in result.data  # the model gets a reference, not duplicated graph facts
    loaded = (await client.get(f"/api/v1/route-graphs/{aid}")).json()
    assert loaded["payload_sha256"] == result.data["payload_sha256"]
    assert loaded["result"]["route"] == route
    denied = await registry.invoke(ctx, call, allowed=set())
    assert not denied.ok and not denied.refs
    bad = call.model_copy(update={"arguments": {"artifact_id": aid, "user_id": "other"}})
    assert not (await registry.invoke(ctx, bad, allowed={"show_route_graph"})).ok
    wrong = call.model_copy(update={"arguments": {"artifact_id": "../private"}})
    assert not (await registry.invoke(ctx, wrong, allowed={"show_route_graph"})).ok
    for changes in ({"user_id": "other"}, {"scope_id": "other"}, {"session_id": "unrelated"}):
        forbidden = await registry.invoke(ctx.model_copy(update=changes), call, allowed={"show_route_graph"})
        assert not forbidden.ok and not forbidden.refs
        assert "NOT_FOUND" in forbidden.error


async def test_show_tool_failure_and_unfinished_artifact(env: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from drugpaper.documents.route_extraction import visualization

    sv, _, _, _, _, deliver = env
    aid = await deliver(status="needs_review", artifact_status="needs_review")
    registry = ToolRegistry([show_route_graph_tool(sv.db, sv.store_for)])
    ctx = ToolContext(run_id="graph-failure", trace_id="graph-failure")
    call = ToolCall(id="graph", name="show_route_graph", arguments={"artifact_id": aid})
    result = await registry.invoke(ctx, call, allowed={"show_route_graph"})
    assert not result.ok and not result.refs and "ROUTE_NOT_READY" in result.error

    async def fail(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("storage offline")

    monkeypatch.setattr(visualization, "read_route_artifact", fail)
    result = await registry.invoke(ctx, call, allowed={"show_route_graph"})
    assert not result.ok and not result.refs and "storage offline" in result.error


@pytest.mark.parametrize("agent", ["assistant", "doc_qa"])
async def test_agent_http_returns_visualization_link_without_reextracting(env: Any, agent: str) -> None:
    sv, client, _, _, aid, _ = env

    class Model:
        async def chat(self, req: ChatRequest, *, task: str = "default") -> ChatResponse:
            last = req.messages[-1]
            if last.role == "tool" and last.name == "show_route_graph":
                result = json.loads(last.text())
                assert result["ok"] and result["data"]["artifact_id"] == aid
                return ChatResponse(
                    tool_calls=[
                        ToolCall(
                            id="answer",
                            name="submit_answer",
                            arguments={
                                "answer": f"[查看流程图]({result['data']['url']})",
                                "citations": [{"ref": aid, "quote": None}],
                                "warnings": [],
                            },
                        )
                    ]
                )
            assert "show_route_graph" in {t.name for t in req.tools}
            return ChatResponse(
                tool_calls=[ToolCall(id="show", name="show_route_graph", arguments={"artifact_id": aid})]
            )

    sv.model_override = Model()
    r = await client.post(
        f"/api/v1/agents/{agent}/runs",
        json={
            "input": "Show the saved graph",
            **({"scope_id": "doc"} if agent == "doc_qa" else {}),
        },
    )
    assert r.status_code == 200, r.text
    result = r.json()
    assert result["stop_reason"] == "answered" and result["tool_calls"] == 1
    assert f"/graphs/routes/{aid}" in result["answer"]["answer"]
    assert (await client.get(f"/api/v1/route-graphs/{aid}")).json()["status"] == "ready"


async def test_other_graph_ids_and_topology_need_no_figure_specific_branch(env: Any) -> None:
    _, client, _, _, _, deliver = env
    route = {"nodes": {}, "steps": {}, "catalog_roles": {}, "evidence": {}, "unresolved": []}
    for key, smiles in [("arbitrary_start", "CC"), ("another_product", "CCC"), ("branch", "CO")]:
        route["nodes"][key] = {
            "kind": "concrete",
            "references": [key],
            "description": "independent synthetic fixture",
            "evidence": [],
            "smiles": smiles,
        }
    route["steps"]["unrelated_step"] = {
        "reactants": ["arbitrary_start"],
        "products": ["another_product", "branch"],
        "label": "b",
        "display_order": 0,
        "relation_kind": "reaction",
        "direction": "reversible",
        "conditions_status": "reported",
        "conditions": [{"label": "i", "text": "80 °C", "evidence": []}],
        "evidence": [],
    }
    aid = await deliver(route=route)
    r = await client.get(f"/api/v1/route-graphs/{aid}")
    assert r.status_code == 200, r.text
    assert r.json()["result"]["route"] == route


async def test_route_discovery_and_authoritative_fragment_reads(env: Any) -> None:
    from drugpaper.documents.route_extraction.reading import route_reading_tools

    sv, client, source, route, aid, _ = env
    registry = ToolRegistry(route_reading_tools(sv.db, sv.store_for))
    ctx = ToolContext(run_id="read", trace_id="read", scope_id="doc")
    lookup = ToolCall(id="lookup", name="lookup_route_result", arguments={"block_ref": "blk:0:0"})
    found = await registry.invoke(ctx, lookup, allowed={"lookup_route_result"})
    assert found.ok and found.refs == [aid]
    assert found.data["status"] == "ready" and found.data["member_count"] == 25
    assert "route" not in found.data and "result" not in found.data
    pointer = "/route/nodes/n1/groups/0"
    call = ToolCall(
        id="read", name="inspect_route_result", arguments={"artifact_id": aid, "pointer": pointer}
    )
    result = await registry.invoke(ctx, call, allowed={"inspect_route_result"})
    assert result.ok and result.refs == [aid]
    assert result.data["value"] == route["nodes"]["n1"]["groups"][0]
    assert result.data["source"] == source
    assert result.data["source_pointer"] == pointer
    assert result.data["source_object_id"] == aid
    assert result.data["source_payload_sha256"] == found.data["payload_sha256"]
    assert result.data["chemical_content_reviewed"] is False
    # Reading never updates the payload or the working head.
    saved = (await client.get(f"/api/v1/route-graphs/{aid}")).json()
    assert saved["result"]["route"] == route
    assert saved["payload_sha256"] == result.data["source_payload_sha256"]
    page = await registry.invoke(
        ctx,
        call.model_copy(update={"arguments": {"artifact_id": aid, "pointer": "/route/nodes", "limit": 1}}),
    )
    assert page.ok and page.data["value_omitted"] and page.data["has_more"]
    assert page.data["next_offset"] == 1
    next_page = await registry.invoke(
        ctx,
        call.model_copy(
            update={"arguments": {"artifact_id": aid, "pointer": "/route/nodes", "offset": 1, "limit": 1}}
        ),
    )
    assert next_page.ok and next_page.data["entries"][0]["key"] != page.data["entries"][0]["key"]


async def test_route_readers_reject_bad_scope_parameters_and_storage_errors(
    env: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from drugpaper.documents.route_extraction import reading

    sv, _, _, _, aid, deliver = env
    registry = ToolRegistry(reading.route_reading_tools(sv.db, sv.store_for))
    ctx = ToolContext(run_id="deny-read", trace_id="deny-read", scope_id="doc")
    for name, args in [
        ("lookup_route_result", {"block_ref": "blk:0:0"}),
        ("inspect_route_result", {"artifact_id": aid}),
    ]:
        call = ToolCall(id=name, name=name, arguments=args)
        assert not (await registry.invoke(ctx, call, allowed=set())).ok
        for changes in (
            {"scope_id": None},
            {"scope_id": "other"},
            {"user_id": "other"},
            {"session_id": "other"},
        ):
            result = await registry.invoke(ctx.model_copy(update=changes), call)
            # A lookup in an empty authorized session has no result, not another session's artifact.
            assert not result.ok or result.data["status"] == "not_found"
            assert not result.refs
        invalid = await registry.invoke(
            ctx, call.model_copy(update={"arguments": {**args, "user_id": "other"}})
        )
        assert not invalid.ok and not invalid.refs
    for changes in (
        {"pointer": "not/a/pointer"},
        {"pointer": "/missing"},
        {"pointer": "/bad~2escape"},
        {"limit": 21},
        {"offset": -1},
    ):
        result = await registry.invoke(
            ctx, ToolCall(id="bad", name="inspect_route_result", arguments={"artifact_id": aid, **changes})
        )
        assert not result.ok and not result.refs
    partial = await deliver(status="structure_completed")
    result = await registry.invoke(
        ctx, ToolCall(id="partial", name="inspect_route_result", arguments={"artifact_id": partial})
    )
    assert not result.ok and "ROUTE_NOT_READY" in result.error
    found = await registry.invoke(
        ctx, ToolCall(id="partial-find", name="lookup_route_result", arguments={"block_ref": "blk:0:0"})
    )
    assert found.data["status"] == "structure_only"  # never silently falls back to old success

    async def fail(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("storage offline")

    monkeypatch.setattr(reading, "read_route_result", fail)
    result = await registry.invoke(
        ctx, ToolCall(id="offline-find", name="lookup_route_result", arguments={"block_ref": "blk:0:0"})
    )
    assert not result.ok and not result.refs and "storage offline" in result.error
    monkeypatch.setattr(reading, "read_route_artifact", fail)
    result = await registry.invoke(
        ctx, ToolCall(id="offline", name="inspect_route_result", arguments={"artifact_id": aid})
    )
    assert not result.ok and not result.refs and "storage offline" in result.error


@pytest.mark.parametrize("restricted_session", [False, True])
async def test_nested_explorer_reads_saved_route_and_returns_provenance(
    env: Any, restricted_session: bool
) -> None:
    from drugpaper.documents.explorer import ExploreFinding, explore_document_tool

    sv, _, _, route, aid, _ = env
    pointer = "/route/nodes/n1/groups/0"
    session = (
        await sv.collaboration().create_session(goal={"summary": "separate read scope"})
        if restricted_session
        else None
    )
    history: list[str] = []

    class Model:
        async def chat(self, req: ChatRequest, *, task: str = "default") -> ChatResponse:
            names = {t.name for t in req.tools}
            assert {"lookup_route_result", "inspect_route_result", "search_layout"} <= names
            last = req.messages[-1]
            if last.role != "tool":
                call = ToolCall(id="find", name="lookup_route_result", arguments={"block_ref": "blk:0:0"})
            else:
                history.append(last.name)
                result = json.loads(last.text())
                assert result["ok"]
                if last.name == "lookup_route_result":
                    assert result["data"]["artifact_id"] == aid and "route" not in result["data"]
                    call = ToolCall(
                        id="read",
                        name="inspect_route_result",
                        arguments={"artifact_id": aid, "pointer": pointer},
                    )
                else:
                    data = result["data"]
                    assert data["value"] == route["nodes"]["n1"]["groups"][0]
                    finding = ExploreFinding(
                        kind="route",
                        ref=aid,
                        relevance="保存的展开成员",
                        **{
                            k: data[k]
                            for k in ("source_object_id", "source_pointer", "source_payload_sha256")
                        },
                    )
                    call = ToolCall(
                        id="answer",
                        name="submit_answer",
                        arguments={
                            "query": "该图第一个展开成员",
                            "findings": [finding.model_dump()],
                            "conclusion": "已读取保存的展开成员；未进行重新识别或解析。",
                            "gaps": [],
                            "confidence": "high",
                        },
                    )
            return ChatResponse(tool_calls=[call])

    sv.model_override = Model()
    registry = ToolRegistry([explore_document_tool(sv.db, sv.runner)])
    result = await registry.invoke(
        ToolContext(
            run_id="parent-read",
            trace_id="parent-read",
            scope_id="doc",
            session_id=session,
        ),
        ToolCall(id="explore", name="explore_document", arguments={"query": "该图第一个展开成员"}),
    )
    if restricted_session:
        assert not result.ok and result.refs == [] and history == []
        assert "SESSION_EXPLORATION_UNSUPPORTED" in result.error
        return
    assert result.ok, result.error
    assert result.refs == [aid]
    assert history == ["lookup_route_result", "inspect_route_result"]
    assert result.data["findings"][0]["source_pointer"] == pointer
    assert result.data["findings"][0]["source_object_id"] == aid


@pytest.mark.parametrize("missing", ["source_object_id", "source_pointer", "source_payload_sha256"])
def test_route_findings_require_complete_provenance(missing: str) -> None:
    from pydantic import ValidationError

    from drugpaper.documents.explorer import ExploreFinding

    data = {
        "kind": "route",
        "ref": "art_saved",
        "relevance": "saved value",
        "source_object_id": "art_saved",
        "source_pointer": "/route/nodes/start",
        "source_payload_sha256": "a" * 64,
    }
    data.pop(missing)
    with pytest.raises(ValidationError, match="route finding requires"):
        ExploreFinding.model_validate(data)
