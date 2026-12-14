"""Real pinned chemistry engine, registry replay, persistence and explicit failure."""

from __future__ import annotations

import hashlib
import importlib.metadata
import json
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select

from drugpaper.capabilities.toolset import SkillTool
from drugpaper.gateway.base import ToolCall
from drugpaper.persistence.db import Database
from drugpaper.persistence.models import ArtifactRow, RunRow
from drugpaper.skills.execution import invoke_entry
from drugpaper.skills.loader import load_package
from drugpaper.skills.protocol import SkillBudget, SkillContext, ToolCaller
from drugpaper.skills.registry import ReplayModel, SkillRegistry
from drugpaper.skills.runtime import SkillRuntime
from drugpaper.storage.memory import MemoryBlobStore
from drugpaper.tools.protocol import ToolContext
from drugpaper.tools.registry import ToolRegistry

ROOT = Path(__file__).resolve().parents[2]
PACKAGE = ROOT / "skills" / "molecule_assemble"
SCAFFOLD = "*c1ccccc1<sep><a>0:R[1]</a>"


def require_engine() -> None:
    try:
        importlib.metadata.distribution("molparser")
    except importlib.metadata.PackageNotFoundError:
        pytest.skip("Optional chemistry engine: uv sync --extra molecule-assembly")


def context(blobs: MemoryBlobStore | None = None) -> SkillContext:
    return SkillContext(
        "default",
        None,
        "assembly-target",
        "parent-run",
        "assembly-trace",
        ReplayModel({}),
        ToolCaller(frozenset()),
        blobs or MemoryBlobStore(),
        SkillBudget(0, 60),
    )


async def run(inputs: dict[str, Any]) -> Any:
    require_engine()
    loaded = load_package(PACKAGE, scope="system")
    assert loaded.ok, loaded.errors
    return await invoke_entry(loaded, "scripts/main.py:run", inputs, context())


async def test_real_member_variants_ports_and_source_provenance() -> None:
    result = await run(
        {
            "scaffold_esmiles": SCAFFOLD,
            "members": [
                {"member_id": "Me", "definitions": {"R1": "Me"}},
                {"member_id": "oxygen", "definitions": {"R[1]": {"fragment_id": "f"}}},
                {"member_id": "port", "definitions": {"R1": {"fragment_id": "g"}}},
                {"member_id": "pending", "definitions": {"R1": {"fragment_id": "h"}}},
            ],
            "fragments": {
                "f": {"smiles": "CCO", "attachment_atom": 2, "evidence_refs": ["source:oxygen"]},
                "g": {"smiles": "*CCO"},
                "h": {"smiles": "CCO"},
            },
        }
    )
    artifact = result.artifacts[0]
    assert artifact.status == result.quality.status == "needs_review"
    payload = artifact.payload
    members = {m["member_id"]: m for m in payload["members"]}
    assert members["Me"]["candidates"][0]["smiles"] == "Cc1ccccc1"
    assert members["oxygen"]["candidates"][0]["smiles"] == "CCOc1ccccc1"
    assert members["port"]["candidates"][0]["smiles"] == "OCCc1ccccc1"
    assert members["oxygen"]["evidence_refs"] == ["source:oxygen"]
    assert members["pending"]["status"] == "needs_input"
    assert members["pending"]["diagnostics"][0]["code"] == "ATTACHMENT_REQUIRED"
    assert payload["engine"]["commit"] == "380367c87d8b5fbbaed492cc8cab0c605908aa6b"
    assert payload["chemistry_verified"] is False


async def test_regioisomers_residuals_and_explicit_member_identity() -> None:
    result = await run(
        {
            "scaffold_esmiles": "Cc1ccccc1<sep><r>0:R</r>",
            "members": [
                {"member_id": "regio", "definitions": {"R": "Cl"}},
                {"member_id": "unknown", "definitions": {}},
            ],
        }
    )
    members = result.artifacts[0].payload["members"]
    regio = members[0]
    assert regio["status"] == "ambiguous"
    assert {c["smiles"] for c in regio["candidates"]} == {
        "Cc1ccc(Cl)cc1",
        "Cc1cccc(Cl)c1",
        "Cc1ccccc1Cl",
    }
    assert members[1]["status"] == "needs_input"
    assert members[1]["candidates"][0]["smiles"] is None
    assert "<r>" in members[1]["candidates"][0]["esmiles"]

    same = await run(
        {
            "scaffold_esmiles": SCAFFOLD,
            "members": [
                {"member_id": "one", "definitions": {"R1": ["Me", "CH3"]}},
                {"member_id": "two", "definitions": {"R1": "Me"}},
            ],
        }
    )
    assert [m["status"] for m in same.artifacts[0].payload["members"]] == ["resolved", "resolved"]
    assert same.artifacts[0].payload["candidate_count"] == 2

    absent = await run(
        {
            "scaffold_esmiles": "CC",
            "members": [{"member_id": "unused", "definitions": {"R1": "Me"}}],
        }
    )
    assert absent.artifacts[0].payload["members"][0]["status"] == "needs_input"
    assert absent.artifacts[0].payload["members"][0]["diagnostics"][0]["code"] == "DEFINITION_NOT_IN_SCAFFOLD"


async def test_repeats_internal_placeholders_and_unsupported_definitions() -> None:
    repeat = await run(
        {
            "scaffold_esmiles": "COCCOC<sep><g>[1:0]:[3:4]:|Sg:n|</g>",
            "members": [{"member_id": "three", "definitions": {"n": 3}}],
        }
    )
    assert repeat.artifacts[0].payload["status"] == "resolved"
    assert repeat.artifacts[0].payload["members"][0]["candidates"][0]["smiles"] == "COCCOCCOCCOC"

    unsupported = await run(
        {
            "scaffold_esmiles": SCAFFOLD,
            "members": [
                {"member_id": "bad", "definitions": {"R1": "UnknownGroupName"}},
                {"member_id": "multiport", "definitions": {"R1": {"fragment_id": "bridge"}}},
            ],
            "fragments": {"bridge": {"smiles": "*CC*"}},
        }
    )
    assert all(m["status"] == "unsupported" for m in unsupported.artifacts[0].payload["members"])
    assert unsupported.artifacts[0].status == "needs_review"

    internal = await run(
        {
            "scaffold_esmiles": "C1C*CCC1<sep><a>2:Y</a>",
            "members": [{"member_id": "N", "definitions": {"Y": "N"}}],
        }
    )
    assert internal.artifacts[0].payload["members"][0]["status"] != "resolved"


async def test_resource_limits_and_failed_branches_are_explicit() -> None:
    with pytest.raises(ValueError, match="ASSEMBLY_FAILED"):
        await run(
            {
                "scaffold_esmiles": SCAFFOLD,
                "members": [{"member_id": "overflow", "definitions": {"R1": ["Me", "Et"]}}],
                "max_outputs_per_member": 1,
            }
        )
    with pytest.raises(RuntimeError, match="TOTAL_OUTPUT_LIMIT"):
        await run(
            {
                "scaffold_esmiles": SCAFFOLD,
                "members": [
                    {"member_id": "a", "definitions": {"R1": "Me"}},
                    {"member_id": "b", "definitions": {"R1": "Cl"}},
                ],
                "max_total_outputs": 1,
            }
        )
    # Fluorine as a fully bonded anchor cannot accept the benzene bond. The
    # valid methyl alternative must not be silently returned as full success.
    failed_branch = await run(
        {
            "scaffold_esmiles": SCAFFOLD,
            "members": [
                {"member_id": "mixed", "definitions": {"R1": ["Me", "FC"]}},
                {"member_id": "ok", "definitions": {"R1": "Me"}},
            ],
        }
    )
    mixed = failed_branch.artifacts[0].payload["members"][0]
    assert mixed["status"] == "failed"
    assert mixed["diagnostics"]
    assert failed_branch.artifacts[0].status == "needs_review"


async def test_registry_replay_tool_permissions_schema_persistence_and_engine_failure(tmp_path: Path) -> None:
    require_engine()
    db = Database(f"sqlite:///{tmp_path / 'assembly.db'}")
    await db.create_all()
    try:
        registry = SkillRegistry(db, snapshot_root=tmp_path / "snapshots")
        row = await registry.register(PACKAGE, scope="system")
        assert row.status == "active", row.test_report
        assert row.test_report == {
            "ok": True,
            "cases": [{"name": "adapted", "ok": True}, {"name": "methyl", "ok": True}],
        }
        loaded = await registry.resolve("molecule_assemble", "default")
        runtime = SkillRuntime(registry, db)
        blobs = MemoryBlobStore()

        async def factory(ctx: ToolContext, target: str) -> SkillContext:
            value = context(blobs)
            value.target_ref = target
            return value

        tools = ToolRegistry([SkillTool(loaded, runtime, factory)])
        ctx = ToolContext(run_id="assembly-parent", trace_id="assembly-trace")

        async def invoke(inputs: dict[str, Any], allowed: set[str] | None = None) -> Any:
            return await tools.invoke(
                ctx,
                ToolCall(
                    id="assembly",
                    name="molecule_assemble",
                    arguments={
                        "target_ref": "assembly-target",
                        "inputs": inputs,
                    },
                ),
                allowed={"molecule_assemble"} if allowed is None else allowed,
            )

        good = {"scaffold_esmiles": SCAFFOLD, "members": [{"member_id": "one", "definitions": {"R1": "Me"}}]}
        denied = await invoke(good, set())
        assert not denied.ok
        success = await invoke(good)
        assert success.ok, success.error
        artifact = success.data["artifacts"][0]
        assert success.refs == [artifact["artifact_id"]]
        assert artifact["status"] == "completed"
        async with db.session("default") as s:
            saved = await s.get(ArtifactRow, artifact["artifact_id"])
            assert saved.payload["members"][0]["candidates"][0]["smiles"] == "Cc1ccccc1"
        wrong = await invoke({**good, "members": [{"member_id": "one", "definitions": {"n": True}}]})
        assert not wrong.ok
        assert "Schema" in wrong.error
        duplicate = await invoke({**good, "members": good["members"] * 2})
        assert not duplicate.ok
        alias = await invoke(
            {**good, "members": [{"member_id": "one", "definitions": {"R1": "Me", "R[1]": "Et"}}]}
        )
        assert not alias.ok
        invalid = await invoke({**good, "scaffold_esmiles": "not a structure"})
        assert not invalid.ok
        assert "INVALID_SMILES" in invalid.error
        limited = await invoke(
            {
                **good,
                "members": [{"member_id": "one", "definitions": {"R1": ["Me", "Et"]}}],
                "max_outputs_per_member": 1,
            }
        )
        assert not limited.ok
        assert "report_blob_ref=" in limited.error
        report_ref = limited.error.split("report_blob_ref=")[-1]
        report = json.loads(await blobs.get(report_ref))
        assert report["status"] == "failed"
        assert hashlib.sha256(await blobs.get(report_ref)).hexdigest() == report_ref
        async with db.session("default") as s:
            failed_runs = (await s.execute(select(RunRow).where(RunRow.status == "failed"))).scalars().all()
            assert failed_runs
    finally:
        await db.dispose()


async def test_worker_timeout_and_cancel_kill_child(monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio
    from unittest.mock import AsyncMock, Mock

    loaded = load_package(PACKAGE, scope="system")
    # Import the exact versioned entry without launching a chemistry process.
    with pytest.raises(ValueError):
        await invoke_entry(loaded, "scripts/main.py:run", {}, context())
    namespace = f"drugpaper_skill_{loaded.content_hash}"
    import importlib

    module = importlib.import_module(namespace + ".scripts.main")
    request = module.AssemblyInput.model_validate({"scaffold_esmiles": "CC", "members": [{"member_id": "x"}]})
    child = Mock(
        returncode=None, kill=Mock(), wait=AsyncMock(), communicate=AsyncMock(side_effect=TimeoutError)
    )
    monkeypatch.setattr(module.asyncio, "create_subprocess_exec", AsyncMock(return_value=child))
    with pytest.raises(TimeoutError, match="ASSEMBLY_TIMEOUT"):
        await module.execute_worker(request)
    child.kill.assert_called_once()
    child.wait.assert_awaited_once()
    child.reset_mock()
    child.communicate = AsyncMock(side_effect=asyncio.CancelledError)
    with pytest.raises(asyncio.CancelledError):
        await module.execute_worker(request)
    child.kill.assert_called_once()
    child.wait.assert_awaited_once()


async def test_dependency_failure_and_commit_mismatch_are_explicit(monkeypatch: pytest.MonkeyPatch) -> None:
    import importlib
    from unittest.mock import Mock

    loaded = load_package(PACKAGE, scope="system")
    with pytest.raises(ValueError):
        await invoke_entry(loaded, "scripts/main.py:run", {}, context())
    worker = importlib.import_module(f"drugpaper_skill_{loaded.content_hash}.scripts.worker")

    def missing(name: str) -> Any:
        raise importlib.metadata.PackageNotFoundError(name)

    monkeypatch.setattr(worker.importlib.metadata, "distribution", missing)
    with pytest.raises(RuntimeError, match="ASSEMBLY_DEPENDENCY_MISSING"):
        worker.engine()
    wrong = Mock(read_text=Mock(return_value='{"vcs_info":{"commit_id":"wrong"}}'))
    monkeypatch.setattr(worker.importlib.metadata, "distribution", lambda name: wrong)
    with pytest.raises(RuntimeError, match="ENGINE_VERSION_MISMATCH"):
        worker.engine()


async def test_unknown_annotations_and_huge_repeats_do_not_become_success() -> None:
    with pytest.raises(RuntimeError, match="UNSUPPORTED_ANNOTATION"):
        await run({"scaffold_esmiles": "CC<sep><unknown>0:R</unknown>", "members": [{"member_id": "x"}]})
    with pytest.raises(ValueError, match="ASSEMBLY_FAILED"):
        await run({"scaffold_esmiles": "CC<sep>|Sg:100000000|", "members": [{"member_id": "x"}]})


async def test_standard_agent_api_loads_skill_and_persists_real_assembly(tmp_path: Path) -> None:
    require_engine()
    import httpx

    from drugpaper.api.app import create_app
    from drugpaper.config.settings import Settings
    from drugpaper.gateway.base import ChatRequest, ChatResponse
    from drugpaper.services import Services

    class Model:
        calls = 0

        async def chat(self, req: ChatRequest, *, task: str = "default") -> ChatResponse:
            self.calls += 1
            if self.calls == 1:
                assert "load_capability" in {t.name for t in req.tools}
                call = ToolCall(id="load", name="load_capability", arguments={"name": "molecule_assemble"})
            elif self.calls == 2:
                assert "molecule_assemble" in {t.name for t in req.tools}
                call = ToolCall(
                    id="assemble",
                    name="molecule_assemble",
                    arguments={
                        "target_ref": "api-assembly",
                        "inputs": {
                            "scaffold_esmiles": SCAFFOLD,
                            "members": [{"member_id": "api", "definitions": {"R1": "Me"}}],
                        },
                    },
                )
            else:
                call = ToolCall(
                    id="answer",
                    name="submit_answer",
                    arguments={
                        "answer": "Assembly saved",
                        "citations": [],
                        "warnings": [],
                    },
                )
            return ChatResponse(tool_calls=[call], model="test")

    services = Services.from_settings(
        Settings(
            database_url=f"sqlite:///{tmp_path / 'api.db'}",
            blob_root=tmp_path / "blobs",
            runs_dir=tmp_path / "runs",
            skills_root=ROOT / "skills",
            skills_watch_enabled=False,
            s3_endpoint_url="",
            redis_url="",
            trace_jsonl=False,
            models_config_path=ROOT / "config/models.yaml",
        )
    )
    await services.db.create_all()
    try:
        runner = await services.runner()
        model = Model()
        runner.model = model
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=create_app(services)), base_url="http://test"
        ) as client:
            response = await client.post(
                "/api/v1/agents/assistant/runs", json={"input": "Assemble a molecule"}
            )
        assert response.status_code == 200, response.text
        assert response.json()["stop_reason"] == "answered", response.text
        assert model.calls == 3
        async with services.db.session("default") as s:
            row = (
                (await s.execute(select(ArtifactRow).where(ArtifactRow.artifact_type == "molecule_assembly")))
                .scalars()
                .one()
            )
            assert row.status == "completed"
            assert row.payload["members"][0]["candidates"][0]["smiles"] == "Cc1ccccc1"
    finally:
        await services.aclose()


def adaptation_request() -> dict[str, Any]:
    """A non-aromatic, non-paper-specific scaffold and arbitrary locant names."""
    source = "CC*<sep><a>1:R</a><a>2:Y</a>"
    return {
        "scaffold_esmiles": source,
        "members": [
            {"member_id": "demo", "definitions": {"R": "Cl", "Y": "SH"}, "positions": {"branch": "beta"}}
        ],
        "adaptation": {
            "source_esmiles_sha256": hashlib.sha256(source.encode()).hexdigest(),
            "base_smiles": "[CH3:10][CH2:20][OH:30]",
            "reason": "Reviewed chain connectivity and atom-type variable",
            "evidence_refs": ["test:reviewed-chain"],
            "position_map": {"beta": 20},
            "operations": [
                {"kind": "replace_atom", "target": {"atom_map": 30}, "definition": "Y"},
                {"kind": "attach", "target": {"position_key": "branch"}, "fragment": {"definition": "R"}},
            ],
        },
    }


async def test_adaptation_works_on_other_topologies_and_preserves_audit() -> None:
    request = adaptation_request()
    result = await run(request)
    payload = result.artifacts[0].payload
    member = payload["members"][0]
    assert payload["schema_version"] == "2.0"
    for key in ("source_esmiles_sha256", "base_smiles", "reason", "evidence_refs", "position_map"):
        assert payload["adaptation"][key] == request["adaptation"][key]
    assert member["status"] == "resolved"
    assert member["candidates"][0]["smiles"] == "CC(S)Cl"
    assert [x["target_atom_map"] for x in member["candidates"][0]["operations"]] == [30, 20]
    assert member["positions"] == {"branch": "beta"}
    assert payload["scaffold_esmiles"] == request["scaffold_esmiles"]
    assert "test:reviewed-chain" in member["evidence_refs"]
    # An explicit evidence-bound plan can also normalize syntactically invalid
    # recognition output; it never changes that source in place.
    request["scaffold_esmiles"] = "unparseable recognition output"
    request["adaptation"]["source_esmiles_sha256"] = hashlib.sha256(
        request["scaffold_esmiles"].encode()
    ).hexdigest()
    repaired = await run(request)
    assert repaired.artifacts[0].payload["members"][0]["status"] == "resolved"

    # A five-membered aromatic topology with different variable names/maps.
    source = "c1cc[nH]c1<sep><a>0:T</a>"
    aromatic = await run(
        {
            "scaffold_esmiles": source,
            "members": [{"member_id": "heterocycle", "definitions": {"T": "N"}}],
            "adaptation": {
                "source_esmiles_sha256": hashlib.sha256(source.encode()).hexdigest(),
                "base_smiles": "[cH:1]1[cH:2][cH:3][cH:4][nH:5]1",
                "reason": "Reviewed aromatic atom variable",
                "evidence_refs": ["test:heterocycle"],
                "operations": [{"kind": "replace_atom", "target": {"atom_map": 2}, "definition": "T"}],
            },
        }
    )
    from rdkit import Chem

    expected = Chem.MolToSmiles(Chem.MolFromSmiles("c1c[nH]cn1"))
    assert aromatic.artifacts[0].payload["members"][0]["candidates"][0]["smiles"] == expected


async def test_adaptation_template_and_condensed_chemistry() -> None:
    source = "C<sep><a>0:R</a>"
    request = {
        "scaffold_esmiles": source,
        "adaptation": {
            "source_esmiles_sha256": hashlib.sha256(source.encode()).hexdigest(),
            "base_smiles": "[CH4:99]",
            "reason": "One reviewed connection site",
            "evidence_refs": ["test:site"],
            "operations": [{"kind": "attach", "target": {"atom_map": 99}, "fragment": {"definition": "R"}}],
        },
        "members": [
            {"member_id": "carbonyl", "definitions": {"R": "COMe"}},
            {"member_id": "sulfone", "definitions": {"R": "SO₂NHMe"}},
            {"member_id": "sulfoximine", "definitions": {"R": "SO(NH)Et"}},
            {"member_id": "N-substituted", "definitions": {"R": "SO(NMe)Me"}},
        ],
    }
    result = await run(request)
    members = result.artifacts[0].payload["members"]
    assert all(m["status"] == "resolved" for m in members)
    assert [m["candidates"][0]["smiles"] for m in members] == [
        "CC(C)=O",
        "CNS(C)(=O)=O",
        "CCS(C)(=N)=O",
        "CN=S(C)(C)=O",
    ]
    request["adaptation"]["operations"][0]["fragment"] = {"template": "*{link}C({left}){right}"}
    request["members"] = [{"member_id": "template", "definitions": {"link": "S", "left": "H", "right": "F"}}]
    rendered = await run(request)
    assert rendered.artifacts[0].payload["members"][0]["candidates"][0]["smiles"] == "CSCF"


async def test_adaptation_position_choices_missing_fields_and_conflicts() -> None:
    request = adaptation_request()
    request["members"][0]["positions"] = {}
    missing = await run(request)
    member = missing.artifacts[0].payload["members"][0]
    assert member["status"] == "needs_input"
    assert any(d["code"] == "POSITION_REQUIRED" for d in member["diagnostics"])

    request = adaptation_request()
    request["members"][0]["positions"]["unused"] = "beta"
    unused = await run(request)
    assert any(
        d["code"] == "UNUSED_POSITIONS" for d in unused.artifacts[0].payload["members"][0]["diagnostics"]
    )

    request = adaptation_request()
    request["adaptation"]["position_map"] = {"beta": [10, 20]}
    ambiguous = await run(request)
    member = ambiguous.artifacts[0].payload["members"][0]
    assert member["status"] == "ambiguous"
    assert {c["smiles"] for c in member["candidates"]} == {"CC(S)Cl", "SCCCl"}

    # Two attachments to one aromatic hydrogen must fail, not overwrite a bond.
    source = "c1ccccc1<sep><r>0:R</r>"
    request = {
        "scaffold_esmiles": source,
        "members": [{"member_id": "occupied", "definitions": {"R": "Cl"}}],
        "adaptation": {
            "source_esmiles_sha256": hashlib.sha256(source.encode()).hexdigest(),
            "base_smiles": "[cH:1]1ccccc1",
            "reason": "Reviewed site",
            "evidence_refs": ["test:ring"],
            "operations": [{"kind": "attach", "target": {"atom_map": 1}, "fragment": {"definition": "R"}}]
            * 2,
        },
    }
    occupied = await run(request)
    assert occupied.artifacts[0].payload["members"][0]["status"] != "resolved"
    assert any(
        d["code"] == "SITE_OCCUPIED" for d in occupied.artifacts[0].payload["members"][0]["diagnostics"]
    )


async def test_adaptation_rejects_stale_maps_unsafe_templates_and_limits() -> None:
    request = adaptation_request()
    request["adaptation"]["source_esmiles_sha256"] = "0" * 64
    with pytest.raises(RuntimeError, match="STALE_ADAPTATION"):
        await run(request)
    request = adaptation_request()
    request["terminal_policy"] = "hydrogen"
    with pytest.raises(RuntimeError, match="ADAPTATION_POLICY_CONFLICT"):
        await run(request)
    request = adaptation_request()
    request["adaptation"]["base_smiles"] = "[CH3:10][CH2:10][OH:30]"
    with pytest.raises(RuntimeError, match="INVALID_ATOM_MAPS"):
        await run(request)
    request = adaptation_request()
    request["adaptation"]["position_map"] = {"2′": 20, "2'": 10}
    with pytest.raises(RuntimeError, match="AMBIGUOUS_POSITION_MAP"):
        await run(request)
    request = adaptation_request()
    request["adaptation"]["operations"][1]["fragment"] = {"template": "*{R.__class__}"}
    unsafe = await run(request)
    assert any(
        d["code"] == "INVALID_TEMPLATE" for d in unsafe.artifacts[0].payload["members"][0]["diagnostics"]
    )
    request = adaptation_request()
    request["adaptation"]["position_map"] = {"beta": [10, 20]}
    request["members"][0]["definitions"]["R"] = ["Cl", "F"]
    request["max_outputs_per_member"] = 3
    with pytest.raises(ValueError, match="ASSEMBLY_FAILED"):
        await run(request)


async def test_adaptation_retains_hydrogen_constraints_and_collects_diagnostics() -> None:
    request = adaptation_request()
    request["members"][0]["definitions"]["R"] = "H"
    request["members"][0]["positions"] = {}
    hydrogen = await run(request)
    member = hydrogen.artifacts[0].payload["members"][0]
    assert member["status"] == "resolved"
    assert member["candidates"][0]["smiles"] == "CCS"
    assert member["candidates"][0]["operations"][-1]["skipped"] is True

    request = adaptation_request()
    request["members"][0]["definitions"]["R"] = "D"
    isotope = await run(request)
    candidate = isotope.artifacts[0].payload["members"][0]["candidates"][0]
    assert "[2H]" in candidate["smiles"]
    assert candidate["operations"][-1]["skipped"] is False

    request = adaptation_request()
    request["members"][0]["definitions"]["R"] = {"fragment_id": "unanchored"}
    request["fragments"] = {"unanchored": {"smiles": "CCO"}}
    unanchored = await run(request)
    assert unanchored.artifacts[0].payload["members"][0]["status"] == "needs_input"
    assert unanchored.artifacts[0].payload["members"][0]["diagnostics"][0]["code"] == "ATTACHMENT_REQUIRED"

    request = adaptation_request()
    request["members"][0]["definitions"] = {"R": "UnknownGroup"}
    issues = await run(request)
    diagnostics = issues.artifacts[0].payload["members"][0]["diagnostics"]
    assert {"MISSING_DEFINITION", "UNSUPPORTED_DEFINITION"} <= {d["code"] for d in diagnostics}


async def test_source_annotation_migration_and_legacy_positions_are_not_silent() -> None:
    request = adaptation_request()
    request["scaffold_esmiles"] += "<x>[0:1]:Ra</x>"
    request["adaptation"]["source_esmiles_sha256"] = hashlib.sha256(
        request["scaffold_esmiles"].encode()
    ).hexdigest()
    with pytest.raises(RuntimeError, match="ANNOTATION_MIGRATION_REQUIRED"):
        await run(request)
    legacy = await run(
        {
            "scaffold_esmiles": SCAFFOLD,
            "members": [{"member_id": "position", "definitions": {"R1": "Me"}, "positions": {"R1": "2′"}}],
        }
    )
    member = legacy.artifacts[0].payload["members"][0]
    assert member["status"] == "needs_input"
    assert member["positions"] == {"R1": "2′"}
    assert member["diagnostics"][0]["code"] == "ADAPTATION_REQUIRED"


async def test_real_25_member_adaptations_match_independent_structures() -> None:
    data = json.loads((ROOT / "docs/validation/molecule-assembly-figure2-v3-inputs.json").read_text())
    all_results = {}
    for case in data["cases"]:
        result = await run(case["inputs"])
        assert result.artifacts[0].status == "completed"
        payload = result.artifacts[0].payload
        assert (
            payload["adaptation"]["source_esmiles_sha256"]
            == hashlib.sha256(payload["scaffold_esmiles"].encode()).hexdigest()
        )
        for member in payload["members"]:
            assert member["status"] == "resolved"
            assert len(member["candidates"]) == 1
            observed = member["candidates"][0]["smiles"]
            assert observed == case["expected_smiles"][member["member_id"]]
            assert member["candidates"][0]["operations"]
            all_results[member["member_id"]] = observed
    assert len(all_results) == 25
    assert len(set(all_results.values())) == 25


@pytest.mark.parametrize(
    ("formula", "expected"),
    [
        ("OCHF2", "COC(F)F"),
        ("OCHF₂", "COC(F)F"),
        ("OCH2F", "COCF"),
        ("SCH2Br", "CSCBr"),
        ("OCHFCl", "COC(F)Cl"),
    ],
)
async def test_condensed_halomethyl_groups_preserve_attachment_and_valence(
    formula: str, expected: str
) -> None:
    import rdkit.Chem as Chem

    source = "C<sep><a>0:R</a>"
    result = await run(
        {
            "scaffold_esmiles": source,
            "adaptation": {
                "source_esmiles_sha256": hashlib.sha256(source.encode()).hexdigest(),
                "base_smiles": "[CH4:9]",
                "reason": "Test source has one explicit attachment site",
                "evidence_refs": ["test:formula"],
                "operations": [
                    {"kind": "attach", "target": {"atom_map": 9}, "fragment": {"definition": "R"}}
                ],
            },
            "members": [{"member_id": "halo", "definitions": {"R": formula}}],
        }
    )
    member = result.artifacts[0].payload["members"][0]
    assert member["status"] == "resolved", member["diagnostics"]
    assert member["candidates"][0]["smiles"] == Chem.MolToSmiles(Chem.MolFromSmiles(expected))


async def test_invalid_condensed_halomethyl_valence_is_not_guessed() -> None:
    result = await run(
        {
            "scaffold_esmiles": SCAFFOLD,
            "members": [{"member_id": "bad", "definitions": {"R1": "OCH3F"}}],
        }
    )
    member = result.artifacts[0].payload["members"][0]
    assert member["status"] == "unsupported"
    assert any(d["code"] == "UNSUPPORTED_DEFINITION" for d in member["diagnostics"])
    assert not any(c["smiles"] for c in member["candidates"])
