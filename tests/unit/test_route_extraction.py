"""Autonomous editing, explicit submissions, separate counters and real JSON history."""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator
from sqlalchemy import select

from drugpaper.agent.state import AgentAnswer
from drugpaper.config.settings import Settings
from drugpaper.documents.route_extraction.contracts import ExtractionInput, Route, route_gate
from drugpaper.documents.route_extraction.tools import state_tool
from drugpaper.gateway.base import ChatRequest, ChatResponse, ToolCall
from drugpaper.json_files.schemas import CreateFile, ReadFile
from drugpaper.json_files.tools import json_file_tools
from drugpaper.persistence.models import RouteExtractionRow
from drugpaper.services import Services
from drugpaper.skills.execution import invoke_entry
from drugpaper.skills.loader import load_package
from drugpaper.skills.protocol import SkillBudget, SkillContext, ToolCaller
from drugpaper.skills.registry import SkillRegistry
from drugpaper.tools.protocol import ToolContext
from drugpaper.tools.registry import ToolRegistry

ROOT = Path(__file__).resolve().parents[2]
PACKAGE = ROOT / "skills/single_route_extract"


class Scripted:
    def __init__(self, responses: list[tuple[str, dict[str, Any]]]) -> None:
        self.responses = list(responses)
        self.requests: list[tuple[str, ChatRequest]] = []

    async def chat(self, request: ChatRequest, *, task: str = "default") -> ChatResponse:
        self.requests.append((task, request))
        expected, value = self.responses.pop(0)
        assert task == expected, (task, expected, value)
        return ChatResponse(content=json.dumps(value))


def action(kind: str, **args: Any) -> tuple[str, dict[str, Any]]:
    return "route_extract", {"action": kind, "reason": "Synthetic explicit action", "arguments": args}


def patch(*ops: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    return action("patch", operations=list(ops))


def review_issue(target: str, value: Any, **overrides: Any) -> dict[str, Any]:
    return {
        "issue_id": "i1",
        "pointer": target,
        "current_value": value,
        "expected_value": ["corrected"],
        "criterion": "reference",
        "reason": "Label differs from the actual source image",
        "requested_change": "Correct this label using the source image",
        "evidence": ["e0"],
        **overrides,
    }


def issue_response(round: int = 1, **overrides: Any) -> tuple[str, dict[str, Any]]:
    return action(
        "address_review_issues",
        review_round=round,
        responses=[
            {
                "issue_id": "i1",
                "disposition": "corrected",
                "reason": "Corrected using the source image",
                "evidence": ["e0"],
                **overrides,
            }
        ],
    )


def node(ref: str) -> dict[str, Any]:
    return {
        "kind": "concrete",
        "molecule_index": 0,
        "references": [ref],
        "description": "synthetic",
        "evidence": ["e0"],
    }


@pytest.fixture
async def env(tmp_path: Path) -> AsyncIterator[Any]:
    sv = Services.from_settings(
        Settings(
            _env_file=None,
            database_url=f"sqlite:///{tmp_path}/route.db",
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
    session = await sv.collaboration().create_session(goal={"summary": "route test"}, user_id="default")
    task = await sv.collaboration().create_task(
        session_id=session,
        agent_name="route_extractor",
        description="synthetic route",
        output_schema=AgentAnswer.model_json_schema(),
        user_id="default",
    )
    store = sv.store_for("default")
    image = await store.put((PACKAGE / "tests/fixtures/image.png").read_bytes(), "image/png")
    route = {
        "nodes": {"n0": node("A"), "n1": node("B")},
        "steps": {
            "s0": {
                "reactants": ["n0"],
                "products": ["n1"],
                "label": None,
                "display_order": 0,
                "relation_kind": "optimization",
                "conditions_status": "not_reported",
                "conditions": [],
                "evidence": ["e0"],
            }
        },
        "catalog_roles": {},
        "evidence": {
            "e0": {"kind": "image_region", "source_image_blob_ref": image, "bbox": [0, 0, 1, 1], "text": None}
        },
        "unresolved": [],
    }
    initial = {
        "identity": {"schema_version": "route-draft-1"},
        "source": {
            "document_id": "doc",
            "classification_id": "c1",
            "layout_blob_ref": "layout",
            "source_image_blob_ref": image,
            "annotated_image": {"blob_ref": image},
        },
        "molecule_catalog": {"molecules": [{"index": 0, "smi": "C"}]},
        "route": route,
        "hydration": {"nodes": {}, "members": {}, "unresolved": []},
    }
    receipt = await sv.json_files().create(
        "default",
        session,
        CreateFile(
            logical_key="test-route",
            writer_task_id=task,
            editable_paths=["/route", "/hydration"],
            initial=initial,
        ),
    )
    registry = ToolRegistry([*json_file_tools(sv.json_files()), state_tool(sv.db, sv.json_files())])
    toolctx = ToolContext(
        user_id="default", session_id=session, task_id=task, scope_id="doc", run_id="owner", trace_id="trace"
    )
    toolctx.capability_state["_trusted_skill_tool_call"] = True
    calls: list[str] = []
    impls: dict[str, Any] = {}
    for name in registry.names():

        async def invoke(*, _name: str = name, **kwargs: Any) -> Any:
            calls.append(_name)
            result = await registry.invoke(
                toolctx, ToolCall(id="call", name=_name, arguments=kwargs), allowed={_name}, truncate=False
            )
            if not result.ok:
                raise RuntimeError(result.error)
            return result.data

        impls[name] = invoke

    async def classification(**kwargs: Any) -> Any:
        return {
            "is_current": True,
            "review_required": False,
            "output": {"decision": "classified", "primary_category": "Synthetic_Scheme_Single"},
            "source": {"layout_blob_ref": "layout", "source_image_blob_ref": image},
        }

    impls["inspect_figure_classification"] = classification
    loaded = load_package(PACKAGE, scope="system")
    assert loaded.ok, loaded.errors
    ctx = SkillContext(
        "default",
        "doc",
        receipt["file_id"],
        "skillrun",
        "trace",
        Scripted([]),
        ToolCaller(frozenset(impls), impls),
        store,
        SkillBudget(90, 3600),
    )
    try:
        yield sv, ctx, loaded, receipt, calls, initial
    finally:
        await sv.aclose()


async def execute(env: Any, responses: list[Any], **inputs: Any) -> Any:
    _, ctx, loaded, receipt, _, _ = env
    model = Scripted(responses)
    ctx.model = model
    result = await invoke_entry(loaded, "scripts/main.py:run", {"file_id": receipt["file_id"], **inputs}, ctx)
    Draft202012Validator(json.loads((PACKAGE / "schemas/output.json").read_text())).validate(
        result.artifacts[0].payload
    )
    assert not model.responses
    return result


async def test_many_autonomous_edits_then_explicit_review(env: Any) -> None:
    _, parser_context, *_ = env

    async def explore(**kwargs: Any) -> Any:
        return {"conclusion": "private exploration statement", "findings": [], "gaps": []}

    parser_context.tools.allowed |= {"explore_document"}
    parser_context.tools.impls["explore_document"] = explore
    result = await execute(
        env,
        [
            action("tool", name="explore_document", arguments={"query": "specific gap"}),
            patch({"op": "replace", "path": "/route/nodes/n0/description", "value": "edit1"}),
            patch({"op": "replace", "path": "/route/nodes/n0/description", "value": "edit2"}),
            action("request_structure_review"),
            (
                "route_review",
                {
                    "verdict": "revise",
                    "issues": [review_issue("/route/nodes/n0/references", ["A"])],
                    "coverage": ["s0"],
                },
            ),
            patch({"op": "replace", "path": "/route/nodes/n0/references/0", "value": "corrected"}),
            patch({"op": "replace", "path": "/route/nodes/n0/description", "value": "self checked"}),
            issue_response(),
            action("request_structure_review"),
            ("route_review", {"verdict": "pass", "issues": [], "coverage": ["s0", "n0", "n1"]}),
        ],
    )
    p = result.artifacts[0].payload
    assert p["status"] == "structure_completed" and p["structure_reviews"] == 2
    assert p["format_checks"] == 0 and p["file_version"] == 5
    _, ctx, *_ = env
    reviews = [req for task, req in ctx.model.requests if task == "route_review"]
    assert len(reviews) == 2
    for req in reviews:
        assert any(
            getattr(part, "data_b64", None)
            for message in req.messages
            if isinstance(message.content, list)
            for part in message.content
        )
        assert '"history"' not in req.messages[-1].text()
        assert '"last_structure_review"' not in req.messages[-1].text()
        assert "private exploration statement" not in req.messages[-1].text()
    parser_requests = [req for task, req in ctx.model.requests if task == "route_extract"]
    material = json.loads(parser_requests[-1].messages[-1].content[0].text)
    assert material["working_file"]["file_id"] == env[3]["file_id"]
    assert material["execution"]["max_actions"] == 30
    assert material["last_structure_review"]["result"]["issues"][0]["issue_id"] == "i1"


async def test_patch_and_review_can_complete_with_two_model_calls(env: Any) -> None:
    result = await execute(
        env,
        [
            action(
                "patch",
                operations=[{"op": "replace", "path": "/route/nodes/n0/description", "value": "review me"}],
                submit_for_review=True,
            ),
            ("route_review", {"verdict": "pass", "issues": [], "coverage": ["s0"]}),
        ],
        mode="with_hydration",
        format_check_limit=2,
        max_actions=1,
    )
    payload = result.artifacts[0].payload
    assert (payload["structure_reviews"], payload["format_checks"]) == (1, 1)
    assert payload["status"] == "completed" and payload["chemical_content_reviewed"] is False
    assert payload["reports"][-1]["content_reviewed"] is False
    assert payload["route"]["nodes"]["n0"]["smiles"] == "C"
    assert "molecule_index" not in payload["route"]["nodes"]["n0"]
    model_calls = env[1].model.requests
    assert [task for task, _ in model_calls] == ["route_extract", "route_review"]
    reviewed = json.loads(model_calls[1][1].messages[-1].content[0].text)
    assert reviewed["document"]["route"]["nodes"]["n0"]["description"] == "review me"
    assert reviewed["working_file"]["version"] == payload["reports"][0]["file_version"]


def generic_member_patch() -> tuple[str, dict[str, Any]]:
    return patch(
        {"op": "replace", "path": "/route/nodes/n0/kind", "value": "generic"},
        {
            "op": "add",
            "path": "/route/nodes/n0/groups",
            "value": [
                {
                    "variant_id": "variant-A",
                    "reference": "A",
                    "scaffold": {"molecule_index": 0},
                    "positions": {},
                    "substituents": {"R": {"kind": "text", "text": "Me"}},
                    "source_row": {"R": "Me"},
                    "evidence": ["e0"],
                }
            ],
        },
    )


async def test_hydration_initializes_every_member_and_blocks_premature_format(env: Any) -> None:
    result = await execute(
        env,
        [
            generic_member_patch(),
            action("request_structure_review"),
            ("route_review", {"verdict": "pass", "issues": [], "coverage": ["s0", "variant-A"]}),
            action("request_format_check"),
            action("report_blocked"),
        ],
        mode="with_hydration",
        format_check_limit=3,
    )
    payload = result.artifacts[0].payload
    assert payload["format_checks"] == 0 and payload["status"] == "needs_review"
    doc = json.loads(await env[1].blobs.get(payload["file_sha256"]))
    member = doc["hydration"]["members"]["variant-A"]
    assert member["status"] == "pending" and member["node_id"] == "n0"
    assert member["source_route_pointer"] == "/route/nodes/n0/groups/0"
    assert member["source_route_sha256"] == payload["approved_route_digest"]


async def test_bound_worker_autofills_members_and_recovers_without_reexecution(env: Any) -> None:
    from drugpaper.documents.route_extraction.tools import assembly_tool
    from drugpaper.persistence.models import JsonFileRow

    sv, ctx, _, receipt, *_ = env
    async with sv.db.session("default") as sql:
        file = await sql.get(JsonFileRow, receipt["file_id"])
    context = ToolContext(
        run_id="bound",
        trace_id="trace",
        session_id=file.session_id,
        task_id=file.writer_task_id,
        scope_id="doc",
    )
    registry = ToolRegistry([assembly_tool(ROOT / "skills/molecule_assemble", sv.store_for, sv.json_files())])
    calls = 0

    async def assemble(**kwargs: Any) -> Any:
        nonlocal calls
        calls += 1
        result = await registry.invoke(
            context,
            ToolCall(id="assembly", name="assemble_route_molecules", arguments=kwargs),
            allowed={"assemble_route_molecules"},
            truncate=False,
        )
        assert result.ok, result.error
        return result.data

    ctx.tools.allowed |= {"assemble_route_molecules"}
    ctx.tools.impls["assemble_route_molecules"] = assemble
    request = {
        "adaptation": {
            "base_smiles": "[CH4:1]",
            "reason": "Source-backed variable attachment",
            "evidence_refs": ["e0"],
            "operations": [{"kind": "attach", "target": {"atom_map": 1}, "fragment": {"definition": "R"}}],
        },
    }
    original_patch = ctx.tools.impls["patch_json"]
    interrupted = False

    async def interrupt_after_worker_patch(**kwargs: Any) -> Any:
        nonlocal interrupted
        if not interrupted and "-worker-" in kwargs["request_id"]:
            interrupted = True
            await original_patch(**kwargs)
            raise asyncio.CancelledError
        return await original_patch(**kwargs)

    ctx.tools.impls["patch_json"] = interrupt_after_worker_patch
    batch = generic_member_patch()
    first_member = batch[1]["arguments"]["operations"][1]["value"][0]
    other = copy.deepcopy(first_member)
    other.update(
        variant_id="variant-B",
        reference="B",
        substituents={"R": {"kind": "text", "text": "Cl"}},
        source_row={"R": "Cl"},
    )
    batch[1]["arguments"]["operations"][1]["value"].append(other)
    with pytest.raises(asyncio.CancelledError):
        await execute(
            env,
            [
                batch,
                action("request_structure_review"),
                ("route_review", {"verdict": "pass", "issues": [], "coverage": ["s0"]}),
                action(
                    "tool",
                    name="assemble_route_molecules",
                    arguments={
                        "file_id": receipt["file_id"],
                        "node_id": "n0",
                        "request": request,
                    },
                ),
            ],
            mode="with_hydration",
            format_check_limit=3,
        )
    result = await execute(env, [], mode="with_hydration", format_check_limit=3)
    payload = result.artifacts[0].payload
    assert payload["status"] == "completed" and calls == 1
    doc = json.loads(await ctx.blobs.get(payload["file_sha256"]))
    member = doc["hydration"]["members"]["variant-A"]
    assert member["normalized_structure"] == {"format": "smiles", "value": "CC"}
    assert member["source_route_sha256"] == payload["approved_route_digest"]
    group = payload["route"]["nodes"]["n0"]["groups"][0]
    assert group["complete_smiles"] == "CC" and group["assembly_status"] == "resolved"
    assert payload["route"]["nodes"]["n0"]["groups"][1]["complete_smiles"] == "CCl"
    replay = await execute(env, [], mode="with_hydration", format_check_limit=3)
    assert replay.artifacts[0].payload == payload and calls == 1


async def test_graph_reads_frozen_node_by_reference_with_scope_checks(env: Any) -> None:
    from drugpaper.documents.route_extraction.graph import graph_preparation_tool
    from drugpaper.persistence.models import JsonFileRow

    await execute(
        env,
        [
            action("request_structure_review"),
            ("route_review", {"verdict": "pass", "issues": [], "coverage": ["s0"]}),
        ],
        mode="with_hydration",
        format_check_limit=3,
    )
    sv, _, _, receipt, *_ = env
    async with sv.db.session("default") as sql:
        file = await sql.get(JsonFileRow, receipt["file_id"])
    registry = ToolRegistry([graph_preparation_tool(sv.store_for, sv.json_files())])
    ctx = ToolContext(
        run_id="bound",
        trace_id="trace",
        session_id=file.session_id,
        task_id=file.writer_task_id,
        scope_id="doc",
    )
    call = ToolCall(
        id="g", name="prepare_molecule_graph", arguments={"file_id": receipt["file_id"], "node_id": "n0"}
    )
    result = await registry.invoke(ctx, call, allowed={"prepare_molecule_graph"}, truncate=False)
    assert result.ok and result.data["source_esmiles"] == "C"
    assert result.data["source_binding"]["node_id"] == "n0"
    denied = await registry.invoke(
        ctx.model_copy(update={"scope_id": "another-doc"}), call, allowed={"prepare_molecule_graph"}
    )
    assert not denied.ok and "SCOPE_MISMATCH" in denied.error


async def test_repeated_report_pages_stop_without_rerunning_worker(env: Any) -> None:
    ctx = env[1]
    count = 0

    ref = await ctx.blobs.put(
        json.dumps({"scaffold_esmiles": "C", "members": []}).encode(), "application/json"
    )

    async def page(**kwargs: Any) -> Any:
        nonlocal count
        count += 1
        return {
            "report_blob_ref": ref,
            "status": "needs_review",
            "members": [],
            "total": 0,
            "has_more": False,
            "next_offset": None,
        }

    ctx.tools.allowed |= {"assemble_route_molecules"}
    ctx.tools.impls["assemble_route_molecules"] = page
    read = action("tool", name="assemble_route_molecules", arguments={"report_blob_ref": ref})
    result = await execute(
        env,
        [
            generic_member_patch(),
            action("request_structure_review"),
            ("route_review", {"verdict": "pass", "issues": [], "coverage": ["s0"]}),
            read,
            read,
            read,
        ],
        mode="with_hydration",
        format_check_limit=3,
    )
    assert count == 1
    assert result.artifacts[0].payload["status"] == "needs_review"
    assert result.artifacts[0].payload["format_checks"] == 0


async def test_member_with_specific_gap_can_finish_partial_format(env: Any) -> None:
    result = await execute(
        env,
        [
            generic_member_patch(),
            action("request_structure_review"),
            ("route_review", {"verdict": "pass", "issues": [], "coverage": ["s0"]}),
            patch(
                {"op": "replace", "path": "/hydration/members/variant-A/status", "value": "unsupported"},
                {
                    "op": "add",
                    "path": "/hydration/members/variant-A/diagnostics",
                    "value": [
                        {
                            "code": "UNSUPPORTED_LINKAGE",
                            "message": "Source requires a two-port bridge unavailable to this worker",
                        }
                    ],
                },
            ),
            action("request_format_check"),
        ],
        mode="with_hydration",
        format_check_limit=3,
    )
    assert result.artifacts[0].payload["status"] == "partial"
    assert result.artifacts[0].payload["format_checks"] == 1


async def test_recoverable_plan_error_is_not_final_unsupported(env: Any) -> None:
    result = await execute(
        env,
        [
            generic_member_patch(),
            action("request_structure_review"),
            ("route_review", {"verdict": "pass", "issues": [], "coverage": ["s0"]}),
            patch(
                {"op": "replace", "path": "/hydration/members/variant-A/status", "value": "unsupported"},
                {
                    "op": "add",
                    "path": "/hydration/members/variant-A/diagnostics",
                    "value": [{"code": "UNUSED_DEFINITIONS", "message": "No operation consumes: R"}],
                },
            ),
            action("request_format_check"),
            action("report_blocked"),
        ],
        mode="with_hydration",
        format_check_limit=3,
    )
    assert result.artifacts[0].payload["format_checks"] == 0
    requests = [r for task, r in env[1].model.requests if task == "route_extract"]
    assert "fix caller plan validation" in requests[-1].messages[-1].text()


async def test_projected_json_reader_is_limited_to_own_workfile(env: Any) -> None:
    result = await execute(
        env,
        [
            action("tool", name="read_json", arguments={"file_id": "another-workfile"}),
            action("report_blocked"),
        ],
    )
    assert result.artifacts[0].payload["status"] == "needs_review"
    assert env[4].count("read_json") == 2  # Controller's initial/final reads only.
    requests = [r for task, r in env[1].model.requests if task == "route_extract"]
    assert "READ_JSON_ONLY_CURRENT_WORKFILE" in requests[-1].messages[-1].text()


@pytest.mark.parametrize(
    "defect", [None, "missing_report", "wrong_candidate", "wrong_scaffold", "wrong_member"]
)
async def test_resolved_member_must_copy_real_worker_report(env: Any, defect: str | None) -> None:
    ctx = env[1]
    report = {
        "scaffold_esmiles": "WRONG" if defect == "wrong_scaffold" else "C",
        "members": [
            {
                "member_id": "OTHER" if defect == "wrong_member" else "variant-A",
                "status": "resolved",
                "candidates": [{"smiles": "CC", "esmiles": "CC<sep>"}],
            }
        ],
    }
    ref = await ctx.blobs.put(json.dumps(report).encode(), "application/json")

    async def assemble(**kwargs: Any) -> Any:
        return {
            "report_blob_ref": ref,
            "status": "completed",
            "members": report["members"],
            "total": 1,
            "has_more": False,
            "next_offset": None,
        }

    ctx.tools.allowed |= {"assemble_route_molecules"}
    ctx.tools.impls["assemble_route_molecules"] = assemble
    responses = [
        generic_member_patch(),
        action("request_structure_review"),
        ("route_review", {"verdict": "pass", "issues": [], "coverage": ["s0"]}),
    ]
    if defect != "missing_report":
        responses.append(action("tool", name="assemble_route_molecules", arguments={"request": {}}))
    responses += [
        patch(
            {"op": "replace", "path": "/hydration/members/variant-A/status", "value": "resolved"},
            {"op": "add", "path": "/hydration/members/variant-A/assembly_result_ref", "value": ref},
            {
                "op": "add",
                "path": "/hydration/members/variant-A/normalized_structure",
                "value": {"format": "smiles", "value": "C=N" if defect == "wrong_candidate" else "CC"},
            },
        ),
    ]
    if defect is not None:
        responses.extend([action("request_format_check"), action("report_blocked")])
    result = await execute(env, responses, mode="with_hydration", format_check_limit=3)
    assert result.artifacts[0].payload["format_checks"] == (0 if defect else 1)
    assert result.artifacts[0].payload["status"] == ("needs_review" if defect else "completed")


async def test_exploration_returns_to_original_parser_without_review(env: Any) -> None:
    _, ctx, *_ = env

    async def explore(**kwargs: Any) -> Any:
        assert kwargs["query"] == "compound label"
        return {"findings": [], "conclusion": "No match", "gaps": ["label unknown"]}

    ctx.tools.impls["explore_document"] = explore
    ctx.tools.allowed = ctx.tools.allowed | {"explore_document"}
    result = await execute(
        env,
        [
            action("tool", name="explore_document", arguments={"query": "compound label"}),
            patch({"op": "replace", "path": "/route/nodes/n0/description", "value": "still investigating"}),
            action("report_blocked"),
        ],
    )
    assert result.artifacts[0].payload["structure_reviews"] == 0
    assert result.artifacts[0].payload["file_version"] == 2


async def test_five_formal_rejections_preserve_last_version(env: Any) -> None:
    responses: list[Any] = []
    targets = [
        ("/route/nodes/n0/description", "synthetic", "revision 0"),
        ("/route/nodes/n1/description", "synthetic", "revision 1"),
        ("/route/steps/s0/label", None, "revision 2"),
        ("/route/nodes/n0/molecule_index", 0, None),
        ("/route/nodes/n1/molecule_index", 0, None),
    ]
    for i, (target, current_value, expected_value) in enumerate(targets):
        responses.extend(
            [
                action("request_structure_review"),
                (
                    "route_review",
                    {
                        "verdict": "revise",
                        "issues": [review_issue(target, current_value, expected_value=expected_value)],
                        "coverage": ["s0"],
                    },
                ),
            ]
        )
        if i < len(targets) - 1:
            responses.append(patch({"op": "replace", "path": target, "value": expected_value}))
            responses.append(issue_response(round=i + 1))
    result = await execute(env, responses)
    p = result.artifacts[0].payload
    assert p["status"] == "needs_review" and p["structure_reviews"] == 5 and p["file_version"] == 5
    replay = await execute(env, [])
    assert replay.artifacts[0].payload["structure_reviews"] == 5


def test_review_rebinding_requires_a_move_within_the_same_substituent_map() -> None:
    from drugpaper.documents.route_extraction.review_consistency import (
        consistency_errors,
        renamed_substituent_pointer,
        review_ledger,
    )

    pointer = "/route/nodes/reactant/groups/0/substituents/old"
    original = {"kind": "text", "text": "old"}
    corrected = {"kind": "text", "text": "new"}
    reviewed = {
        "route": {
            "nodes": {"reactant": {"groups": [{"variant_id": "m", "substituents": {"old": original}}]}},
            "evidence": {},
        }
    }
    revised = copy.deepcopy(reviewed)
    member = revised["route"]["nodes"]["reactant"]["groups"][0]
    member["substituents"] = {"new": corrected}
    issue = review_issue(pointer, original, expected_value=corrected)
    expected_pointer = pointer.rsplit("/", 1)[0] + "/new"
    assert renamed_substituent_pointer(reviewed, revised, issue) == expected_pointer
    wrong_member = copy.deepcopy(revised)
    wrong_member["route"]["nodes"]["reactant"]["groups"][0]["variant_id"] = "different"
    assert renamed_substituent_pointer(reviewed, wrong_member, issue) is None
    already_present = copy.deepcopy(reviewed)
    already_present["route"]["nodes"]["reactant"]["groups"][0]["substituents"]["new"] = corrected
    assert renamed_substituent_pointer(already_present, revised, issue) is None
    reports = [
        {"kind": "structure_review", "round": 1, "result": {"issues": [issue]}},
        {"kind": "issue_pointer_rebinding", "issue_key": "1:i1", "replacement_pointer": expected_pointer},
    ]
    ledger = review_ledger(reports)
    assert ledger[0]["pointer"] == expected_pointer and ledger[0]["removed_pointer"] == pointer
    assert not consistency_errors(revised, {"verdict": "pass", "issues": []}, reports)
    member["substituents"]["old"] = original
    assert consistency_errors(revised, {"verdict": "pass", "issues": []}, reports)


@pytest.mark.parametrize("no_op", [False, True])
async def test_identical_snapshot_never_spends_another_review(env: Any, no_op: bool) -> None:
    responses = [
        action("request_structure_review"),
        (
            "route_review",
            {
                "verdict": "revise",
                "issues": [review_issue("/route/nodes/n0/references", ["A"])],
                "coverage": ["s0"],
            },
        ),
    ]
    if no_op:
        responses.append(patch({"op": "replace", "path": "/route/nodes/n0/references/0", "value": "A"}))
    responses += [action("request_structure_review"), action("report_blocked")]
    result = await execute(env, responses)
    p = result.artifacts[0].payload
    assert p["structure_reviews"] == 1
    assert p["file_version"] == (2 if no_op else 1)
    parser_requests = [r for t, r in env[1].model.requests if t == "route_extract"]
    assert "UNCHANGED_REVIEW_SNAPSHOT" in parser_requests[-1].messages[-1].text()
    replay = await execute(env, [])
    assert replay.artifacts[0].payload["structure_reviews"] == 1


async def test_changed_route_still_requires_each_issue_response(env: Any) -> None:
    issues = [
        review_issue("/route/nodes/n0/references", ["A"], expected_value=["C"]),
        review_issue("/route/nodes/n1/references", ["B"], expected_value=["D"], issue_id="i2"),
    ]
    result = await execute(
        env,
        [
            action("request_structure_review"),
            ("route_review", {"verdict": "revise", "issues": issues, "coverage": ["s0"]}),
            patch({"op": "replace", "path": "/route/nodes/n0/references/0", "value": "C"}),
            issue_response(),
            action("request_structure_review"),
            patch({"op": "replace", "path": "/route/nodes/n1/references/0", "value": "D"}),
            issue_response(issue_id="i2"),
            action("request_structure_review"),
            ("route_review", {"verdict": "pass", "issues": [], "coverage": ["n0", "n1", "s0"]}),
        ],
    )
    p = result.artifacts[0].payload
    assert p["status"] == "structure_completed" and p["structure_reviews"] == 2
    parser_requests = [r for t, r in env[1].model.requests if t == "route_extract"]
    assert any(
        "i2: explicit address_review_issues response required" in r.messages[-1].text()
        for r in parser_requests
    )
    assert len([r for r in p["reports"] if r["kind"] == "issue_response"]) == 2


async def test_unrelated_patch_cannot_claim_an_issue_was_corrected(env: Any) -> None:
    result = await execute(
        env,
        [
            action("request_structure_review"),
            (
                "route_review",
                {
                    "verdict": "revise",
                    "issues": [review_issue("/route/nodes/n0/references", ["A"])],
                    "coverage": ["s0"],
                },
            ),
            patch({"op": "replace", "path": "/route/nodes/n0/description", "value": "cosmetic change"}),
            issue_response(),
            action("request_structure_review"),
            action("report_blocked"),
        ],
    )
    assert result.artifacts[0].payload["structure_reviews"] == 1
    parser_requests = [r for t, r in env[1].model.requests if t == "route_extract"]
    assert any("no change at the reviewed pointer" in r.messages[-1].text() for r in parser_requests)


@pytest.mark.parametrize(
    "invalid",
    [
        {"pointer": "/route/nodes/missing"},
        {"current_value": ["a stale value"]},
        {"evidence": ["an unregistered source"]},
    ],
)
async def test_invalid_review_is_recorded_but_not_counted(env: Any, invalid: Any) -> None:
    result = await execute(
        env,
        [
            action("request_structure_review"),
            (
                "route_review",
                {
                    "verdict": "revise",
                    "issues": [review_issue("/route/nodes/n0/references", ["A"], **invalid)],
                    "coverage": ["s0"],
                },
            ),
            action("request_structure_review"),
            ("route_review", {"verdict": "pass", "issues": [], "coverage": ["s0"]}),
        ],
    )
    p = result.artifacts[0].payload
    assert p["structure_reviews"] == 1 and p["status"] == "structure_completed"
    assert [r["kind"] for r in p["reports"]] == ["invalid_structure_review", "structure_review"]
    reviews = [r for t, r in env[1].model.requests if t == "route_review"]
    assert "review_validation_errors" in reviews[-1].messages[-1].text()


async def test_dispute_requires_new_original_source_binding(env: Any) -> None:
    original = env[-1]["route"]["evidence"]["e0"]
    renamed = {**original, "text": "rewritten explanation is not new evidence"}
    new_region = {
        **original,
        "bbox": [1, 1, 2, 2],
        "text": "Another source region independently supports the label",
    }
    result = await execute(
        env,
        [
            action("request_structure_review"),
            (
                "route_review",
                {
                    "verdict": "revise",
                    "issues": [review_issue("/route/nodes/n0/references", ["A"])],
                    "coverage": ["s0"],
                },
            ),
            patch({"op": "add", "path": "/route/evidence/renamed", "value": renamed}),
            issue_response(disposition="disputed", evidence=["renamed"]),
            action("request_structure_review"),
            patch({"op": "add", "path": "/route/evidence/new_region", "value": new_region}),
            issue_response(disposition="disputed", evidence=["new_region"]),
            action("request_structure_review"),
            (
                "route_review",
                {
                    "verdict": "pass",
                    "issues": [],
                    "retractions": [
                        {
                            "review_round": 1,
                            "issue_id": "i1",
                            "reason": "New independent source disproves the earlier claim",
                            "evidence": ["new_region"],
                        }
                    ],
                    "coverage": ["s0", "new_region"],
                },
            ),
        ],
    )
    assert result.artifacts[0].payload["structure_reviews"] == 2
    reviews = [r for t, r in env[1].model.requests if t == "route_review"]
    assert len(reviews) == 2
    assert '"issue_responses"' not in reviews[-1].messages[-1].text()
    parser_requests = [r for t, r in env[1].model.requests if t == "route_extract"]
    assert any("dispute requires new source evidence" in r.messages[-1].text() for r in parser_requests)


async def test_reverting_an_addressed_issue_blocks_resubmission(env: Any) -> None:
    result = await execute(
        env,
        [
            action("request_structure_review"),
            (
                "route_review",
                {
                    "verdict": "revise",
                    "issues": [review_issue("/route/nodes/n0/references", ["A"], expected_value=["C"])],
                    "coverage": ["s0"],
                },
            ),
            patch({"op": "replace", "path": "/route/nodes/n0/references/0", "value": "C"}),
            issue_response(),
            patch({"op": "replace", "path": "/route/nodes/n0/references/0", "value": "A"}),
            patch({"op": "replace", "path": "/route/nodes/n1/description", "value": "different draft"}),
            action("request_structure_review"),
            action("report_blocked"),
        ],
    )
    assert result.artifacts[0].payload["structure_reviews"] == 1
    parser_requests = [r for t, r in env[1].model.requests if t == "route_extract"]
    assert "no change at the reviewed pointer" in parser_requests[-1].messages[-1].text()


def test_position_normalization_preserves_group_internal_locants() -> None:
    from drugpaper.documents.route_extraction.contracts import Member, member_position_errors

    def member(position: str, group: str, raw: str) -> Member:
        return Member.model_validate(
            {
                "variant_id": "v",
                "reference": "compound",
                "scaffold": {"molecule_index": 0},
                "positions": {"X": position},
                "substituents": {"X": {"kind": "text", "text": group}},
                "source_row": {"X": raw},
                "evidence": ["e0"],
            }
        )

    assert member_position_errors(member("3′", "Cl", "3′-Cl")) == []
    assert member_position_errors(member("4", "2-pyridyl", "2-pyridyl")) == []
    assert member_position_errors(member("2,4", "F", "2,4-F")) == []
    assert member_position_errors(member("3′-Cl", "3′-Cl", "3′-Cl"))
    assert member_position_errors(member("3′", "3′-Cl", "3′-Cl"))
    assert member_position_errors(member("4-CHO", "CHO", "4-CHO"))


async def test_compound_references_cannot_be_evidence_identifiers(env: Any) -> None:
    result = await execute(
        env,
        [
            patch({"op": "replace", "path": "/route/nodes/n0/references/0", "value": "e0"}),
            action("request_structure_review"),
            patch({"op": "replace", "path": "/route/nodes/n0/references/0", "value": "source-compound-A"}),
            action("request_structure_review"),
            ("route_review", {"verdict": "pass", "issues": [], "coverage": ["n0", "s0"]}),
        ],
    )
    assert result.artifacts[0].payload["structure_reviews"] == 1
    requests = [r for t, r in env[1].model.requests if t == "route_extract"]
    assert any("references must contain source compound labels" in r.messages[-1].text() for r in requests)


async def test_schema_figure2_and_explicit_second_phase_limit() -> None:
    sample = json.loads((ROOT / "docs/validation/figure2-structured-draft-2026-12-11.json").read_text())
    route = Route.model_validate(sample["route"])
    assert route_gate(route, {0, 1, 2, 3, 4}) == []
    assert len(route.nodes["n1"].groups) == 10 and len(route.nodes["n2"].groups) == 15
    with pytest.raises(ValueError, match="format_check_limit"):
        ExtractionInput(file_id="f", mode="with_hydration")
    bad = copy.deepcopy(sample["route"])
    bad["steps"]["s0"]["products"] = ["missing"]
    assert any("dangling" in e for e in route_gate(Route.model_validate(bad), {0, 1, 2, 3, 4}))


async def test_registry_deterministic_replay(env: Any, tmp_path: Path) -> None:
    sv, *_ = env
    registry = SkillRegistry(sv.db, snapshot_root=tmp_path / "snapshots")
    row = await registry.register(PACKAGE, scope="system", activate=True)
    assert row.status == "active", row.test_report


async def test_control_owner_and_state_survive(env: Any) -> None:
    sv, _, _, receipt, _, _ = env
    await execute(env, [action("report_blocked")])
    async with sv.db.session("default") as sql:
        row = await sql.scalar(select(RouteExtractionRow).where(RouteExtractionRow.id == receipt["file_id"]))
        assert row.state["status"] == "needs_review"
    tool = state_tool(sv.db, sv.json_files())
    context = ToolContext(
        user_id="default",
        session_id=row.session_id,
        task_id=row.task_id,
        scope_id="doc",
        run_id="other",
        trace_id="trace",
        capability_state={"_trusted_skill_tool_call": True},
    )
    result = await ToolRegistry([tool]).invoke(
        context,
        ToolCall(id="other", name="route_execution_state", arguments={"file_id": receipt["file_id"]}),
        allowed={"route_execution_state"},
    )
    assert not result.ok and "OWNED" in result.error
    current = await sv.json_files().read("default", row.session_id, ReadFile(file_id=receipt["file_id"]))
    assert current["version"] == 1


@pytest.mark.parametrize("category", ["Synthetic_Scheme_Single", "Synthetic_Scheme_Multi", "Other"])
async def test_material_preparation_reuses_indices_and_persists_snapshot(env: Any, category: str) -> None:
    from test_figure_classification import seed

    from drugpaper.documents.figure_classification.schemas import InspectClassification
    from drugpaper.documents.route_extraction.tools import image_material_tool, preparation_tool
    from drugpaper.documents.tools import document_tools
    from drugpaper.persistence.models import DocumentRow
    from drugpaper.tools.crop import crop_image_regions_tool
    from drugpaper.tools.mol_recognize import RecognizeMoleculesInput
    from drugpaper.tools.protocol import ToolResult, tool

    sv, _, _, _, _, _ = env
    store = sv.store_for("default")
    layout, image, *_ = await seed(sv.db, store)
    catalog = {
        "img_path": "merged_images/a.png",
        "blob_ref": image,
        "width": 20,
        "height": 20,
        "molecules": [{"index": 5, "bbox": [1, 1, 12, 12], "status": "detect_only"}],
    }
    async with sv.db.session("default") as sql:
        row = await sql.get(DocumentRow, "doc")
        row.molecular_result = {"figures": [catalog]}

    @tool("recognize_molecules", "test recognizer", input_model=RecognizeMoleculesInput)
    async def recognize(ctx: ToolContext, args: RecognizeMoleculesInput) -> ToolResult:
        return ToolResult(
            ok=True,
            data={
                "results": [{"input_index": i, "smi": "C", "esmi": "C"} for i in range(len(args.blob_refs))]
            },
        )

    @tool("inspect_figure_classification", "test classification", input_model=InspectClassification)
    async def classification(ctx: ToolContext, args: InspectClassification) -> ToolResult:
        return ToolResult(
            ok=True,
            data={
                "is_current": True,
                "review_required": False,
                "output": {"decision": "classified", "primary_category": category},
                "source": {"block_ref": "blk:0:7", "source_image_blob_ref": image, "layout_blob_ref": layout},
            },
        )

    registry = ToolRegistry(
        [
            *document_tools(sv.db, sv.store_for),
            crop_image_regions_tool(sv.store_for),
            recognize,
            classification,
        ]
    )
    registry.register(image_material_tool(sv.db, registry, sv.store_for))
    registry.register(preparation_tool(sv.db, sv.json_files(), sv.store_for, registry))
    async with sv.db.session("default") as sql:
        from drugpaper.persistence.models import JsonFileRow

        file = await sql.scalar(select(JsonFileRow))
    ctx = ToolContext(
        run_id="material-test",
        trace_id="trace",
        scope_id="doc",
        session_id=file.session_id,
        task_id=file.writer_task_id,
    )
    result = await registry.invoke(
        ctx,
        ToolCall(
            id="prepare",
            name="prepare_route_extraction",
            arguments={"block_ref": "blk:0:7", "classification_id": "test", "request_id": "prepare"},
        ),
        allowed={"prepare_route_extraction"},
        truncate=False,
    )
    if category == "Other":
        assert not result.ok and "CLASSIFICATION_NOT_ELIGIBLE" in result.error
        return
    assert result.ok, result.error
    template = result.data["skill_call"]["arguments"]
    assert template["target_ref"] == template["inputs"]["file_id"] == result.data["file_id"]
    for ref in result.refs:
        if len(ref) == 64:
            assert await store.exists(ref)
    result = await registry.invoke(
        ctx,
        ToolCall(
            id="detect-only",
            name="prepare_route_image",
            arguments={"block_ref": "blk:0:7", "recompute": True, "recognize": False},
        ),
        allowed={"prepare_route_image"},
        truncate=False,
    )
    assert result.ok, result.error
    base_ref = result.data["catalog_ref"]
    result = await registry.invoke(
        ctx,
        ToolCall(
            id="recognize-snapshot",
            name="prepare_route_image",
            arguments={"block_ref": "blk:0:7", "catalog_ref": base_ref, "recompute": True},
        ),
        allowed={"prepare_route_image"},
        truncate=False,
    )
    assert result.ok, result.error
    assert result.data["catalog_ref"] != base_ref
    previous = json.loads(await store.get(base_ref))
    current = json.loads(await store.get(result.data["catalog_ref"]))
    assert previous["catalog"]["molecules"][0]["status"] == "detect_only"
    assert current["based_on_catalog_ref"] == base_ref
    assert result.data["context_image"] is True
    mol = result.data["catalog"]["molecules"][0]
    assert mol["index"] == 5 and mol["smi"] == "C" and mol["crop_blob_ref"]
    assert await store.exists(result.data["catalog_ref"])
    async with sv.db.session("default") as sql:
        row = await sql.get(DocumentRow, "doc")
        assert row.molecular_result["figures"][0] == catalog
    denied = await registry.invoke(
        ctx,
        ToolCall(id="denied", name="prepare_route_image", arguments={"block_ref": "blk:0:7"}),
        allowed=set(),
    )
    assert not denied.ok
    invalid = await registry.invoke(
        ctx,
        ToolCall(id="invalid", name="prepare_route_image", arguments={"block_ref": "invalid"}),
        allowed={"prepare_route_image"},
    )
    assert not invalid.ok


async def test_invalid_container_patch_returns_to_parser_without_review(env: Any) -> None:
    result = await execute(
        env,
        [
            action("tool", name="assemble_route_molecules", arguments={"request": {}}),
            patch({"op": "add", "path": "/route/nodes", "value": {}}),
            patch({"op": "replace", "path": "/route/nodes/n0/description", "value": "recovered"}),
            action("report_blocked"),
        ],
    )
    assert result.artifacts[0].payload["file_version"] == 2
    assert result.artifacts[0].payload["structure_reviews"] == 0


async def test_pending_patch_replays_idempotently_after_interruption(env: Any) -> None:
    sv, ctx, loaded, receipt, _, _ = env
    original = ctx.tools.impls["patch_json"]
    crashed = False

    async def interrupted(**kwargs: Any) -> Any:
        nonlocal crashed
        result = await original(**kwargs)
        if not crashed:
            crashed = True
            raise OSError("synthetic interruption after commit")
        return result

    ctx.tools.impls["patch_json"] = interrupted
    ctx.model = Scripted([patch({"op": "add", "path": "/route/nodes/n0/references/-", "value": "one"})])
    with pytest.raises(OSError, match="synthetic interruption"):
        await invoke_entry(loaded, "scripts/main.py:run", {"file_id": receipt["file_id"]}, ctx)
    ctx.tools.impls["patch_json"] = original
    result = await execute(env, [action("report_blocked")])
    assert result.artifacts[0].payload["file_version"] == 2
    async with sv.db.session("default") as sql:
        row = await sql.scalar(select(RouteExtractionRow).where(RouteExtractionRow.id == receipt["file_id"]))
        assert row.state["structure_reviews"] == 0 and row.state["pending_patch"] is None


async def test_assembly_adapter_uses_real_worker_without_recursive_skill(env: Any) -> None:
    from test_molecule_assembly import require_engine

    from drugpaper.documents.route_extraction.tools import assembly_tool

    require_engine()
    sv, *_ = env
    tool = assembly_tool(ROOT / "skills/molecule_assemble", sv.store_for)
    registry = ToolRegistry([tool])
    ctx = ToolContext(run_id="assembly", trace_id="trace")
    request = {
        "scaffold_esmiles": "*c1ccccc1<sep><a>0:R[1]</a>",
        "members": [{"member_id": "one", "definitions": {"R1": "Me"}}],
    }
    result = await registry.invoke(
        ctx,
        ToolCall(id="one", name="assemble_route_molecules", arguments={"request": request}),
        allowed={"assemble_route_molecules"},
        truncate=False,
    )
    assert result.ok, result.error
    assert result.data["status"] == "resolved"
    assert result.data["members"][0]["candidates"][0]["smiles"] == "Cc1ccccc1"
    assert await sv.store_for("default").exists(result.data["report_blob_ref"])
    invalid = await registry.invoke(
        ctx,
        ToolCall(id="bad", name="assemble_route_molecules", arguments={"request": {"bad": 1}}),
        allowed={"assemble_route_molecules"},
    )
    assert not invalid.ok and not invalid.refs


async def test_untrusted_model_cannot_write_controller_state(env: Any) -> None:
    sv, _, _, receipt, _, _ = env
    async with sv.db.session("default") as sql:
        from drugpaper.persistence.models import JsonFileRow

        file = await sql.get(JsonFileRow, receipt["file_id"])
    ctx = ToolContext(
        run_id="untrusted", trace_id="t", session_id=file.session_id, task_id=file.writer_task_id
    )
    result = await ToolRegistry([state_tool(sv.db, sv.json_files())]).invoke(
        ctx,
        ToolCall(
            id="fake",
            name="route_execution_state",
            arguments={"file_id": receipt["file_id"], "state": {"structure_reviews": 0}},
        ),
        allowed={"route_execution_state"},
    )
    assert not result.ok and result.error == "SKILL_CONTROLLER_ONLY"


async def test_hydration_fact_revision_reuses_structure_budget(env: Any) -> None:
    result = await execute(
        env,
        [
            generic_member_patch(),
            action("request_structure_review"),
            ("route_review", {"verdict": "pass", "issues": [], "coverage": ["s0"]}),
            action("request_structure_revision"),
            patch(
                {
                    "op": "replace",
                    "path": "/route/nodes/n0/description",
                    "value": "fact corrected after supplementation",
                },
                {"op": "replace", "path": "/route/nodes/n0/kind", "value": "concrete"},
                {"op": "remove", "path": "/route/nodes/n0/groups/0"},
            ),
            action("request_structure_review"),
            ("route_review", {"verdict": "pass", "issues": [], "coverage": ["s0"]}),
        ],
        mode="with_hydration",
        format_check_limit=2,
    )
    p = result.artifacts[0].payload
    assert (p["structure_reviews"], p["format_checks"]) == (2, 1)
    assert p["status"] == "completed"


async def test_material_directory_can_be_read_by_pointer_only_in_own_task(env: Any) -> None:
    from drugpaper.documents.route_extraction.tools import material_reader_tool

    sv, ctx, *_ = env

    async def explore(**kwargs: Any) -> Any:
        return {"conclusion": "original evidence", "gaps": []}

    ctx.tools.impls["explore_document"] = explore
    ctx.tools.allowed |= {"explore_document"}
    await execute(
        env,
        [
            action("tool", name="explore_document", arguments={"query": "specific gap"}),
            action("report_blocked"),
        ],
    )
    async with sv.db.session("default") as sql:
        row = await sql.scalar(select(RouteExtractionRow))
    toolctx = ToolContext(
        run_id="reader", trace_id="trace", scope_id="doc", session_id=row.session_id, task_id=row.task_id
    )
    args = {
        "file_id": row.id,
        "result_ref": row.state["tool_materials"][0]["result_ref"],
        "pointer": "/conclusion",
    }
    registry = ToolRegistry([material_reader_tool(sv.db, sv.store_for)])
    result = await registry.invoke(
        toolctx,
        ToolCall(id="read", name="read_route_material", arguments=args),
        allowed={"read_route_material"},
    )
    assert result.ok and result.data["value"] == "original evidence"
    assert result.refs == [args["result_ref"]]
    other = toolctx.model_copy(update={"task_id": "other"})
    denied = await registry.invoke(
        other, ToolCall(id="bad", name="read_route_material", arguments=args), allowed={"read_route_material"}
    )
    assert not denied.ok


async def test_assembly_adapter_all_25_members_and_fixed_report_pagination(env: Any) -> None:
    from test_molecule_assembly import require_engine

    from drugpaper.documents.route_extraction.tools import assembly_tool

    require_engine()
    sv, *_ = env
    registry = ToolRegistry([assembly_tool(ROOT / "skills/molecule_assemble", sv.store_for)])
    ctx = ToolContext(run_id="25-members", trace_id="trace")
    fixture = json.loads((ROOT / "docs/validation/molecule-assembly-figure2-v3-inputs.json").read_text())
    total = 0
    for case in fixture["cases"]:
        request = copy.deepcopy(case["inputs"])
        expected_source_hash = request["adaptation"].pop("source_esmiles_sha256")
        result = await registry.invoke(
            ctx,
            ToolCall(
                id="assemble",
                name="assemble_route_molecules",
                arguments={"request": request, "limit": 10},
            ),
            allowed={"assemble_route_molecules"},
            truncate=False,
        )
        assert result.ok, result.error
        assert result.data["source_esmiles_sha256"] == expected_source_hash
        assert "source_esmiles_sha256" not in request["adaptation"]
        members = list(result.data["members"])
        ref = result.data["report_blob_ref"]
        while result.data["has_more"]:
            result = await registry.invoke(
                ctx,
                ToolCall(
                    id="page",
                    name="assemble_route_molecules",
                    arguments={"report_blob_ref": ref, "offset": result.data["next_offset"], "limit": 10},
                ),
                allowed={"assemble_route_molecules"},
                truncate=False,
            )
            assert result.ok and result.data["report_blob_ref"] == ref
            members.extend(result.data["members"])
        assert len(members) == len(case["inputs"]["members"])
        for member in members:
            assert member["status"] == "resolved"
            assert member["candidates"][0]["smiles"] == case["expected_smiles"][member["member_id"]]
        total += len(members)
    assert total == 25


def test_explicit_ranges_require_members_but_unenumerated_generic_is_allowed() -> None:
    sample = json.loads((ROOT / "docs/validation/figure2-structured-draft-2026-12-11.json").read_text())
    route = Route.model_validate(sample["route"])
    route.nodes["n1"].groups.pop()
    assert any("completely expanded" in error for error in route_gate(route, {0, 1, 2, 3, 4}))
    route.nodes["n1"].groups.clear()
    route.nodes["n1"].references = []
    route.nodes["n1"].variable_definitions.member_mapping_status = "not_required"
    assert route_gate(route, {0, 1, 2, 3, 4}) == []


async def test_newly_detected_catalog_can_be_used_for_structure_and_hydration(env: Any) -> None:
    _, ctx, _, _, _, initial = env
    snapshot = {
        "document_id": "doc",
        "layout_blob_ref": "layout",
        "source_blob_ref": initial["source"]["source_image_blob_ref"],
        "catalog": {"molecules": [{"index": 7, "status": "recognized", "smi": "CO"}]},
    }
    ref = await ctx.blobs.put(json.dumps(snapshot).encode(), "application/json")

    async def prepare(**kwargs: Any) -> Any:
        return {
            "catalog_ref": ref,
            "source_blob_ref": snapshot["source_blob_ref"],
            "catalog": snapshot["catalog"],
            "context_image": True,
            "image": {"blob_ref": snapshot["source_blob_ref"], "mime": "image/png"},
        }

    ctx.tools.allowed |= {"prepare_route_image"}
    ctx.tools.impls["prepare_route_image"] = prepare
    result = await execute(
        env,
        [
            action("tool", name="prepare_route_image", arguments={"block_ref": "blk:0:0", "recompute": True}),
            patch(
                {"op": "replace", "path": "/route/nodes/n0/molecule_index", "value": 7},
                {"op": "add", "path": "/route/nodes/n0/catalog_ref", "value": ref},
            ),
            action("request_structure_review"),
            ("route_review", {"verdict": "pass", "issues": [], "coverage": ["s0"]}),
        ],
        mode="with_hydration",
        format_check_limit=1,
    )
    assert result.artifacts[0].payload["status"] == "completed"
    from drugpaper.json_files.schemas import ReadFile

    sv = env[0]
    async with sv.db.session("default") as sql:
        row = await sql.scalar(select(RouteExtractionRow))
    receipt = await sv.json_files().read("default", row.session_id, ReadFile(file_id=row.id))
    doc = json.loads(await ctx.blobs.get(receipt["blob_ref"]))
    assert doc["hydration"]["nodes"]["n0"]["raw_structure"]["value"] == "CO"
    assert doc["hydration"]["nodes"]["n0"]["source_molecule"]["catalog_ref"] == ref


@pytest.mark.parametrize("category", ["Synthetic_Scheme_Single", "Synthetic_Scheme_Multi"])
async def test_agent_registry_skill_runtime_and_task_submission_are_connected(
    env: Any, tmp_path: Path, category: str
) -> None:
    from test_figure_classification import seed

    from drugpaper.documents.figure_classification.schemas import InspectClassification
    from drugpaper.persistence.models import AgentTaskRow, ArtifactRow, DocumentRow, JsonFileRow
    from drugpaper.tools.protocol import ToolResult, tool

    sv, _, _, original, _, _ = env
    sv.settings.documents_root = tmp_path / "documents"
    store = sv.store_for("default")
    layout, image, *_ = await seed(sv.db, store)
    async with sv.db.session("default") as sql:
        doc = await sql.get(DocumentRow, "doc")
        doc.molecular_result = {
            "figures": [
                {
                    "img_path": "merged_images/a.png",
                    "blob_ref": image,
                    "width": 20,
                    "height": 20,
                    "molecules": [{"index": 0, "bbox": [1, 1, 12, 12], "status": "recognized", "smi": "C"}],
                }
            ]
        }
        file = await sql.get(JsonFileRow, original["file_id"])

    @tool(
        "inspect_figure_classification", "frozen synthetic classification", input_model=InspectClassification
    )
    async def classification(ctx: ToolContext, args: InspectClassification) -> ToolResult:
        return ToolResult(
            ok=True,
            data={
                "is_current": True,
                "review_required": False,
                "output": {"decision": "classified", "primary_category": category},
                "source": {"block_ref": "blk:0:7", "source_image_blob_ref": image, "layout_blob_ref": layout},
            },
        )

    bundle = await sv.skills()
    staged_version = await bundle.registry.register(PACKAGE, scope="system")
    await bundle.registry.activate(staged_version.id)
    await bundle.refresh()
    bundle.tools.replace(classification)
    first_route = {
        "nodes": {"n0": node("A"), "n1": node("B")},
        "steps": {
            "s0": {
                "reactants": ["n0"],
                "products": ["n1"],
                "label": None,
                "display_order": 0,
                "relation_kind": "optimization",
                "conditions_status": "not_reported",
                "conditions": [],
                "evidence": ["e0"],
            }
        },
        "evidence": {
            "e0": {
                "kind": "image_region",
                "source_image_blob_ref": image,
                "bbox": [0, 0, 20, 20],
                "text": None,
            }
        },
    }
    operations = [
        {"op": "add", "path": f"/route/{section}/{key}", "value": value}
        for section, items in first_route.items()
        for key, value in items.items()
    ]
    inner = Scripted(
        [
            patch(*operations),
            action("request_structure_review"),
            ("route_review", {"verdict": "pass", "issues": [], "coverage": ["s0"]}),
        ]
    )

    class Model:
        async def chat(self, req: ChatRequest, *, task: str = "default") -> ChatResponse:
            if task != "default":
                return await inner.chat(req, task=task)
            last = req.messages[-1]
            if last.role == "tool" and last.name == "prepare_route_extraction":
                data = json.loads(last.text())["data"]
                return ChatResponse(
                    tool_calls=[
                        ToolCall(
                            id="extract",
                            name="single_route_extract",
                            arguments={"target_ref": data["file_id"], "inputs": {"file_id": data["file_id"]}},
                        )
                    ]
                )
            if last.role == "tool" and last.name == "single_route_extract":
                assert json.loads(last.text())["ok"]
                return ChatResponse(
                    tool_calls=[
                        ToolCall(
                            id="submit",
                            name="submit_answer",
                            arguments={
                                "answer": "synthetic extraction completed",
                                "citations": [],
                                "warnings": [],
                            },
                        )
                    ]
                )
            return ChatResponse(
                tool_calls=[
                    ToolCall(
                        id="prepare",
                        name="prepare_route_extraction",
                        arguments={
                            "block_ref": "blk:0:7",
                            "classification_id": "synthetic",
                            "request_id": "agent-integration",
                        },
                    )
                ]
            )

    original_models = bundle.models

    async def close_model() -> None:
        await original_models.aclose()

    model = Model()
    model.aclose = close_model
    sv.model_override = model
    bundle.models = model
    runner = await sv.runner()
    result = await runner.run(
        "route_extractor",
        "Extract the assigned synthetic figure",
        scope_id="doc",
        session_id=file.session_id,
        task_id=file.writer_task_id,
    )
    assert result.stop_reason == "answered"
    assert not inner.responses
    async with sv.db.session("default") as sql:
        task = await sql.get(AgentTaskRow, file.writer_task_id)
        assert task.status == "completed" and task.result_object_id
        artifacts = list(
            (
                await sql.scalars(
                    select(ArtifactRow).where(ArtifactRow.artifact_type == "single_route_extraction")
                )
            ).all()
        )
    assert len(artifacts) == 1 and artifacts[0].payload["status"] == "structure_completed"
    path = (
        tmp_path
        / "documents"
        / "default"
        / "doc"
        / "figure_results"
        / "page-1-region-7"
        / artifacts[0].id
        / "route_result.json"
    )
    saved = json.loads(await asyncio.to_thread(path.read_bytes))
    assert saved["result"] == artifacts[0].payload


async def test_gateway_schema_error_returns_to_parser_without_formal_count(env: Any) -> None:
    from drugpaper.gateway.base import SchemaViolation

    _, ctx, loaded, receipt, _, _ = env
    script = Scripted([action("report_blocked")])

    class Model:
        first = True

        async def chat(self, req: ChatRequest, *, task: str = "default") -> ChatResponse:
            if self.first:
                self.first = False
                raise SchemaViolation("not an Action", ["invalid action envelope"])
            assert "model_schema_errors" in req.messages[-1].text()
            return await script.chat(req, task=task)

    ctx.model = Model()
    result = await invoke_entry(loaded, "scripts/main.py:run", {"file_id": receipt["file_id"]}, ctx)
    assert result.artifacts[0].payload["structure_reviews"] == 0
    assert result.artifacts[0].payload["format_checks"] == 0
    assert not script.responses


async def test_explorer_summary_is_not_accepted_as_original_paper_evidence(env: Any) -> None:
    import hashlib

    _, ctx, *_ = env
    data = {"findings": [], "conclusion": "model-generated summary", "gaps": []}
    ref = hashlib.sha256(json.dumps(data, ensure_ascii=False).encode()).hexdigest()

    async def explore(**kwargs: Any) -> Any:
        return data

    ctx.tools.allowed |= {"explore_document"}
    ctx.tools.impls["explore_document"] = explore
    result = await execute(
        env,
        [
            action("tool", name="explore_document", arguments={"query": "gap"}),
            patch(
                {
                    "op": "add",
                    "path": "/route/evidence/generated",
                    "value": {
                        "kind": "text",
                        "source_ref": ref,
                        "source_payload_sha256": ref,
                        "source_pointer": "/conclusion",
                        "text": "model-generated summary",
                    },
                },
                {"op": "add", "path": "/route/nodes/n0/evidence/-", "value": "generated"},
            ),
            action("request_structure_review"),
            action("report_blocked"),
        ],
    )
    assert result.artifacts[0].payload["structure_reviews"] == 0


async def test_multi_route_skill_keeps_disconnected_routes(env: Any) -> None:
    _, ctx, _, _, _, initial = env

    async def classification(**kwargs: Any) -> Any:
        return {
            "is_current": True,
            "review_required": False,
            "output": {"decision": "classified", "primary_category": "Synthetic_Scheme_Multi"},
            "source": {
                "layout_blob_ref": "layout",
                "source_image_blob_ref": initial["source"]["source_image_blob_ref"],
            },
        }

    ctx.tools.impls["inspect_figure_classification"] = classification
    step = {**initial["route"]["steps"]["s0"], "reactants": ["n2"], "products": ["n3"], "display_order": 1}
    result = await execute(
        env,
        [
            patch(
                {"op": "add", "path": "/route/nodes/n2", "value": node("independent C")},
                {"op": "add", "path": "/route/nodes/n3", "value": node("independent D")},
                {"op": "add", "path": "/route/steps/s1", "value": step},
            ),
            action("request_structure_review"),
            (
                "route_review",
                {"verdict": "pass", "issues": [], "coverage": ["n0", "n1", "n2", "n3", "s0", "s1"]},
            ),
        ],
    )
    payload = result.artifacts[0].payload
    assert payload["status"] == "structure_completed"
    assert len(payload["route"]["nodes"]) == 4 and len(payload["route"]["steps"]) == 2
    assert payload["route"]["steps"]["s1"]["reactants"] == ["n2"]


async def test_target_binding_rejected_before_any_tool_or_model(env: Any) -> None:
    _, ctx, _, receipt, calls, _ = env
    ctx.target_ref = "blk:9:7"
    with pytest.raises(ValueError, match="TARGET_FILE_MISMATCH"):
        await execute(env, [])
    assert calls == [] and ctx.model.requests == []
    assert ctx.target_ref != receipt["file_id"]


def test_review_consistency_noops_reversals_and_explicit_retraction() -> None:
    from drugpaper.documents.route_extraction.review_consistency import consistency_errors, evidence_binding

    doc = {
        "route": {
            "nodes": {"arbitrary": {"references": ["original", "new"]}},
            "evidence": {
                "old": {
                    "kind": "image_region",
                    "source_image_blob_ref": "same-image",
                    "bbox": [1, 2, 3, 4],
                    "text": "old",
                },
                "new": {
                    "kind": "image_region",
                    "source_image_blob_ref": "same-image",
                    "bbox": [5, 6, 7, 8],
                    "text": "new",
                },
            },
        }
    }
    pointer = "/route/nodes/arbitrary/references"
    first = review_issue(pointer, ["original"], expected_value=["original", "new"], evidence=["old"])
    prior = {
        "kind": "structure_review",
        "round": 1,
        "result": {"verdict": "revise", "issues": [first]},
        "evidence_bindings": {"old": evidence_binding(doc["route"]["evidence"]["old"])},
    }
    noop = {
        "verdict": "revise",
        "issues": [review_issue(pointer, ["original", "new"], expected_value=["original", "new"])],
    }
    assert any("NO_OP_REVIEW" in e for e in consistency_errors(doc, noop, [prior]))
    reverse = {
        "verdict": "revise",
        "issues": [review_issue(pointer, ["original", "new"], expected_value=["original"])],
    }
    assert any("CONTRADICTORY_REVIEW" in e for e in consistency_errors(doc, reverse, [prior]))
    reverse["retractions"] = [
        {
            "review_round": 1,
            "issue_id": "i1",
            "reason": "new region disproves old mapping",
            "evidence": ["old"],
        }
    ]
    assert any("RETRACTION_REQUIRES_NEW_EVIDENCE" in e for e in consistency_errors(doc, reverse, [prior]))
    reverse["retractions"][0]["evidence"] = ["new"]
    assert consistency_errors(doc, reverse, [prior]) == []
    # An issue at a child pointer cannot evade the earlier requirement at the parent.
    child = {
        "verdict": "revise",
        "issues": [review_issue(pointer + "/1", "new", expected_value="contradiction")],
    }
    assert any("CONTRADICTORY_REVIEW" in e for e in consistency_errors(doc, child, [prior]))
    doc["route"]["nodes"]["arbitrary"]["references"] = ["original"]
    assert any(
        "UNRESOLVED_REQUIREMENT" in e
        for e in consistency_errors(doc, {"verdict": "pass", "issues": []}, [prior])
    )


async def test_invalid_noop_review_does_not_spend_formal_round(env: Any) -> None:
    result = await execute(
        env,
        [
            action("request_structure_review"),
            (
                "route_review",
                {
                    "verdict": "revise",
                    "issues": [review_issue("/route/nodes/n0/references", ["A"], expected_value=["A"])],
                    "coverage": ["s0"],
                },
            ),
            action("request_structure_review"),
            ("route_review", {"verdict": "pass", "issues": [], "coverage": ["s0"]}),
        ],
    )
    p = result.artifacts[0].payload
    assert p["status"] == "structure_completed" and p["structure_reviews"] == 1
    assert "NO_OP_REVIEW" in str(p["reports"][0]["errors"])


async def test_reversed_review_is_invalid_and_does_not_spend_round(env: Any) -> None:
    pointer = "/route/nodes/n0/references"
    result = await execute(
        env,
        [
            action("request_structure_review"),
            (
                "route_review",
                {
                    "verdict": "revise",
                    "issues": [review_issue(pointer, ["A"], expected_value=["A", "extra"])],
                    "coverage": ["n0"],
                },
            ),
            patch({"op": "add", "path": pointer + "/-", "value": "extra"}),
            issue_response(),
            action("request_structure_review"),
            (
                "route_review",
                {
                    "verdict": "revise",
                    "issues": [review_issue(pointer, ["A", "extra"], expected_value=["A"])],
                    "coverage": ["n0"],
                },
            ),
            action("request_structure_review"),
            ("route_review", {"verdict": "pass", "issues": [], "coverage": ["n0", "s0"]}),
        ],
    )
    payload = result.artifacts[0].payload
    assert payload["status"] == "structure_completed" and payload["structure_reviews"] == 2
    invalid = next(r for r in payload["reports"] if r["kind"] == "invalid_structure_review")
    assert "CONTRADICTORY_REVIEW" in str(invalid["errors"])
    requests = [r for task, r in env[1].model.requests if task == "route_review"]
    ledger = json.loads(requests[-1].messages[-1].content[0].text)["prior_review_requirements"]
    assert ledger[0]["expected_value"] == ["A", "extra"] and ledger[0]["key"] == "1:i1"


@pytest.mark.parametrize("count", [1, 6])
def test_hydration_context_projection_keeps_all_topologies_and_authority(count: int) -> None:
    from drugpaper.documents.route_extraction.context_projection import project_route_context

    document: dict[str, Any] = {
        "route": {"nodes": {}, "steps": {}},
        "hydration": {"nodes": {}, "members": {}},
        "molecule_catalog": {"molecules": []},
    }
    for i in range(count):
        key = f"component_{i}"
        document["route"]["nodes"][key] = {
            "groups": [{"variant_id": key, "source_row": {"big": "x" * 12000}}]
        }
        document["hydration"]["members"][key] = {
            "node_id": key,
            "status": "pending",
            "candidates": ["x" * 12000],
        }
    if count == 1:
        document["route"]["steps"]["single"] = {"reactants": ["component_0"], "products": ["component_0"]}
    else:
        document["route"]["steps"].update(
            {
                "fork": {"reactants": ["component_0"], "products": ["component_1", "component_2"]},
                "merge": {"reactants": ["component_1", "component_2"], "products": ["component_3"]},
                "cycle": {"reactants": ["component_3"], "products": ["component_0"]},
                "separate": {"reactants": ["component_4"], "products": ["component_5"]},
            }
        )
    material = {
        "phase": "hydration",
        "document": document,
        "tool_materials": [
            {"tool": "prepare_molecule_graph", "result_ref": "real-ref", "data": {"atoms": "x" * 90000}}
        ],
        "feedback": {},
    }
    before = copy.deepcopy(material)
    view = project_route_context(material)
    assert material == before and len(json.dumps(view, ensure_ascii=False)) < 85000
    assert set(view["document"]["route"]["nodes"]) == set(document["route"]["nodes"])
    assert view["document"]["route"]["steps"] == document["route"]["steps"]
    assert len(view["context_projection"]["node_work_queue"]) == count
    assert view["tool_materials"][0]["result_ref"] == "real-ref"
    assert view["context_projection"]["omitted_pointers"] or count == 1


def test_focused_projection_preserves_graph_evidence_and_latest_tool_data_under_limit() -> None:
    from drugpaper.documents.route_extraction.context_projection import project_route_context

    graph = {
        "tool": "prepare_molecule_graph",
        "result_ref": "focused-graph",
        "data": {"source_binding": {"node_id": "b"}, "atoms": [7]},
    }
    latest = {"tool": "read_route_material", "result_ref": "latest", "data": {"excerpt": "source"}}
    material = {
        "phase": "hydration",
        "document": {
            "route": {
                "nodes": {"a": {"groups": [{"variant_id": "a1"}]}, "b": {"groups": [{"variant_id": "b1"}]}},
                "steps": {"s": {"reactants": ["a"], "products": ["b"]}},
                "evidence": {"e1": {"text": "source"}},
            },
            "molecule_catalog": {"molecules": []},
            "hydration": {
                "nodes": {},
                "members": {
                    "a1": {"node_id": "a", "status": "resolved", "normalized_structure": "saved"},
                    "b1": {"node_id": "b", "status": "pending"},
                },
            },
        },
        "tool_materials": [
            graph,
            {"tool": "search_document", "result_ref": "old", "data": {"text": "x" * 10000}},
            {"tool": "read_json", "result_ref": "read", "data": {"ok": True}},
            latest,
        ],
        "feedback": {"tool_result": latest["data"]},
    }
    before = copy.deepcopy(material)
    view = project_route_context(material, compact=True, focus_node_id="b")
    assert material == before
    route = view["document"]["route"]
    assert route["evidence"] == before["document"]["route"]["evidence"]
    assert route["steps"] == before["document"]["route"]["steps"]
    assert route["nodes"]["b"] == before["document"]["route"]["nodes"]["b"]
    assert "groups" not in route["nodes"]["a"]
    assert len(view["context_projection"]["node_work_queue"]) == 2
    assert view["tool_materials"][0] == graph
    assert view["tool_materials"][1]["discovery_only"] and "data" not in view["tool_materials"][1]
    assert view["tool_materials"][-1] == latest
    assert view["feedback"] == before["feedback"]


async def test_projection_prioritizes_pending_branch_and_preserves_its_shared_scaffold_graph(
    env: Any,
) -> None:
    _, ctx, loaded, receipt, _, original = env
    document = copy.deepcopy(original)
    structure = {"format": "smiles", "value": "C"}
    document["hydration"] = {
        "nodes": {key: {"raw_structure": structure, "status": "resolved"} for key in ("n0", "n1")},
        "members": {
            "needs-later-review": {"node_id": "n0", "status": "unsupported"},
            "unattempted-member": {"node_id": "n1", "status": "pending"},
        },
        "unresolved": [],
    }
    source = document["source"]["source_image_blob_ref"]
    image = await ctx.blobs.get(source)
    graph_results = []
    for label, binding in (("n1", {"node_id": "n1"}), ("n0", {"node_id": "n0"}), ("unbound", None)):
        ref = await ctx.blobs.put(image + label.encode(), "image/png")
        graph_results.append(
            {
                "tool": "prepare_molecule_graph",
                "result_ref": label + "-report",
                "data": {
                    "source_esmiles_sha256": hashlib.sha256(b"C").hexdigest(),
                    "source_binding": binding,
                    "image": {"blob_ref": ref},
                },
            }
        )
    request = ExtractionInput(file_id=receipt["file_id"])
    controller = await invoke_entry(loaded, "scripts/main.py:Controller", request, ctx)
    controller.document = document
    controller.receipt = receipt
    controller.state = {
        "phase": "hydration",
        "actions": 0,
        "structure_reviews": 1,
        "format_checks": 0,
        "history": [action("tool", name="prepare_molecule_graph", arguments={"node_id": "n0"})[1]],
        "feedback": {"result_ref": "unbound-report"},
        "reports": [],
        "tool_materials": graph_results,
        "image_refs": [result["data"]["image"]["blob_ref"] for result in graph_results],
    }
    messages = await controller.visual_messages()
    parts = messages[-1].content
    projection = json.loads(parts[0].text)
    assert projection["context_projection"]["focus_node_id"] == "n1"
    assert projection["tool_materials"][0]["data"]["source_binding"]["node_id"] == "n1"
    assert {
        part.text
        for message in messages[1:]
        for part in message.content
        if part.type == "text" and part.text.startswith("image_blob_ref=")
    } == {
        f"image_blob_ref={ref}"
        for ref in (
            source,
            graph_results[0]["data"]["image"]["blob_ref"],
            graph_results[2]["data"]["image"]["blob_ref"],
        )
    }
    assert set(projection["document"]["route"]["nodes"]) == {"n1"}
    assert set(projection["document"]["hydration"]["members"]) == {"unattempted-member"}
    assert set(json.loads(messages[1].content[0].text)["nodes"]) == {"n0", "n1"}
    controller.state["actions"] += 1
    later = await controller.visual_messages()
    assert later[:2] == messages[:2]
    assert later[-1] != messages[-1]


async def test_unenumerated_approved_generic_does_not_force_partial_delivery(env: Any) -> None:
    result = await execute(
        env,
        [
            patch(
                {"op": "replace", "path": "/route/nodes/n0/kind", "value": "generic"},
                {
                    "op": "add",
                    "path": "/route/nodes/n0/variable_definitions",
                    "value": {
                        "raw_text": "R = Cl or Br",
                        "domains": {"R": [{"kind": "text", "text": "Cl"}, {"kind": "text", "text": "Br"}]},
                        "member_mapping_status": "not_required",
                        "evidence": ["e0"],
                    },
                },
            ),
            action("request_structure_review"),
            ("route_review", {"verdict": "pass", "issues": [], "coverage": ["n0", "n1", "s0"]}),
        ],
        mode="with_hydration",
        format_check_limit=3,
    )
    payload = result.artifacts[0].payload
    assert payload["status"] == "completed" and payload["format_checks"] == 1
    assert payload["route"]["nodes"]["n0"].get("groups", []) == []
    assert payload["route"]["nodes"]["n0"]["variable_definitions"]["member_mapping_status"] == "not_required"


async def test_identical_failed_action_stops_explicitly_without_spending_review_rounds(env: Any) -> None:
    _, ctx, *_ = env

    async def fail(**kwargs: Any) -> Any:
        raise ValueError("REQUEST_OR_REPORT_REQUIRED: provide request={}")

    ctx.tools.allowed |= {"search_layout"}
    ctx.tools.impls["search_layout"] = fail
    result = await execute(
        env,
        [action("tool", name="search_layout", arguments={"query": "same"}) for _ in range(3)],
    )
    payload = result.artifacts[0].payload
    assert payload["status"] == "needs_review" and payload["structure_reviews"] == 0
    assert "REPEATED_ACTION_FAILURE" in payload["feedback"]["blocked"]
    assert "request={}" in payload["feedback"]["action_error"]


def test_assembly_missing_request_explains_bound_call_contract() -> None:
    from drugpaper.documents.route_extraction.tools import AssemblyToolInput

    with pytest.raises(ValueError, match="provide request=\\{\\}"):
        AssemblyToolInput(file_id="file", node_id="node")
    assert AssemblyToolInput(file_id="file", node_id="node", request={}).request == {}
