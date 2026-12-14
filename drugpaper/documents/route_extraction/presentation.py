"""Inline molecular structures in deliveries without rewriting approved evidence."""

from __future__ import annotations

import copy
from typing import Any

from drugpaper.documents.route_extraction.contracts import Route


def inline_route_schema() -> dict[str, Any]:
    """The final graph keeps the route contract, replacing scoped molecule links."""
    schema = Route.model_json_schema()
    definitions = schema["$defs"]
    nullable_smiles = {"type": ["string", "null"], "minLength": 1}
    for name in ("Node", "MoleculeLink", "MoleculeValue"):
        item = definitions[name]
        item["properties"].pop("molecule_index")
        item["properties"].pop("catalog_ref")
        item["required"].remove("molecule_index")
        item["required"].append("smiles")
        item["properties"]["smiles"] = copy.deepcopy(nullable_smiles)
        item["properties"]["esmiles"] = {"type": "string", "minLength": 1}
    member = definitions["Member"]
    member["properties"].update(
        complete_smiles=copy.deepcopy(nullable_smiles),
        assembly_status={
            "enum": ["pending", "resolved", "ambiguous", "needs_input", "unsupported", "failed"]
        },
        assembly_result_ref={"type": ["string", "null"]},
        assembly_diagnostics={
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["code", "message"],
                "properties": {"code": {"type": "string"}, "message": {"type": "string"}},
            },
        },
    )
    member["required"].extend(
        ["complete_smiles", "assembly_status", "assembly_result_ref", "assembly_diagnostics"]
    )
    member["allOf"] = [
        {
            "if": {"properties": {"assembly_status": {"const": "resolved"}}},
            "then": {
                "properties": {
                    "complete_smiles": {"type": "string", "minLength": 1},
                    "assembly_result_ref": {"type": "string", "minLength": 1},
                }
            },
            "else": {"properties": {"complete_smiles": {"type": "null"}}},
        }
    ]
    return schema


def inline_route(
    document: dict[str, Any],
    catalogs: dict[str, dict[str, Any]] | None = None,
    *,
    provenance_errors: list[str] | None = None,
) -> dict[str, Any]:
    """Render scoped indices and verified member results at their original locations.

    Missing structures remain explicit nulls. Generic E-SMILES annotations are kept
    separately from their base SMILES, never presented as a complete member.
    """
    sources: dict[str | None, dict[str, Any]] = {None: document["molecule_catalog"]}
    sources.update(catalogs or {})
    hydration = document["hydration"]

    def structure(link: dict[str, Any]) -> dict[str, Any]:
        index = link["molecule_index"]
        if index is None:
            return {"smiles": None}
        ref = link.get("catalog_ref")
        if ref not in sources:
            raise ValueError(f"FINAL_CATALOG_MISSING: {ref}")
        molecule = next((m for m in sources[ref]["molecules"] if m["index"] == index), None)
        if molecule is None:
            raise ValueError(f"FINAL_MOLECULE_MISSING: {ref}:{index}")
        raw = molecule.get("esmi") or molecule.get("smi")
        if not raw:
            return {"smiles": None}
        base, _, annotations = raw.partition("<sep>")
        result = {"smiles": base or None}
        if annotations:
            result["esmiles"] = raw
        return result

    def visit(value: Any) -> Any:
        if isinstance(value, list):
            return [visit(item) for item in value]
        if not isinstance(value, dict):
            return value
        result = {
            key: visit(item) for key, item in value.items() if key not in {"molecule_index", "catalog_ref"}
        }
        if "molecule_index" in value:
            result.update(structure(value))
        return result

    route: dict[str, Any] = visit(document["route"])
    route.setdefault("unresolved", []).extend(copy.deepcopy(hydration.get("unresolved", [])))
    for node_id, node in route["nodes"].items():
        normalized_node = hydration["nodes"].get(node_id, {}).get("normalized_structure")
        if normalized_node:
            base, _, annotations = normalized_node["value"].partition("<sep>")
            node["smiles"] = base or None
            if annotations:
                node["esmiles"] = normalized_node["value"]
        for group in node.get("groups", []):
            member = hydration["members"].get(group["variant_id"], {})
            status = member.get("status", "pending")
            errors = [e for e in provenance_errors or [] if e.startswith(group["variant_id"] + ":")]
            if errors:
                status = "failed"
            complete = None
            if status == "resolved":
                if member.get("node_id") != node_id or member.get("reference") != group["reference"]:
                    raise ValueError("FINAL_MEMBER_BINDING_MISMATCH")
                normalized = member.get("normalized_structure")
                if not normalized or not member.get("assembly_result_ref"):
                    raise ValueError("FINAL_MEMBER_RESULT_MISSING")
                base, _, annotations = normalized["value"].partition("<sep>")
                if not base or annotations or "*" in base:
                    raise ValueError("FINAL_MEMBER_NOT_CONCRETE")
                complete = base
            group.update(
                complete_smiles=complete,
                assembly_status=status,
                assembly_result_ref=member.get("assembly_result_ref"),
                assembly_diagnostics=[
                    {"code": d["code"], "message": d["message"]} for d in member.get("diagnostics", [])
                ]
                + [{"code": "ASSEMBLY_PROVENANCE_INVALID", "message": e} for e in errors],
            )
    return route
