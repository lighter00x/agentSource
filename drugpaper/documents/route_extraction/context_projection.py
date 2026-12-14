"""Bounded hydration context for any topology; authoritative JSON is never edited."""

from __future__ import annotations

import copy
import json
from typing import Any


def hydration_focus(document: dict[str, Any], history: list[dict[str, Any]]) -> str | None:
    members = document["hydration"]["members"]
    remaining = [m for m in members.values() if m["status"] == "pending"] or [
        m for m in members.values() if m["status"] != "resolved"
    ]
    for entry in reversed(history[-8:]):
        candidate = entry.get("arguments", {}).get("arguments", {}).get("node_id")
        if isinstance(candidate, str) and any(
            m.get("node_id") == candidate and m["status"] != "resolved" for m in members.values()
        ):
            return candidate
    value = remaining[0].get("node_id") if remaining else None
    return value if isinstance(value, str) else None


def project_route_context(
    material: dict[str, Any], max_chars: int = 85000, *, focus_node_id: str | None = None
) -> dict[str, Any]:
    if len(json.dumps(material, ensure_ascii=False)) <= max_chars:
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
    for index, item in enumerate(tools):
        if index >= len(tools) - 2 and len(json.dumps(item, ensure_ascii=False)) <= 10000:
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
    if "tool_result" in view.get("feedback", {}):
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
    if len(json.dumps(view, ensure_ascii=False)) > max_chars:
        raise ValueError("MODEL_INPUT_BUDGET_EXHAUSTED: even projected context exceeds its limit")
    return view
