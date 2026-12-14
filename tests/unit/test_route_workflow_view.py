"""Saved structures remain visible for both topologies before final hydration delivery."""

from __future__ import annotations

import copy
from typing import Any

import pytest
from sqlalchemy import select
from test_route_results import env as env

from drugpaper.documents.route_extraction.review_consistency import digest
from drugpaper.documents.route_extraction.views import read_route_view
from drugpaper.json_files.schemas import CreateFile
from drugpaper.persistence.models import ArtifactRow, JsonFileRow, RouteExtractionRow


def indexed_route(*, multiple: bool = True) -> dict[str, Any]:
    nodes = {
        key: {
            "kind": "concrete",
            "molecule_index": i,
            "references": [key],
            "description": "saved node",
            "evidence": [],
        }
        for i, key in enumerate(["start", "reagent", "product", "other_input", "other_product"])
    }
    step = {
        "reactants": ["start", "reagent"],
        "products": ["product"],
        "label": "a",
        "display_order": 0,
        "relation_kind": "reaction",
        "conditions_status": "reported",
        "conditions": [{"label": "a", "text": "original condition", "evidence": []}],
        "evidence": [],
    }
    steps = {"couple": step}
    if multiple:
        steps["separate"] = {
            **step,
            "reactants": ["other_input"],
            "products": ["other_product"],
            "display_order": 1,
        }
    else:
        nodes = {key: value for key, value in nodes.items() if key not in {"other_input", "other_product"}}
    return {"nodes": nodes, "steps": steps, "evidence": {}, "catalog_roles": {}, "unresolved": []}


async def working(
    env: Any, *, multiple: bool = True, **source_changes: Any
) -> tuple[str, str, dict[str, Any]]:
    sv, _, source, _, _, _ = env
    session = await sv.collaboration().create_session(goal={"summary": "workflow view"})
    task = await sv.collaboration().create_task(
        session_id=session,
        agent_name="route_extractor",
        description="workflow",
        output_schema={"type": "object"},
    )
    route = indexed_route(multiple=multiple)
    initial = {
        "identity": {"schema_version": "route-draft-1", "session_id": session, "task_id": task},
        "source": {**source, **source_changes},
        "route": route,
        "molecule_catalog": {"molecules": []},
        "hydration": {"nodes": {}, "members": {"member": {"status": "pending"}}, "unresolved": []},
    }
    receipt = await sv.json_files().create(
        "default",
        session,
        CreateFile(
            logical_key="workflow",
            writer_task_id=task,
            editable_paths=["/route", "/hydration"],
            initial=initial,
        ),
    )
    async with sv.db.session("default") as sql:
        sql.add(
            RouteExtractionRow(
                id=receipt["file_id"],
                user_id="default",
                session_id=session,
                task_id=task,
                owner_run_id="test-view-run",
                state={
                    "phase": "hydration",
                    "status": "interrupted",
                    "structure_reviews": 1,
                    "format_checks": 0,
                    "approved_route_digest": digest(route),
                    "feedback": {"interrupted": "input limit"},
                },
            )
        )
    return receipt["file_id"], session, route


@pytest.mark.parametrize("multiple", [False, True])
async def test_indexed_preview_without_artifact_does_not_mask_with_old_delivery(
    env: Any, multiple: bool
) -> None:
    sv, client, _, _, _, _ = env
    file_id, _, route = await working(env, multiple=multiple)
    response = await client.get("/api/v1/documents/doc/route-result", params={"block_ref": "blk:0:0"})
    assert response.status_code == 200, response.text
    page = response.json()
    assert page["status"] == "working" and page["result"] is None and page["artifact_id"] is None
    assert page["preview"]["file_id"] == file_id and page["preview"]["route"] == route
    assert page["preview"]["representation"] == "indexed"
    assert page["progress"]["structure_approved"] and page["progress"]["status"] == "interrupted"
    assert page["progress"]["hydration_members"] == {"pending": 1}
    async with sv.db.session("default") as sql:
        file = await sql.scalar(select(JsonFileRow).where(JsonFileRow.id == file_id))
        assert file.head_version == 1
        assert not (await sql.scalar(select(ArtifactRow).where(ArtifactRow.target_ref == file_id)))


async def test_preview_scope_staleness_and_approval_invalidation(env: Any) -> None:
    sv, _, _, _, _, _ = env
    file_id, _, _ = await working(env)
    page = await read_route_view(
        sv.db, sv.store_for, user_id="default", document_id="doc", block_ref="blk:0:0", session_id="other"
    )
    assert page["status"] == "not_found"
    async with sv.db.session("default") as sql:
        control = await sql.scalar(select(RouteExtractionRow).where(RouteExtractionRow.id == file_id))
        control.state = {**control.state, "approved_route_digest": "different"}
    page = await read_route_view(
        sv.db, sv.store_for, user_id="default", document_id="doc", block_ref="blk:0:0"
    )
    assert page["status"] == "working" and not page["progress"]["structure_approved"]
    await working(env, parse_generation=999)
    page = await read_route_view(
        sv.db, sv.store_for, user_id="default", document_id="doc", block_ref="blk:0:0"
    )
    assert page["status"] == "stale" and page["preview"] is None


async def test_exact_completed_delivery_wins_over_its_preview(env: Any) -> None:
    sv, client, _, final_route, _, _ = env
    file_id, _, _ = await working(env)
    async with sv.db.session("default") as sql:
        file = await sql.scalar(select(JsonFileRow).where(JsonFileRow.id == file_id))
        sql.add(
            ArtifactRow(
                id="art_work_complete",
                user_id="default",
                scope_id="doc",
                target_ref=file_id,
                artifact_type="single_route_extraction",
                work_unit_key="view-complete",
                version=1,
                status="completed",
                is_active=True,
                payload={
                    "schema_version": "2.0",
                    "representation": "inline_smiles",
                    "status": "completed",
                    "file_id": file_id,
                    "file_version": file.head_version,
                    "file_sha256": file.head_sha256,
                    "route": copy.deepcopy(final_route),
                },
            )
        )
    page = (await client.get("/api/v1/documents/doc/route-result", params={"block_ref": "blk:0:0"})).json()
    assert page["status"] == "ready" and page["artifact_id"] == "art_work_complete"
    assert page["result"]["route"] == final_route
