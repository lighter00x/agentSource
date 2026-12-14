"""Skill creator: replay, real tool dispatch, persisted drafts and failures."""

from __future__ import annotations

import copy
import hashlib
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select

from drugpaper.capabilities.index import CapabilityIndex
from drugpaper.capabilities.toolset import SkillTool
from drugpaper.gateway.base import ToolCall
from drugpaper.persistence.db import Database
from drugpaper.persistence.models import ArtifactRow, RunRow
from drugpaper.skills.protocol import SkillBudget, SkillContext, ToolCaller
from drugpaper.skills.registry import ReplayModel, SkillRegistry
from drugpaper.skills.runtime import SkillRuntime
from drugpaper.tools.protocol import ToolContext
from drugpaper.tools.registry import ToolRegistry

PACKAGE = Path(__file__).resolve().parents[2] / "skills/skill_creator"
RESPONSE = json.loads((PACKAGE / "tests/cases/create.response.json").read_text())
INPUTS = {"name": "text_echo", "kind": "python", "request": "创建文本回显技能"}


@pytest.fixture
async def creator(tmp_path: Path) -> AsyncIterator[tuple[Any, ...]]:
    db = Database(f"sqlite:///{tmp_path / 'creator.db'}")
    await db.create_all()
    registry = SkillRegistry(
        db, snapshot_root=tmp_path / "snapshots", known_tools=set(), known_tasks={"default"}
    )
    row = await registry.register(PACKAGE, scope="system")
    assert row.status == "active", row.test_report
    assert row.test_report["ok"]
    skill = await registry.resolve("skill_creator")
    model = ReplayModel(copy.deepcopy(RESPONSE))
    runtime = SkillRuntime(registry, db)

    async def context(ctx: ToolContext, target: str) -> SkillContext:
        return SkillContext(
            ctx.user_id,
            ctx.scope_id,
            target,
            ctx.run_id,
            ctx.trace_id,
            model,
            ToolCaller(frozenset()),
            None,
            SkillBudget(1, 120),
        )

    tools = ToolRegistry([SkillTool(skill, runtime, context)])
    try:
        yield db, registry, tools, model
    finally:
        await db.dispose()


async def invoke(tools: ToolRegistry, inputs: dict[str, Any], allowed: bool = True) -> Any:
    return await tools.invoke(
        ToolContext(run_id="parent", trace_id="trace"),
        ToolCall(id="create", name="skill_creator", arguments={"target_ref": "draft", "inputs": inputs}),
        allowed={"skill_creator"} if allowed else set(),
        truncate=False,
    )


def test_official_package_matches_pinned_checksums() -> None:
    source = json.loads((PACKAGE / "upstream.json").read_text())
    assert source["repository"] == "https://github.com/openai/skills"
    assert source["commit"] == "49f948faa9258a0c61caceaf225e179651397431"
    assert source["files"]
    for path, digest in source["files"].items():
        assert hashlib.sha256((PACKAGE / "upstream" / path).read_bytes()).hexdigest() == digest


async def test_creator_discovery_tool_and_persistence(creator: tuple[Any, ...]) -> None:
    db, registry, tools, _ = creator
    index = CapabilityIndex(registry, tools)
    await index.refresh()
    assert "skill_creator" in {card.name for card in index.visible(audience="agent")}
    result = await invoke(tools, INPUTS)
    assert result.ok, result.error
    assert len(result.refs) == 1
    async with db.session() as session:
        artifact = await session.get(ArtifactRow, result.refs[0])
        assert artifact is not None and artifact.status == "needs_review"
        assert artifact.payload["name"] == "text_echo"
        assert artifact.payload["validation_status"] == "static_validated"
        assert artifact.payload["replay_status"] == "pending"
        assert {f["path"] for f in artifact.payload["files"]} >= {
            "manifest.yaml",
            "SKILL.md",
            "scripts/main.py",
            "tests/cases/echo.json",
        }
    assert {s.name for s in await registry.list_visible()} == {"skill_creator"}


@pytest.mark.parametrize(
    "mutation",
    [
        "path",
        "duplicate",
        "missing_skill",
        "missing_manifest",
        "name",
        "frontmatter",
        "oversize",
        "schema",
        "missing_case",
        "unknown_tool",
        "unknown_task",
        "syntax",
        "remote_ref",
        "empty_expect",
    ],
)
async def test_creator_rejects_invalid_generated_package(creator: tuple[Any, ...], mutation: str) -> None:
    db, _, tools, model = creator
    files = model.payload["files"]
    by_path = {f["path"]: f for f in files}
    if mutation == "path":
        files[0]["path"] = "../../outside"
    elif mutation == "duplicate":
        files.append(copy.deepcopy(files[0]))
    elif mutation == "missing_skill":
        by_path["SKILL.md"]["path"] = "other.md"
    elif mutation == "missing_manifest":
        by_path["manifest.yaml"]["path"] = "other.yaml"
    elif mutation == "name":
        by_path["manifest.yaml"]["content"] = by_path["manifest.yaml"]["content"].replace(
            "text_echo", "other_name"
        )
    elif mutation == "frontmatter":
        by_path["SKILL.md"]["content"] = "Not a valid skill"
    elif mutation == "schema":
        by_path["schemas/output.json"]["content"] = '{"type": "invalid"}'
    elif mutation == "missing_case":
        by_path["tests/cases/echo.json"]["path"] = "references/echo.json"
    elif mutation == "unknown_tool":
        by_path["manifest.yaml"]["content"] = by_path["manifest.yaml"]["content"].replace(
            "tools: []", "tools: [missing_tool]"
        )
    elif mutation == "unknown_task":
        by_path["manifest.yaml"]["content"] = by_path["manifest.yaml"]["content"].replace(
            "model_tasks: {}", "model_tasks: {main: missing_task}"
        )
    elif mutation == "syntax":
        by_path["scripts/main.py"]["content"] = "def broken("
    elif mutation == "remote_ref":
        by_path["schemas/input.json"]["content"] = '{"type": "object", "$ref": "https://example.com/schema"}'
    elif mutation == "empty_expect":
        case = json.loads(by_path["tests/cases/echo.json"]["content"])
        case["expect"] = {"payload": {}}
        by_path["tests/cases/echo.json"]["content"] = json.dumps(case)
    else:
        files.extend({"path": f"references/large{i}.md", "content": "a" * 100000} for i in range(3))
    result = await invoke(tools, INPUTS)
    assert not result.ok and result.error
    assert not result.refs
    async with db.session() as session:
        assert not (await session.execute(select(ArtifactRow))).scalars().all()
        runs = (await session.execute(select(RunRow))).scalars().all()
        assert len(runs) == 1 and runs[0].status == "failed"


async def test_creator_arguments_and_permissions(creator: tuple[Any, ...]) -> None:
    _, _, tools, _ = creator
    assert not (await invoke(tools, INPUTS, allowed=False)).ok
    for inputs in [
        {"name": "bad-name", "request": "test"},
        {"name": "demo"},
        {**INPUTS, "kind": "graph"},
        {**INPUTS, "reference_paths": ["../../outside"]},
    ]:
        assert not (await invoke(tools, inputs)).ok


async def test_creator_injects_actual_framework_and_python_authoring_guides(
    creator: tuple[Any, ...], monkeypatch: Any
) -> None:
    _, _, tools, model = creator
    original = model.chat
    seen: list[Any] = []

    async def capture(request: Any, **kwargs: Any) -> Any:
        seen.append(request)
        return await original(request, **kwargs)

    monkeypatch.setattr(model, "chat", capture)
    result = await invoke(tools, {**INPUTS, "existing_files": RESPONSE["files"]})
    assert result.ok, result.error
    assert seen[0].messages[0].content == (PACKAGE / "upstream/SKILL.md").read_text()
    guidance = seen[0].messages[1].content
    for reference in [
        "SKILL.md",
        "references/framework_contract.md",
        "references/python_authoring.md",
        "references/quality.md",
    ]:
        assert (PACKAGE / reference).read_text() in guidance
    assert (PACKAGE / "references/prompt_authoring.md").read_text() not in guidance
    assert json.loads(seen[0].messages[-1].content)["existing_files"] == RESPONSE["files"]


async def test_creator_does_not_execute_generated_scripts(creator: tuple[Any, ...], tmp_path: Path) -> None:
    _, _, tools, model = creator
    marker = tmp_path / "should_not_exist"
    model.payload["files"].append(
        {
            "path": "scripts/helper.py",
            "content": f"from pathlib import Path\nPath({str(marker)!r}).touch()\n",
        }
    )
    result = await invoke(tools, INPUTS)
    assert result.ok, result.error
    assert not marker.exists()


def prompt_package() -> dict[str, Any]:
    result = copy.deepcopy(RESPONSE)
    files = result["files"]
    by_path = {f["path"]: f for f in files}
    manifest = by_path["manifest.yaml"]
    manifest["content"] = (
        manifest["content"]
        .replace("kind: python", "kind: prompt")
        .replace("entry: scripts/main.py:run", "prompts: {main: prompts/main.md}")
        .replace("model_tasks: {}", "model_tasks: {main: default}")
    )
    files.append({"path": "prompts/main.md", "content": "Return text and length for {{ inputs | tojson }}"})
    for name, text in [("echo", "hello"), ("empty", "")]:
        case = {
            "inputs": {"text": text},
            "response_file": f"{name}.response.json",
            "expect": {"payload": {"text": text, "length": len(text)}},
        }
        if name == "echo":
            by_path["tests/cases/echo.json"]["content"] = json.dumps(case)
        else:
            files.append({"path": "tests/cases/empty.json", "content": json.dumps(case)})
        files.append(
            {"path": f"tests/cases/{name}.response.json", "content": json.dumps(case["expect"]["payload"])}
        )
    return result


async def test_generated_package_registers_replays_and_runs_inside_agent_toolset(
    creator: tuple[Any, ...], tmp_path: Path
) -> None:
    db, registry, tools, model = creator
    model.payload = prompt_package()
    result = await invoke(tools, {**INPUTS, "kind": "prompt"})
    assert result.ok, result.error
    async with db.session() as session:
        artifact = await session.get(ArtifactRow, result.refs[0])
        package_files = artifact.payload["files"]
    output = tmp_path / "generated/text_echo"
    for file in package_files:
        path = output / file["path"]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(file["content"])
    row = await registry.register(output, scope="system")
    assert row.status == "active", row.test_report
    assert row.test_report["ok"] and len(row.test_report["cases"]) == 2
    skill = await registry.resolve("text_echo")

    async def context(ctx: ToolContext, target: str) -> SkillContext:
        return SkillContext(
            ctx.user_id,
            ctx.scope_id,
            target,
            ctx.run_id,
            ctx.trace_id,
            ReplayModel({"text": "agent input", "length": 11}),
            ToolCaller(frozenset()),
            None,
            SkillBudget(1, 60),
        )

    tools.register(SkillTool(skill, SkillRuntime(registry, db), context))
    executed = await tools.invoke(
        ToolContext(run_id="generated", trace_id="trace"),
        ToolCall(
            id="echo", name="text_echo", arguments={"target_ref": "draft", "inputs": {"text": "agent input"}}
        ),
        allowed={"text_echo"},
        truncate=False,
    )
    assert executed.ok, executed.error
    assert executed.data["artifacts"][0]["payload"] == {"text": "agent input", "length": 11}


@pytest.mark.parametrize("mutation", ["missing_response", "mismatched_expect", "invalid_response"])
async def test_creator_rejects_unusable_prompt_replays(creator: tuple[Any, ...], mutation: str) -> None:
    _, _, tools, model = creator
    model.payload = prompt_package()
    by_path = {f["path"]: f for f in model.payload["files"]}
    if mutation == "missing_response":
        case = json.loads(by_path["tests/cases/echo.json"]["content"])
        del case["response_file"]
        by_path["tests/cases/echo.json"]["content"] = json.dumps(case)
    elif mutation == "mismatched_expect":
        by_path["tests/cases/echo.response.json"]["content"] = '{"text": "wrong", "length": 5}'
    else:
        by_path["tests/cases/echo.response.json"]["content"] = '{"text": "hello", "length": "wrong type"}'
    result = await invoke(tools, {**INPUTS, "kind": "prompt"})
    assert not result.ok and result.error


async def test_creator_model_failure_is_recorded(creator: tuple[Any, ...], monkeypatch: Any) -> None:
    db, _, tools, model = creator

    async def fail(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("model unavailable")

    monkeypatch.setattr(model, "chat", fail)
    result = await invoke(tools, INPUTS)
    assert not result.ok and "model unavailable" in result.error
    async with db.session() as session:
        run = (await session.execute(select(RunRow))).scalar_one()
        assert run.status == "failed"
        assert not (await session.execute(select(ArtifactRow))).scalars().all()


async def test_creator_bootstrap_discovers_package(tmp_path: Path) -> None:
    from drugpaper.config.settings import Settings
    from drugpaper.services import Services

    root = PACKAGE.parents[1]
    services = Services.from_settings(
        Settings(
            database_url=f"sqlite:///{tmp_path / 'bootstrap.db'}",
            blob_root=tmp_path / "blobs",
            runs_dir=tmp_path / "runs",
            skills_root=PACKAGE.parent,
            skills_watch_enabled=False,
            redis_url="",
            s3_endpoint_url="",
            trace_jsonl=False,
            models_config_path=root / "config/models.yaml",
        )
    )
    await services.db.create_all()
    try:
        bundle = await services.skills()
        assert "skill_creator" in bundle.tools
        assert (await bundle.registry.resolve("skill_creator")).manifest.kind == "python"
    finally:
        await services.aclose()


async def test_skill_envelope_exposes_required_inputs_or_artifact_links(creator: Any) -> None:
    from jsonschema import Draft202012Validator, ValidationError

    _, _, tools, _ = creator
    schema = tools.get("skill_creator").spec.parameters_schema
    validator = Draft202012Validator(schema)
    validator.validate({"target_ref": "target", "inputs": INPUTS})
    required = {branch["anyOf"][0]["properties"]["inputs"]["required"][0] for branch in schema["allOf"]}
    assert required
    with pytest.raises(ValidationError):
        validator.validate({"target_ref": "target", "inputs": {}})
    validator.validate(
        {
            "target_ref": "target",
            "artifact_inputs": {key: {"artifact_id": "real-artifact", "path": []} for key in required},
        }
    )
