"""Last-resort gating, real assembly, immutable source and review-only delivery."""

from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator, ValidationError
from test_molecule_assembly import require_engine
from test_route_extraction import action, execute, generic_member_patch, patch
from test_route_extraction import env as env

from drugpaper.documents.route_extraction.fallback import (
    AssemblyNote,
    BeginFallback,
    InferAssembly,
    authorize_fallback,
    inference_arguments,
    inferred_record,
)
from drugpaper.documents.route_extraction.presentation_v21 import inline_route, inline_route_schema
from drugpaper.documents.route_extraction.tools import assembly_tool
from drugpaper.gateway.base import ToolCall
from drugpaper.tools.protocol import ToolContext
from drugpaper.tools.registry import ToolRegistry

ROOT = Path(__file__).resolve().parents[2]

NOTE = {
    "issue": "Conventional mapping remains ambiguous",
    "reason": "Hypothesis chooses this site from the image and chemical knowledge; requires review",
    "evidence_refs": ["e0"],
}


def policy_fixture() -> tuple[Any, Any, Any, Any]:
    document = {
        "route": {
            "nodes": {
                "n": {
                    "groups": [
                        {
                            "variant_id": "v",
                            "positions": {},
                            "substituents": {"R": {"kind": "text", "text": "Unknown"}},
                            "evidence": ["e0"],
                        }
                    ]
                }
            }
        },
        "hydration": {
            "nodes": {"n": {"status": "resolved", "raw_structure": {"format": "smiles", "value": "C"}}},
            "members": {
                "v": {
                    "node_id": "n",
                    "status": "unsupported",
                    "diagnostics": [{"code": "UNSUPPORTED_DEFINITION", "message": "Unknown group"}],
                }
            },
        },
    }
    report = {
        "scaffold_esmiles": "C",
        "members": [
            {
                "member_id": "v",
                "status": "unsupported",
                "diagnostics": [{"code": "UNSUPPORTED_DEFINITION", "message": "Unknown group"}],
            }
        ],
    }
    materials = [
        {
            "tool": "assemble_route_molecules",
            "result_ref": "material",
            "binding": {"file_id": "f", "node_id": "n"},
            "data": {"report_blob_ref": "report"},
        },
        {"tool": "load_image", "result_ref": "image", "data": {}},
    ]
    request = BeginFallback(targets=[{"section": "members", "target_id": "v"}], supplement_refs=["image"])
    return document, materials, {"report": report}, request


def test_gate_requires_finished_pass_real_failure_and_subsequent_supplement() -> None:
    doc, materials, reports, request = policy_fixture()
    assert authorize_fallback(doc, materials, reports, request, "f")["members:v"]["node_id"] == "n"
    before = copy.deepcopy(doc)
    for mode, error in [
        ("pending", "REGULAR_PASS_PENDING"),
        ("caller", "FIX_CALLER_PLAN"),
        ("fake", "REAL_REGULAR_FAILURE"),
        ("early", "RECHECK_SOURCE"),
    ]:
        d, m, r = copy.deepcopy(doc), copy.deepcopy(materials), copy.deepcopy(reports)
        if mode == "pending":
            d["hydration"]["members"]["another"] = {"status": "pending"}
        if mode == "caller":
            r["report"]["members"][0]["diagnostics"] = [{"code": "ADAPTATION_REQUIRED"}]
        if mode == "fake":
            m[0]["binding"]["file_id"] = "other"
        if mode == "early":
            m.reverse()
        with pytest.raises(ValueError, match=error):
            authorize_fallback(d, m, r, request, "f")
    unattempted = copy.deepcopy(doc)
    unattempted["route"]["nodes"]["n"]["groups"].append({"variant_id": "v2"})
    unattempted["hydration"]["members"]["v2"] = {
        "node_id": "n",
        "status": "unsupported",
        "diagnostics": [{"code": "UNSUPPORTED_DEFINITION", "message": "Claimed without actual tool report"}],
    }
    with pytest.raises(ValueError, match="REGULAR_PASS_UNATTEMPTED"):
        authorize_fallback(unattempted, materials, reports, request, "f")
    latest_success = copy.deepcopy(materials)
    latest_success.insert(1, {**materials[0], "data": {"report_blob_ref": "success"}})
    resolved = copy.deepcopy(reports["report"])
    resolved["members"][0]["status"] = "resolved"
    with pytest.raises(ValueError, match="REGULAR_REPORT_ALREADY_RESOLVED"):
        authorize_fallback(doc, latest_success, {**reports, "success": resolved}, request, "f")
    assert doc == before


def test_note_is_minimal_and_cannot_select_ambiguous_candidate_as_success() -> None:
    with pytest.raises(ValueError):
        AssemblyNote(**NOTE, method="vlm")
    doc, _, reports, _ = policy_fixture()
    target = InferAssembly(section="members", target_id="v", assembly_note=NOTE, request={})
    report = reports["report"]
    report["members"][0].update(
        status="resolved",
        candidates=[
            {"is_concrete": True, "graph_validated": True, "smiles": "CC"},
            {"is_concrete": True, "graph_validated": True, "smiles": "CO"},
        ],
    )
    with pytest.raises(ValueError, match="UNIQUE_CONCRETE"):
        inferred_record(doc, target, report, "ref")
    report["members"][0]["candidates"] = report["members"][0]["candidates"][:1]
    entry = inferred_record(doc, target, report, "ref")
    assert entry["normalized_structure"]["value"] == "CC" and entry["assembly_note"] == NOTE
    assert entry["diagnostics"][-1]["code"] == "VLM_INFERENCE_REVIEW_REQUIRED"
    for malformed in (None, {}, [None], [{"member_id": "v", "definitions": None, "positions": {}}]):
        target.request = {"members": malformed}
        with pytest.raises(ValueError):
            inference_arguments(doc, target, "f")
    target.request = {"members": [{"member_id": "other", "definitions": {}, "positions": {}}]}
    with pytest.raises(ValueError, match="EXACT_TARGET"):
        inference_arguments(doc, target, "f")


@pytest.mark.parametrize("interrupt", [False, True])
async def test_real_worker_fallback_saved_with_note_and_never_marked_completed(
    env: Any, interrupt: bool
) -> None:
    require_engine()
    sv, ctx, _, receipt, _, initial = env
    file_id = receipt["file_id"]

    registry = ToolRegistry(
        [
            assembly_tool(
                ROOT / "skills/molecule_assemble",
                sv.store_for,
                sv.json_files(),
            )
        ]
    )
    # The parent context identifies the same real assigned writer/session as the fixture.
    from drugpaper.persistence.models import JsonFileRow

    async with sv.db.session("default") as sql:
        file = await sql.get(JsonFileRow, file_id)
    context = ToolContext(
        user_id="default",
        run_id="parent",
        trace_id="trace",
        session_id=file.session_id,
        task_id=file.writer_task_id,
        scope_id="doc",
    )
    calls = 0

    async def assemble(**kwargs: Any) -> Any:
        nonlocal calls
        calls += 1
        result = await registry.invoke(
            context,
            ToolCall(id="worker", name="assemble_route_molecules", arguments=kwargs),
            allowed={"assemble_route_molecules"},
            truncate=False,
        )
        assert result.ok, result.error
        return result.data

    image_result = {"context_image": True, "image": {"blob_ref": initial["source"]["source_image_blob_ref"]}}
    supplement_ref = hashlib.sha256(json.dumps(image_result, ensure_ascii=False).encode()).hexdigest()

    async def load(**kwargs: Any) -> Any:
        return image_result

    ctx.tools.allowed |= {"assemble_route_molecules", "load_image"}
    ctx.tools.impls.update(assemble_route_molecules=assemble, load_image=load)
    adaptation = {
        "base_smiles": "[CH4:1]",
        "reason": "Explicit site from image",
        "evidence_refs": ["e0"],
        "operations": [{"kind": "attach", "target": {"atom_map": 1}, "fragment": {"definition": "R"}}],
    }
    inferred = {
        "adaptation": adaptation,
        "fragments": {"hypothesis": {"smiles": "*Cl"}},
        "members": [
            {"member_id": "variant-A", "definitions": {"R": {"fragment_id": "hypothesis"}}, "positions": {}}
        ],
    }
    responses = [
        generic_member_patch(),
        patch(
            {
                "op": "replace",
                "path": "/route/nodes/n0/groups/0/substituents/R/text",
                "value": "UnlistedGroup",
            }
        ),
        action("request_structure_review"),
        ("route_review", {"verdict": "pass", "issues": [], "coverage": ["n0", "n1", "s0"]}),
        action(
            "tool",
            name="assemble_route_molecules",
            arguments={
                "file_id": file_id,
                "node_id": "n0",
                "member_ids": ["variant-A"],
                "request": {"adaptation": adaptation},
            },
        ),
        action("tool", name="load_image", arguments={"blob_ref": initial["source"]["source_image_blob_ref"]}),
        action(
            "begin_assembly_fallback",
            targets=[{"section": "members", "target_id": "variant-A"}],
            supplement_refs=[supplement_ref],
        ),
        action(
            "infer_assembly", section="members", target_id="variant-A", assembly_note=NOTE, request=inferred
        ),
        action("request_format_check"),
    ]
    # The model cannot bypass the gate, write notes itself, or hide inference in a normal tool call.
    responses.insert(
        5,
        action(
            "patch",
            operations=[{"op": "add", "path": "/hydration/members/variant-A/assembly_note", "value": NOTE}],
        ),
    )
    responses.insert(
        5,
        action(
            "infer_assembly", section="members", target_id="variant-A", assembly_note=NOTE, request=inferred
        ),
    )
    begin_index = next(
        i for i, (_, a) in enumerate(responses) if a.get("action") == "begin_assembly_fallback"
    )
    responses.insert(
        begin_index + 1,
        action(
            "tool",
            name="assemble_route_molecules",
            arguments={
                "file_id": file_id,
                "node_id": "n0",
                "member_ids": ["variant-A"],
                "request": {"adaptation": adaptation},
            },
        ),
    )
    responses.insert(
        begin_index + 2,
        action(
            "infer_assembly",
            section="members",
            target_id="variant-A",
            assembly_note={**NOTE, "evidence_refs": ["fabricated"]},
            request=inferred,
        ),
    )
    if interrupt:
        import asyncio

        original_patch = ctx.tools.impls["patch_json"]
        cancelled = False

        async def interrupted_patch(**kwargs: Any) -> Any:
            nonlocal cancelled
            if "-inference-" in kwargs["request_id"] and not cancelled:
                cancelled = True
                raise asyncio.CancelledError("Simulated cancellation before atomic inference Patch")
            return await original_patch(**kwargs)

        ctx.tools.impls["patch_json"] = interrupted_patch
        with pytest.raises(asyncio.CancelledError):
            await execute(env, responses, mode="with_hydration", format_check_limit=3)
        result = await execute(
            env, [action("request_format_check")], mode="with_hydration", format_check_limit=3
        )
    else:
        result = await execute(env, responses, mode="with_hydration", format_check_limit=3)
    payload = result.artifacts[0].payload
    assert calls == 2 and payload["schema_version"] == "2.1"
    saved = await ctx.tools.call("route_execution_state", file_id=file_id)
    errors = str(saved["state"]["action_errors"])
    for code in (
        "INFERENCE_NOT_AUTHORIZED",
        "ASSEMBLY_NOTE_CONTROLLER_ONLY",
        "FALLBACK_PHASE_USE_INFER_ASSEMBLY",
        "INFERENCE_UNKNOWN_EVIDENCE",
    ):
        assert code in errors
    assert payload["status"] == "needs_review" and payload["format_checks"] == 1
    assert payload["reports"][-1]["errors"] == []
    group = payload["route"]["nodes"]["n0"]["groups"][0]
    assert group["assembly_note"] == NOTE and group["complete_smiles"] == "CCl"
    work = json.loads(await ctx.blobs.get(payload["file_sha256"]))
    assert "assembly_note" not in work["route"]["nodes"]["n0"]["groups"][0]
    assert work["hydration"]["members"]["variant-A"]["assembly_note"] == NOTE
    Draft202012Validator(inline_route_schema(include_notes=True)).validate(payload["route"])
    with pytest.raises(ValidationError):
        Draft202012Validator(inline_route_schema()).validate(payload["route"])
    assert inline_route(work)["nodes"]["n0"]["groups"][0].get("assembly_note") is None


def test_standalone_node_inference_has_its_own_report_and_final_note() -> None:
    document, materials, _, _ = policy_fixture()
    document["route"]["nodes"]["n"] = {
        "kind": "concrete",
        "molecule_index": 0,
        "references": [],
        "description": "node",
        "evidence": [],
    }
    document["hydration"]["members"] = {}
    document["hydration"]["nodes"]["n"].update(
        status="ambiguous", diagnostics=[{"code": "SITE_AMBIGUOUS", "message": "two sites"}]
    )
    document["molecule_catalog"] = {"molecules": [{"index": 0, "smi": "C"}]}
    request = BeginFallback(targets=[{"section": "nodes", "target_id": "n"}], supplement_refs=["image"])
    report = {
        "scaffold_esmiles": "C",
        "members": [
            {
                "member_id": "node:n",
                "status": "ambiguous",
                "diagnostics": [{"code": "SITE_AMBIGUOUS", "message": "two sites"}],
                "candidates": [],
            }
        ],
    }
    assert "nodes:n" in authorize_fallback(document, materials, {"report": report}, request, "f")
    target = InferAssembly(
        section="nodes",
        target_id="n",
        assembly_note={**NOTE, "evidence_refs": []},
        request={"members": [{"member_id": "node:n"}]},
    )
    assert inference_arguments(document, target, "f")["node_id"] == "n"
    report["members"][0].update(
        status="resolved", candidates=[{"smiles": "CCl", "is_concrete": True, "graph_validated": True}]
    )
    entry = inferred_record(document, target, report, "actual-report")
    document["hydration"]["nodes"]["n"] = entry
    route = inline_route(document, include_notes=True)
    assert route["nodes"]["n"]["assembly_note"] == target.assembly_note.model_dump()
    assert route["nodes"]["n"]["smiles"] == "CCl"
    assert document["hydration"]["nodes"]["n"]["raw_structure"]["value"] == "C"
    assert "assembly_note" not in document["route"]["nodes"]["n"]
    report["members"][0]["candidates"][0]["graph_validated"] = False
    with pytest.raises(ValueError, match="UNIQUE_CONCRETE"):
        inferred_record(document, target, report, "unvalidated")


async def test_new_skill_registers_staged_and_requires_explicit_activation(env: Any, tmp_path: Path) -> None:
    from test_route_extraction import PACKAGE

    from drugpaper.skills.registry import SkillRegistry

    sv, *_ = env
    registry = SkillRegistry(sv.db, snapshot_root=tmp_path / "packages")
    version = await registry.register(PACKAGE, scope="system")
    assert version.status == "staged" and version.test_report["ok"]
    assert any(case["name"] == "fallback-too-early" for case in version.test_report["cases"])
    await registry.activate(version.id)
    loaded = await registry.resolve("single_route_extract")
    assert loaded.version == "0.3.1" and loaded.content_hash == version.content_hash


async def test_report_reads_during_fallback_never_import_results_or_bypass_notes(env: Any) -> None:
    import importlib.util

    from test_route_extraction import PACKAGE

    from drugpaper.documents.route_extraction.contracts import ExtractionInput
    from drugpaper.documents.route_extraction.review_consistency import digest

    spec = importlib.util.spec_from_file_location("fallback_report_read_test", PACKAGE / "scripts/main.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    _, ctx, _, receipt, *_ = env
    document, _, _, _ = policy_fixture()
    controller = module.Controller(
        ExtractionInput(file_id=receipt["file_id"], mode="with_hydration", format_check_limit=3), ctx
    )
    controller.document = document
    controller.state = {
        "phase": "hydration",
        "approved_route_digest": digest(document["route"]),
        "tool_materials": [],
        "assembly_fallback": {
            "targets": {"members:v": {"section": "members", "target_id": "v"}},
            "adopted": {},
        },
    }
    merges = 0

    async def merge(ref: str, **kwargs: Any) -> list[str]:
        nonlocal merges
        merges += 1
        return ["v"]

    async def read_report(**kwargs: Any) -> Any:
        return {"report_blob_ref": "e" * 64}

    controller.merge_assembly_report = merge
    ctx.tools.allowed |= {"assemble_route_molecules"}
    ctx.tools.impls["assemble_route_molecules"] = read_report
    await controller.tool({"name": "assemble_route_molecules", "arguments": {"report_blob_ref": "e" * 64}})
    assert merges == 0 and document["hydration"]["members"]["v"]["status"] == "unsupported"
    document["hydration"]["members"]["v"].update(status="resolved", assembly_result_ref="e" * 64)
    errors = controller.hydration_submission_errors()
    assert any("INFERENCE_ADOPTION_REQUIRED" in error for error in errors)
