"""Version 2.1 inference delivery; the frozen 2.0 adapter remains unchanged."""

from __future__ import annotations

from typing import Any

from drugpaper.documents.route_extraction.fallback import AssemblyNote
from drugpaper.documents.route_extraction.presentation import inline_route as legacy_inline_route
from drugpaper.documents.route_extraction.presentation import inline_route_schema as legacy_schema


def inline_route_schema(*, include_notes: bool = False) -> dict[str, Any]:
    schema = legacy_schema()
    if include_notes:
        definitions = schema["$defs"]
        definitions["AssemblyNote"] = AssemblyNote.model_json_schema()
        for name in ("Node", "Member"):
            definitions[name]["properties"]["assembly_note"] = {"$ref": "#/$defs/AssemblyNote"}
        definitions["Member"]["allOf"].append(
            {
                "if": {"required": ["assembly_note"]},
                "then": {"properties": {"assembly_status": {"const": "resolved"}}},
            }
        )
    return schema


def inline_route(
    document: dict[str, Any],
    catalogs: dict[str, dict[str, Any]] | None = None,
    *,
    provenance_errors: list[str] | None = None,
    include_notes: bool = False,
) -> dict[str, Any]:
    route = legacy_inline_route(document, catalogs, provenance_errors=provenance_errors)
    if include_notes:
        for node_id, node in route["nodes"].items():
            entry = document["hydration"]["nodes"].get(node_id, {})
            if entry.get("assembly_note"):
                node["assembly_note"] = AssemblyNote.model_validate(entry["assembly_note"]).model_dump()
            for group in node.get("groups", []):
                member = document["hydration"]["members"].get(group["variant_id"], {})
                if member.get("assembly_note"):
                    group["assembly_note"] = AssemblyNote.model_validate(member["assembly_note"]).model_dump()
    return route
