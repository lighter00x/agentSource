from __future__ import annotations

from pathlib import Path

import httpx
import sqlalchemy as sa

from drugpaper.api.app import create_app
from drugpaper.config.settings import Settings
from drugpaper.gateway.base import ChatRequest, ChatResponse, ToolCall, Usage
from drugpaper.persistence.db import Database
from drugpaper.persistence.models import ArtifactRow, RunRow
from drugpaper.services import Services
from drugpaper.skills.registry import SkillRegistry

ROOT = Path(__file__).resolve().parents[2]
SKILLS_ROOT = ROOT / "skills"


class SkillModel:
    """第一次模型调用请求 text_echo Skill，拿到工具结果后提交答案。"""

    async def chat(self, req: ChatRequest, *, task: str = "default") -> ChatResponse:
        last = req.messages[-1]
        if last.role == "tool":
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


async def test_runner_uses_skill_and_persists_artifact(tmp_path: Path) -> None:
    services = Services.from_settings(_settings(tmp_path))
    services.model_override = SkillModel()
    await services.db.create_all()
    try:
        runner = await services.runner()
        result = await runner.run("assistant", "run the skill", run_id="run_skill")
        assert result.stop_reason == "answered"
        assert result.tool_calls == 1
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
            assert artifact is not None
            assert artifact.payload == {"text": "hi", "length": 2}
            run = await session.get(RunRow, "run_skill")
            assert run is not None and run.status == "answered"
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
                assert {item["name"] for item in agents.json()} == {"assistant", "collaborator"}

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
