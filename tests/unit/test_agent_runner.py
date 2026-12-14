from __future__ import annotations

import asyncio
import shutil
from pathlib import Path

import httpx
import pytest
import sqlalchemy as sa

from drugpaper.api.app import create_app
from drugpaper.config.settings import Settings
from drugpaper.gateway.base import ChatRequest, ChatResponse, ToolCall, Usage
from drugpaper.persistence.db import Database
from drugpaper.persistence.models import AgentTaskRow, ArtifactRow, CapabilityDisclosureRow, RunRow
from drugpaper.services import Services
from drugpaper.skills.registry import SkillRegistry
from drugpaper.tools.protocol import ToolContext

ROOT = Path(__file__).resolve().parents[2]
SKILLS_ROOT = ROOT / "skills"


class SkillModel:
    """披露感知的假模型：未加载 Skill 时先 load_capability，再调用 Skill，最后提交。

    - 静态开放（text_echo 直接可用）时跳过加载步骤，兼容旧语义；
    - 记录首轮 prompt 是否包含能力目录，供渐进式披露断言使用。
    """

    def __init__(self) -> None:
        self.saw_catalog = False
        self.rejected_before_load = False

    async def chat(self, req: ChatRequest, *, task: str = "default") -> ChatResponse:
        self.saw_catalog = self.saw_catalog or any(
            "可用能力目录" in (m.text() or "") for m in req.messages if m.content
        )
        names = {t.name for t in req.tools}
        last = req.messages[-1]
        if last.role == "tool":
            content = last.text()
            if "capability not loaded" in content:
                self.rejected_before_load = True
                return ChatResponse(
                    tool_calls=[
                        ToolCall(id="load1", name="load_capability", arguments={"name": "text_echo"})
                    ],
                    usage=Usage(input_tokens=2, output_tokens=2),
                    model="fake",
                )
            if last.name == "load_capability":
                return ChatResponse(
                    tool_calls=[
                        ToolCall(
                            id="skill1",
                            name="text_echo",
                            arguments={"target_ref": "demo", "inputs": {"text": "hi"}},
                        )
                    ],
                    usage=Usage(input_tokens=3, output_tokens=2),
                    model="fake",
                )
            return ChatResponse(
                tool_calls=[
                    ToolCall(
                        id="submit1",
                        name="submit_answer",
                        arguments={"answer": "skill ok", "citations": [], "warnings": []},
                    )
                ],
                usage=Usage(input_tokens=3, output_tokens=2),
                model="fake",
            )
        if "text_echo" in names:  # 静态开放：直接调用（兼容旧语义）
            return ChatResponse(
                tool_calls=[
                    ToolCall(
                        id="skill1",
                        name="text_echo",
                        arguments={"target_ref": "demo", "inputs": {"text": "hi"}},
                    )
                ],
                usage=Usage(input_tokens=3, output_tokens=2),
                model="fake",
            )
        if "load_capability" in names:  # 渐进式披露：先激活
            return ChatResponse(
                tool_calls=[ToolCall(id="load1", name="load_capability", arguments={"name": "text_echo"})],
                usage=Usage(input_tokens=2, output_tokens=2),
                model="fake",
            )
        raise AssertionError(f"模型没有可用路径调用 Skill：tools={sorted(names)}")


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        database_url=f"sqlite:///{tmp_path / 'db.sqlite'}",
        blob_root=tmp_path / "blobs",
        runs_dir=tmp_path / "runs",
        skills_root=SKILLS_ROOT,
        skills_watch_enabled=False,
        redis_url="",
        trace_jsonl=False,
        models_config_path=ROOT / "config/models.yaml",
    )


async def test_sample_skill_registers_and_passes_replay(tmp_path: Path) -> None:
    db = Database(f"sqlite:///{tmp_path / 'skills.db'}")
    await db.create_all()
    try:
        registry = SkillRegistry(db, snapshot_root=tmp_path / "snapshots")
        row = await registry.register(SKILLS_ROOT / "text_echo", scope="system")
        assert row.status == "active"
        assert row.test_report["ok"] is True
        assert row.test_report["cases"][0]["name"] == "echo"
    finally:
        await db.dispose()


async def test_skill_without_replay_case_cannot_activate(tmp_path: Path) -> None:
    package = tmp_path / "packages" / "text_echo"
    shutil.copytree(SKILLS_ROOT / "text_echo", package)
    shutil.rmtree(package / "tests")
    db = Database(f"sqlite:///{tmp_path / 'missing-cases.db'}")
    await db.create_all()
    try:
        registry = SkillRegistry(db, snapshot_root=tmp_path / "snapshots")
        row = await registry.register(package, scope="system")
        assert row.status == "invalid"
        assert row.test_report["code"] == "E_CASE_MISSING"
        assert row.errors[0]["code"] == "E_CASE_MISSING"
    finally:
        await db.dispose()


async def test_skill_can_call_manifest_whitelisted_tool_and_returns_artifact_ref(
    tmp_path: Path,
) -> None:
    services = Services.from_settings(_settings(tmp_path))
    await services.db.create_all()
    try:
        bundle = await services.skills()
        ctx = ToolContext(run_id="run_tool_skill", trace_id="trace_tool_skill")
        result = await bundle.tools.invoke(
            ctx,
            ToolCall(
                id="call_tool_skill",
                name="tool_echo",
                arguments={"target_ref": "demo", "inputs": {"text": "through tool"}},
            ),
            allowed={"tool_echo"},
        )
        assert result.ok is True
        assert result.data is not None
        artifact = result.data["artifacts"][0]
        assert artifact["payload"] == {"text": "through tool", "length": 12}
        assert result.refs == [artifact["artifact_id"]]
    finally:
        await services.aclose()


async def test_disabling_skill_removes_dynamic_tool(tmp_path: Path) -> None:
    services = Services.from_settings(_settings(tmp_path))
    await services.db.create_all()
    try:
        bundle = await services.skills()
        assert "tool_echo" in bundle.tools
        active = next(row for row in await bundle.registry.versions("tool_echo") if row.status == "active")
        await bundle.registry.disable(active.id)
        await bundle.refresh()
        assert "tool_echo" not in bundle.tools
        assert "tool_echo" not in bundle.index.entries
    finally:
        await services.aclose()


async def test_runner_uses_skill_and_persists_artifact(tmp_path: Path) -> None:
    services = Services.from_settings(_settings(tmp_path))
    model = SkillModel()
    services.model_override = model
    await services.db.create_all()
    try:
        runner = await services.runner()
        result = await runner.run("assistant", "run the skill", run_id="run_skill")
        assert result.stop_reason == "answered"
        assert result.tool_calls == 2  # load_capability + text_echo
        assert result.answer["answer"] == "skill ok"

        async with services.db.session() as session:
            artifact = (
                (
                    await session.execute(
                        sa.select(ArtifactRow).where(ArtifactRow.artifact_type == "text_echo_result")
                    )
                )
                .scalars()
                .first()
            )
            run = await session.get(RunRow, "run_skill")
            assert artifact is not None
            assert artifact.payload == {"text": "hi", "length": 2}
            assert artifact.id in result.seen_refs
            assert run is not None and run.status == "answered"
    finally:
        await services.aclose()


async def test_progressive_disclosure_end_to_end(tmp_path: Path) -> None:
    """输入命中触发词 → prompt 注入能力目录 → load_capability → 调用 Skill → 提交。"""
    services = Services.from_settings(_settings(tmp_path))
    model = SkillModel()
    services.model_override = model
    await services.db.create_all()
    try:
        runner = await services.runner()
        result = await runner.run("assistant", "请回显文本 hi", run_id="run_disclosure")
        assert result.stop_reason == "answered"
        assert model.saw_catalog is True  # 首轮 prompt 包含能力目录
        assert model.rejected_before_load is False  # 自适应模型先加载，未触发拒绝

        async with services.db.session() as session:
            artifact = (
                (
                    await session.execute(
                        sa.select(ArtifactRow).where(ArtifactRow.artifact_type == "text_echo_result")
                    )
                )
                .scalars()
                .first()
            )
            assert artifact is not None
            # 每次模型调用都会写披露记录（DisclosureToolset.record）
            disclosures = (
                (
                    await session.execute(
                        sa.select(CapabilityDisclosureRow).where(
                            CapabilityDisclosureRow.run_id == "run_disclosure"
                        )
                    )
                )
                .scalars()
                .all()
            )
        assert len(disclosures) >= 1
        assert any(item["name"] == "load_capability" for row in disclosures for item in row.disclosed)
    finally:
        await services.aclose()


async def test_unloaded_skill_tool_is_rejected_then_recovers(tmp_path: Path) -> None:
    """未激活的 Skill 直接调用必须显式失败；模型加载后可恢复。"""

    class RejectedThenLoadModel:
        def __init__(self) -> None:
            self.saw_rejection = False

        async def chat(self, req: ChatRequest, *, task: str = "default") -> ChatResponse:
            usage = Usage(input_tokens=2, output_tokens=2)
            last = req.messages[-1]
            if last.role != "tool":
                return ChatResponse(  # 第一轮：直接调用未激活的 Skill
                    tool_calls=[
                        ToolCall(
                            id="skill0",
                            name="text_echo",
                            arguments={"target_ref": "demo", "inputs": {"text": "hi"}},
                        )
                    ],
                    usage=usage,
                    model="fake",
                )
            content = last.text()
            if "capability not loaded" in content:
                self.saw_rejection = True
                return ChatResponse(
                    tool_calls=[
                        ToolCall(id="load1", name="load_capability", arguments={"name": "text_echo"})
                    ],
                    usage=usage,
                    model="fake",
                )
            if last.name == "load_capability":
                return ChatResponse(
                    tool_calls=[
                        ToolCall(
                            id="skill1",
                            name="text_echo",
                            arguments={"target_ref": "demo", "inputs": {"text": "hi"}},
                        )
                    ],
                    usage=usage,
                    model="fake",
                )
            return ChatResponse(
                tool_calls=[
                    ToolCall(
                        id="submit1",
                        name="submit_answer",
                        arguments={"answer": "recovered", "citations": [], "warnings": []},
                    )
                ],
                usage=usage,
                model="fake",
            )

    services = Services.from_settings(_settings(tmp_path))
    model = RejectedThenLoadModel()
    services.model_override = model
    await services.db.create_all()
    try:
        runner = await services.runner()
        result = await runner.run("assistant", "回显", run_id="run_rejected")
        assert model.saw_rejection is True
        assert result.stop_reason == "answered"
        assert result.answer["answer"] == "recovered"
        assert result.tool_calls == 3  # 被拒 + load + skill
    finally:
        await services.aclose()


async def test_collaborator_uses_static_toolset_without_meta_tools(tmp_path: Path) -> None:
    """collaborator 保持固定工具集：渐进式披露元工具不对其开放。"""

    class ToolSpyModel:
        def __init__(self) -> None:
            self.tool_names: set[str] = set()

        async def chat(self, req: ChatRequest, *, task: str = "default") -> ChatResponse:
            self.tool_names = {t.name for t in req.tools}
            return ChatResponse(
                tool_calls=[
                    ToolCall(
                        id="submit1",
                        name="submit_answer",
                        arguments={"answer": "done", "citations": [], "warnings": []},
                    )
                ],
                usage=Usage(input_tokens=1, output_tokens=1),
                model="fake",
            )

    services = Services.from_settings(_settings(tmp_path))
    model = ToolSpyModel()
    services.model_override = model
    await services.db.create_all()
    try:
        runner = await services.runner()
        result = await runner.run("collaborator", "inspect", run_id="run_collab")
        assert result.stop_reason == "answered"
        assert "load_capability" not in model.tool_names
        assert {"search_shared_objects", "inspect_shared_object", "read_shared_events"} <= model.tool_names
    finally:
        await services.aclose()


async def test_http_run_endpoint_and_run_record(tmp_path: Path) -> None:
    services = Services.from_settings(_settings(tmp_path))
    services.model_override = SkillModel()
    app = create_app(services=services)
    try:
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                agents = await client.get("/api/v1/agents")
                assert agents.status_code == 200
                assert {item["name"] for item in agents.json()} == {
                    "assistant",
                    "collaborator",
                    "json_editor",  # 显式会话JSON局部编辑入口
                    "viewer",
                    "doc_qa",
                    "explorer",  # 宿主注入的探索子 agent（Services.runner() 合并）
                    "figure_classifier",  # 宿主注入的持久化合并图表分类入口
                    "route_extractor",  # 宿主注入的单图流程解析入口
                }

                response = await client.post(
                    "/api/v1/agents/assistant/runs",
                    json={"input": "run via http", "run_id": "run_http"},
                )
                assert response.status_code == 200
                assert response.json()["stop_reason"] == "answered"

                record = await client.get("/api/v1/runs/run_http")
                assert record.status_code == 200
                assert record.json()["status"] == "answered"
    finally:
        await services.aclose()


async def test_unknown_agent_returns_404(tmp_path: Path) -> None:
    services = Services.from_settings(_settings(tmp_path))
    services.model_override = SkillModel()
    app = create_app(services=services)
    try:
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                response = await client.post("/api/v1/agents/nope/runs", json={"input": "x"})
                assert response.status_code == 404
    finally:
        await services.aclose()


class EmptyModel:
    """每次都返回空响应：运行最终以 validation_failed 结束且不发布结果。"""

    async def chat(self, req: ChatRequest, *, task: str = "default") -> ChatResponse:
        return ChatResponse(usage=Usage(input_tokens=1, output_tokens=1), model="fake")


async def test_runner_marks_task_failed_when_run_does_not_publish(tmp_path: Path) -> None:
    services = Services.from_settings(_settings(tmp_path))
    services.model_override = EmptyModel()
    await services.db.create_all()
    try:
        runner = await services.runner()
        collab = services.collaboration()
        session_id = await collab.create_session(goal={"task": "demo"})
        task_id = await collab.create_task(
            session_id=session_id,
            agent_name="assistant",
            description="demo task",
            output_schema={"type": "object"},
        )
        result = await runner.run(
            "assistant", "do", run_id="run_fail", session_id=session_id, task_id=task_id
        )
        assert result.stop_reason == "validation_failed"
        assert result.published is False

        async with services.db.session() as session:
            task = await session.get(AgentTaskRow, task_id)
        assert task is not None and task.status == "failed"
        assert task.error == {"stop_reason": "validation_failed", "message": ""}

        events = await collab.read_events(
            session_id=session_id, consumer_id="fail_checker", advance_cursor=False
        )
        assert "task_failed" in [e.event_type for e in events]
    finally:
        await services.aclose()


async def test_runner_resume_continues_interrupted_run(tmp_path: Path) -> None:
    class CancelThenSubmitModel:
        def __init__(self) -> None:
            self.calls = 0

        async def chat(self, req: ChatRequest, *, task: str = "default") -> ChatResponse:
            self.calls += 1
            if self.calls == 1:
                raise asyncio.CancelledError()
            return ChatResponse(
                tool_calls=[
                    ToolCall(
                        id="submit_resume",
                        name="submit_answer",
                        arguments={"answer": "resumed", "citations": [], "warnings": []},
                    )
                ],
                usage=Usage(input_tokens=2, output_tokens=2),
                model="fake",
            )

    services = Services.from_settings(_settings(tmp_path))
    services.model_override = CancelThenSubmitModel()
    await services.db.create_all()
    try:
        runner = await services.runner()
        with pytest.raises(asyncio.CancelledError):
            await runner.run("assistant", "interrupt me", run_id="run_interrupt")

        result = await runner.resume("assistant", run_id="run_interrupt")
        assert result.stop_reason == "answered"
        assert result.answer["answer"] == "resumed"
    finally:
        await services.aclose()


async def test_http_resume_endpoint(tmp_path: Path) -> None:
    services = Services.from_settings(_settings(tmp_path))
    services.model_override = SkillModel()
    app = create_app(services=services)
    try:
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                response = await client.post(
                    "/api/v1/agents/assistant/runs",
                    json={"input": "x", "run_id": "run_resume_http"},
                )
                assert response.status_code == 200

                # 已结束的运行恢复时直接返回结果
                resumed = await client.post("/api/v1/runs/run_resume_http/resume", json={})
                assert resumed.status_code == 200
                assert resumed.json()["stop_reason"] == "answered"

                missing = await client.post("/api/v1/runs/does-not-exist/resume", json={})
                assert missing.status_code == 404
    finally:
        await services.aclose()


async def test_snapshot_tampering_is_rejected_on_resolve(tmp_path: Path) -> None:
    db = Database(f"sqlite:///{tmp_path / 'tamper.db'}")
    await db.create_all()
    try:
        registry = SkillRegistry(db, snapshot_root=tmp_path / "snapshots")
        row = await registry.register(SKILLS_ROOT / "text_echo", scope="system")
        assert row.status == "active"

        snapshot = tmp_path / "snapshots" / row.content_hash / "text_echo"
        (snapshot / "SKILL.md").write_text(
            "---\nname: text_echo\ndescription: tampered\n---\ntampered body", encoding="utf-8"
        )
        registry._packages.clear()
        with pytest.raises(ValueError, match="不一致"):
            await registry.resolve("text_echo")
    finally:
        await db.dispose()


async def test_definition_with_unregistered_tool_raises(tmp_path: Path) -> None:
    services = Services.from_settings(_settings(tmp_path))
    await services.db.create_all()
    try:
        base = await services.runner()
        from drugpaper.agent.runner import AgentDefinition, AgentRunner

        # AgentRunner 构造时快照合并注入定义（不再运行中改全局字典）：
        # 引用未注册必选工具 → run 装配时显式抛错（显式失败语义）。
        broken_runner = AgentRunner(
            services,
            base.bundle,
            tracer=base.tracer,
            checkpointer=base.checkpointer,
            model=base.model,
            agents={
                "broken": AgentDefinition(
                    name="broken",
                    description="引用未注册工具的 Agent",
                    system_prompt="x",
                    tools=["no_such_tool"],
                )
            },
        )
        with pytest.raises(KeyError, match="no_such_tool"):
            await broken_runner.run("broken", "hi")
    finally:
        await services.aclose()
