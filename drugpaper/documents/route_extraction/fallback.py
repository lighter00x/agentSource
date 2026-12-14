"""Evidence-bound last-resort inference policy, outside the generic Runtime."""

from __future__ import annotations

import copy
from typing import Annotated, Any, Literal

from pydantic import Field, field_validator

from drugpaper.documents.route_extraction.contracts import Gap, Hydrated, Strict


class AssemblyNote(Strict):
    issue: str = Field(min_length=1, max_length=2000)
    reason: str = Field(min_length=1, max_length=4000)
    evidence_refs: list[Annotated[str, Field(min_length=1, max_length=256)]] = Field(max_length=32)

    @field_validator("issue", "reason")
    @classmethod
    def nonblank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Inference issue and reason must contain non-whitespace text")
        return value


class InferredHydrated(Hydrated):
    assembly_note: AssemblyNote | None = None


class FallbackHydration(Strict):
    nodes: dict[str, InferredHydrated] = Field(default_factory=dict)
    members: dict[str, InferredHydrated] = Field(default_factory=dict)
    unresolved: list[Gap] = Field(default_factory=list)


class FallbackTarget(Strict):
    section: Literal["nodes", "members"]
    target_id: str = Field(min_length=1, max_length=100)

    @property
    def key(self) -> str:
        return self.section + ":" + self.target_id


class BeginFallback(Strict):
    targets: list[FallbackTarget] = Field(min_length=1, max_length=512)
    supplement_refs: list[str] = Field(min_length=1, max_length=64)


class InferAssembly(FallbackTarget):
    assembly_note: AssemblyNote
    request: dict[str, Any]


class FallbackAction(Strict):
    # Keep the old Action contract untouched for frozen legacy packages.
    action: Literal[
        "tool",
        "patch",
        "request_structure_review",
        "request_format_check",
        "request_structure_revision",
        "address_review_issues",
        "report_blocked",
        "begin_assembly_fallback",
        "infer_assembly",
    ]
    reason: str = Field(min_length=1, max_length=1500)
    arguments: dict[str, Any] = Field(default_factory=dict)


SUPPLEMENTS = frozenset(
    {
        "load_image",
        "inspect_layout_block",
        "render_pages",
        "search_document",
        "search_layout",
        "prepare_route_image",
    }
)
CALLER_ERRORS = frozenset(
    {
        "ADAPTATION_REQUIRED",
        "UNUSED_DEFINITIONS",
        "UNUSED_POSITIONS",
        "INVALID_INPUT",
        "SCHEMA_ERROR",
        "BOUND_SCAFFOLD_MISMATCH",
    }
)


def target_source(document: dict[str, Any], target: FallbackTarget) -> tuple[str, str]:
    records = document["hydration"][target.section]
    if target.target_id not in records:
        raise ValueError("FALLBACK_UNKNOWN_TARGET")
    if target.section == "members":
        node_id = records[target.target_id]["node_id"]
        if not any(
            g["variant_id"] == target.target_id for g in document["route"]["nodes"][node_id].get("groups", [])
        ):
            raise ValueError("FALLBACK_MEMBER_BINDING_MISMATCH")
        return node_id, target.target_id
    if target.target_id not in document["route"]["nodes"]:
        raise ValueError("FALLBACK_UNKNOWN_NODE")
    if document["route"]["nodes"][target.target_id].get("groups"):
        raise ValueError("FALLBACK_SELECT_INDIVIDUAL_MEMBERS")
    member_id = "node:" + target.target_id
    if member_id in document["hydration"]["members"]:
        raise ValueError("FALLBACK_NODE_MEMBER_ID_COLLISION")
    return target.target_id, member_id


def regular_results(
    document: dict[str, Any],
    target: FallbackTarget,
    materials: list[dict[str, Any]],
    reports: dict[str, dict[str, Any]],
    file_id: str,
) -> list[tuple[int, str, dict[str, Any]]]:
    node_id, member_id = target_source(document, target)
    source = document["hydration"]["nodes"][node_id].get("raw_structure")
    if not source:
        return []
    found = []
    for index, material in enumerate(materials):
        if material["tool"] != "assemble_route_molecules" or material.get("inference"):
            continue
        if material.get("binding") != {"file_id": file_id, "node_id": node_id}:
            continue
        ref = material["data"]["report_blob_ref"]
        report = reports.get(ref)
        if not report or report.get("scaffold_esmiles") != source["value"]:
            continue
        result = next((m for m in report["members"] if m["member_id"] == member_id), None)
        if result is not None:
            found.append((index, ref, result))
    return found


def authorize_fallback(
    document: dict[str, Any],
    materials: list[dict[str, Any]],
    reports: dict[str, dict[str, Any]],
    request: BeginFallback,
    file_id: str,
) -> dict[str, Any]:
    """Require a completed ordinary pass, real failures and subsequent source checks."""
    for section in ("nodes", "members"):
        for entry in document["hydration"][section].values():
            if entry["status"] == "pending":
                raise ValueError("FALLBACK_REGULAR_PASS_PENDING")
            if entry["status"] != "resolved" and not entry.get("diagnostics"):
                raise ValueError("FALLBACK_UNDOCUMENTED_REGULAR_FAILURE")
    if len({t.key for t in request.targets}) != len(request.targets):
        raise ValueError("FALLBACK_DUPLICATE_TARGET")
    supplement_indices = [
        i
        for i, m in enumerate(materials)
        if m["result_ref"] in request.supplement_refs and m["tool"] in SUPPLEMENTS
    ]
    actual_refs = {materials[i]["result_ref"] for i in supplement_indices}
    if set(request.supplement_refs) != actual_refs:
        raise ValueError("FALLBACK_SUPPLEMENT_NOT_ACTUALLY_LOADED")
    selected = {t.key for t in request.targets}
    for section in ("nodes", "members"):
        for key, entry in document["hydration"][section].items():
            if entry["status"] == "resolved" or section + ":" + key in selected:
                continue
            if section == "nodes" and document["route"]["nodes"][key].get("groups"):
                raise ValueError("FALLBACK_RECOGNITION_REQUIRED: unresolved generic source")
            target = FallbackTarget.model_validate({"section": section, "target_id": key})
            node_id, _ = target_source(document, target)
            if not document["hydration"]["nodes"][node_id].get("raw_structure"):
                continue  # Saved recognition gap cannot be solved by fabricating a scaffold.
            actual = regular_results(document, target, materials, reports, file_id)
            if not actual:
                raise ValueError("FALLBACK_REGULAR_PASS_UNATTEMPTED")
            result = actual[-1][2]
            if result["status"] == "resolved":
                raise ValueError("FALLBACK_REGULAR_REPORT_ALREADY_RESOLVED")
            if any(d["code"] in CALLER_ERRORS for d in result.get("diagnostics", [])):
                raise ValueError("FALLBACK_FIX_CALLER_PLAN_FIRST")
    authorized: dict[str, Any] = {}
    for target in request.targets:
        target_source(document, target)
        entry = document["hydration"][target.section][target.target_id]
        if entry["status"] == "resolved":
            raise ValueError("FALLBACK_TARGET_ALREADY_RESOLVED")
        node_id, member_id = target_source(document, target)
        source = document["hydration"]["nodes"][node_id].get("raw_structure")
        if not source:
            raise ValueError("FALLBACK_RECOGNITION_REQUIRED: no frozen raw scaffold")
        failures = regular_results(document, target, materials, reports, file_id)
        if not failures:
            raise ValueError("FALLBACK_REAL_REGULAR_FAILURE_REQUIRED")
        index, ref, result = failures[-1]
        if result["status"] == "resolved":
            raise ValueError("FALLBACK_REGULAR_REPORT_ALREADY_RESOLVED")
        if not result.get("diagnostics"):
            raise ValueError("FALLBACK_REAL_FAILURE_DIAGNOSTIC_REQUIRED")
        if any(d["code"] in CALLER_ERRORS for d in result["diagnostics"]):
            raise ValueError("FALLBACK_FIX_CALLER_PLAN_FIRST")
        if not any(i > index for i in supplement_indices):
            raise ValueError("FALLBACK_RECHECK_SOURCE_AFTER_FAILURE")
        authorized[target.key] = {**target.model_dump(), "node_id": node_id, "failure_report_ref": ref}
    return authorized


def inference_arguments(document: dict[str, Any], action: InferAssembly, file_id: str) -> dict[str, Any]:
    node_id, member_id = target_source(document, action)
    request = copy.deepcopy(action.request)
    fragments = request.get("fragments", {})
    if not isinstance(fragments, dict):
        raise ValueError("INFERENCE_FRAGMENTS_MUST_BE_OBJECT")
    if "members" in request and (
        not isinstance(request["members"], list)
        or len(request["members"]) != 1
        or not isinstance(request["members"][0], dict)
    ):
        raise ValueError("INFERENCE_EXACT_TARGET_REQUIRED")
    if action.section == "members" and "members" in request:
        group = next(g for g in document["route"]["nodes"][node_id]["groups"] if g["variant_id"] == member_id)
        members = request["members"]
        if len(members) != 1 or members[0].get("member_id") != member_id:
            raise ValueError("INFERENCE_EXACT_TARGET_REQUIRED")
        proposed = members[0]
        if proposed.get("positions", {}) != group["positions"]:
            raise ValueError("INFERENCE_APPROVED_POSITIONS_READONLY")
        if not isinstance(proposed.get("definitions"), dict) or set(proposed["definitions"]) != set(
            group["substituents"]
        ):
            raise ValueError("INFERENCE_DEFINITION_KEYS_MUST_MATCH_SOURCE")
        for key, value in proposed["definitions"].items():
            original = group["substituents"][key]
            if original["kind"] == "text" and value == original["text"]:
                continue
            if (
                not isinstance(value, dict)
                or set(value) != {"fragment_id"}
                or not isinstance(value["fragment_id"], str)
                or value["fragment_id"] not in fragments
            ):
                raise ValueError("INFERENCE_FRAGMENT_HYPOTHESIS_REQUIRED")
        proposed["evidence_refs"] = list(
            dict.fromkeys([*group["evidence"], *action.assembly_note.evidence_refs])
        )
    if action.section == "nodes":
        members = request.get("members", [])
        if len(members) != 1 or members[0].get("member_id") != member_id:
            raise ValueError("INFERENCE_EXACT_NODE_TARGET_REQUIRED")
    arguments = {"file_id": file_id, "node_id": node_id, "request": request}
    if action.section == "members" and "members" not in request:
        arguments["member_ids"] = [member_id]
    return arguments


def inferred_record(
    document: dict[str, Any],
    target: InferAssembly,
    report: dict[str, Any],
    report_ref: str,
) -> dict[str, Any]:
    node_id, member_id = target_source(document, target)
    source = document["hydration"]["nodes"][node_id].get("raw_structure")
    if not source or report.get("scaffold_esmiles") != source["value"]:
        raise ValueError("INFERENCE_SCAFFOLD_MISMATCH")
    members = report.get("members", [])
    if len(members) != 1 or members[0]["member_id"] != member_id:
        raise ValueError("INFERENCE_REPORT_TARGET_MISMATCH")
    result = members[0]
    candidates = result.get("candidates", [])
    if result["status"] == "resolved" and (
        len(candidates) != 1
        or not candidates[0].get("is_concrete")
        or not candidates[0].get("graph_validated")
        or not candidates[0].get("smiles")
        or "*" in candidates[0]["smiles"]
        or "<sep>" in candidates[0]["smiles"]
    ):
        raise ValueError("INFERENCE_UNIQUE_CONCRETE_RESULT_REQUIRED")
    previous = document["hydration"][target.section][target.target_id]
    updated = {
        **previous,
        "status": result["status"],
        "assembly_result_ref": report_ref,
        "candidates": [
            {
                "candidate_id": f"{member_id}:{i}",
                "structure": {
                    "format": "smiles" if c.get("smiles") else "esmiles",
                    "value": c.get("smiles") or c["esmiles"],
                },
                "operation_trace_ref": report_ref,
            }
            for i, c in enumerate(candidates)
        ],
        "normalized_structure": {"format": "smiles", "value": candidates[0]["smiles"]}
        if result["status"] == "resolved"
        else None,
        "diagnostics": [{"code": d["code"], "message": d["message"]} for d in result.get("diagnostics", [])],
    }
    if result["status"] == "resolved":
        updated["assembly_note"] = target.assembly_note.model_dump()
        updated["diagnostics"].append(
            {
                "code": "VLM_INFERENCE_REVIEW_REQUIRED",
                "message": "Knowledge-assisted assembly; graph execution is not independent chemical review.",
            }
        )
    return updated


def has_inference(document: dict[str, Any]) -> bool:
    return any(
        entry.get("assembly_note")
        for section in ("nodes", "members")
        for entry in document["hydration"][section].values()
    )
