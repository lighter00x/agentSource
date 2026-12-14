"""Only the new, explicitly reviewable delivery exposes inferred molecular notes."""

from __future__ import annotations

import copy
from typing import Any

import pytest
from test_route_results import env as env

NOTE = {
    "issue": "Two candidate sites",
    "reason": "Choose a source-backed hypothesis; needs chemical review",
    "evidence_refs": ["ev_original"],
}


async def test_inference_artifact_is_readable_for_review_but_show_tool_rejects_it(env: Any) -> None:
    from drugpaper.documents.route_extraction.visualization import show_route_graph_tool
    from drugpaper.gateway.base import ToolCall
    from drugpaper.tools.protocol import ToolContext
    from drugpaper.tools.registry import ToolRegistry

    sv, client, _, route, _, deliver = env
    value = copy.deepcopy(route)
    member = next(g for n in value["nodes"].values() for g in n.get("groups", []))
    member["assembly_note"] = NOTE
    aid = await deliver(
        status="needs_review", artifact_status="needs_review", schema_version="2.1", route=value
    )
    for url in ("/api/v1/documents/doc/route-result?block_ref=blk:0:0", f"/api/v1/route-graphs/{aid}"):
        response = await client.get(url)
        assert response.status_code == 200, response.text
        page = response.json()
        assert page["status"] == "needs_review" and page["result"]["route"] == value
    registry = ToolRegistry([show_route_graph_tool(sv.db, sv.store_for)])
    shown = await registry.invoke(
        ToolContext(run_id="review", trace_id="review", scope_id="doc"),
        ToolCall(id="show", name="show_route_graph", arguments={"artifact_id": aid}),
        allowed={"show_route_graph"},
    )
    assert not shown.ok and not shown.refs and "ROUTE_NOT_READY" in shown.error


@pytest.mark.parametrize("malformed", [False, True])
async def test_inferred_notes_cannot_be_labeled_completed_or_have_extra_fields(
    env: Any, malformed: bool
) -> None:
    _, client, _, route, _, deliver = env
    value = copy.deepcopy(route)
    node = next(iter(value["nodes"].values()))
    node["assembly_note"] = {**NOTE, **({"method": "extra"} if malformed else {})}
    kwargs = {"status": "needs_review", "artifact_status": "needs_review"} if malformed else {}
    aid = await deliver(schema_version="2.1", route=value, **kwargs)
    response = await client.get(f"/api/v1/route-graphs/{aid}")
    assert response.status_code == 409 and response.json()["error"]["code"] == "INVALID_RESULT"
