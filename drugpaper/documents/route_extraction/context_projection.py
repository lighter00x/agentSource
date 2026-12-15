"""Bounded hydration context for any topology; authoritative JSON is never edited."""

from __future__ import annotations

import copy
import json
from typing import Any


def hydration_focus(
    document: dict[str, Any], history: list[dict[str, Any]], *, prioritize_pending: bool = False
) -> str | None:
    members = document["hydration"]["members"]
    remaining = [m for m in members.values() if m["status"] == "pending"] or [
        m for m in members.values() if m["status"] != "resolved"
    ]
    eligible = remaining if prioritize_pending else members.values()
    for entry in reversed(history[-8:]):
        candidate = entry.get("arguments", {}).get("arguments", {}).get("node_id")
        if isinstance(candidate, str) and any(
            m.get("node_id") == candidate and m["status"] != "resolved" for m in eligible
        ):
            return candidate
    value = remaining[0].get("node_id") if remaining else None
    return value if isinstance(value, str) else None


def scope_hydration_turn(material: dict[str, Any], focus: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """Keep the approved topology reusable and active material independently bounded."""
    view = copy.deepcopy(material)
    document = view["document"]
    route = document["route"]
    hydration = document["hydration"]
    nodes = route["nodes"]
    current = nodes[focus]
    topology = {
        "approved_route_digest": view["review_snapshot"]["route_digest"],
        "nodes": {
            key: {"kind": node["kind"], "references": node["references"]} for key, node in nodes.items()
        },
        "steps": {
            key: {
                field: step[field]
                for field in ("reactants", "products", "label", "direction")
                if field in step
            }
            for key, step in route["steps"].items()
        },
    }
    queue: dict[str, list[dict[str, str]]] = {key: [] for key in nodes}
    for key, member in hydration["members"].items():
        if member.get("node_id") in queue:
            queue[member["node_id"]].append({"variant_id": key, "status": member["status"]})
    route["nodes"] = {focus: current}
    route["steps"] = {
        key: step for key, step in route["steps"].items() if focus in step["reactants"] + step["products"]
    }
    hydration["nodes"] = {focus: hydration["nodes"][focus]} if focus in hydration["nodes"] else {}
    hydration["members"] = {
        key: member for key, member in hydration["members"].items() if member["node_id"] == focus
    }
    document.pop("molecule_catalog", None)
    route.pop("catalog_roles", None)
    for key in ("self_check", "last_structure_review", "issue_responses", "issue_response_schema"):
        view.pop(key, None)
    view["context_projection"] = {
        "focus_node_id": focus,
        "node_work_queue": queue,
        "read_with": "read_json(file_id=working_file.file_id, pointer, offset, limit) for other nodes, catalog and approved route",
    }
    return topology, view


def project_route_context(
    material: dict[str, Any],
    max_chars: int = 85000,
    *,
    focus_node_id: str | None = None,
    compact: bool = False,
) -> dict[str, Any]:
    def fits(value: dict[str, Any]) -> bool:
        separators = (",", ":") if compact else None
        return len(json.dumps(value, ensure_ascii=False, separators=separators)) <= max_chars

    within_limit = fits(material)
    focused = compact and focus_node_id is not None and material.get("phase") == "hydration"
    if within_limit and not focused:
        return material
    if material.get("phase") != "hydration":
        raise ValueError("MODEL_INPUT_BUDGET_EXHAUSTED")
    view = copy.deepcopy(material)
    document = view["document"]
    hydration = document["hydration"]
    members = hydration["members"]
    focus = focus_node_id or hydration_focus(document, material.get("history", []))
    omitted: list[str] = []

    def hide(item: dict[str, Any], fields: list[str], pointer: str) -> None:
        for field in fields:
            if field in item:
                del item[field]
                omitted.append(pointer + "/" + field)

    def token(value: str) -> str:
        return value.replace("~", "~0").replace("/", "~1")

    for key, node in document["route"]["nodes"].items():
        if key != focus:
            hide(node, ["groups", "variable_definitions"], "/route/nodes/" + token(key))
    for key, member in hydration["members"].items():
        if member.get("node_id") != focus or member["status"] == "resolved":
            hide(
                member,
                ["raw_structure", "normalized_structure", "candidates"],
                "/hydration/members/" + token(key),
            )
    for key, node in hydration["nodes"].items():
        if key != focus:
            hide(
                node,
                ["raw_structure", "normalized_structure", "candidates"],
                "/hydration/nodes/" + token(key),
            )
    for index, molecule in enumerate(document["molecule_catalog"]["molecules"]):
        hide(molecule, ["smi", "esmi", "groups"], f"/molecule_catalog/molecules/{index}")
    cards = []
    tools = view.get("tool_materials", [])
    focus_graph = (
        next(
            (
                item["result_ref"]
                for item in reversed(tools)
                if item["tool"] == "prepare_molecule_graph"
                and (item.get("data", {}).get("source_binding") or {}).get("node_id") == focus
            ),
            None,
        )
        if focused
        else None
    )
    for index, item in enumerate(tools):
        recent = index >= len(tools) - 2
        if item["result_ref"] == focus_graph or (
            recent and (focused or len(json.dumps(item, ensure_ascii=False)) <= 10000)
        ):
            cards.append(item)
        else:
            cards.append(
                {
                    "tool": item["tool"],
                    "result_ref": item["result_ref"],
                    "discovery_only": True,
                    "read_with": "read_route_material(file_id, result_ref, pointer, offset, limit)",
                }
            )
    view["tool_materials"] = cards
    if not focused and "tool_result" in view.get("feedback", {}):
        view["feedback"] = {k: v for k, v in view["feedback"].items() if k != "tool_result"}
        view["feedback"]["tool_result_omitted"] = True
    if len(json.dumps(view.get("last_action"), ensure_ascii=False)) > 5000:
        view["last_action"] = {"action": view["last_action"]["action"], "arguments_omitted": True}
    view["context_projection"] = {
        "authoritative_json_unchanged": True,
        "focus_node_id": focus,
        "omitted_pointers": omitted,
        "read_with": "read_json(file_id=working_file.file_id, pointer, offset, limit); omitted content is not absent",
        "node_work_queue": [
            {
                "node_id": key,
                "members": [
                    {"variant_id": v, "status": m["status"]}
                    for v, m in members.items()
                    if m.get("node_id") == key
                ],
            }
            for key in document["route"]["nodes"]
        ],
    }
    if focused and not fits(view):
        if within_limit:
            return material
        # The regular overflow projection also bounds the latest tool data.
        return project_route_context(material, max_chars, focus_node_id=focus_node_id)
    if not fits(view):
        raise ValueError("MODEL_INPUT_BUDGET_EXHAUSTED: even projected context exceeds its limit")
    return view
