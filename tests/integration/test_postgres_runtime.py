from __future__ import annotations

import os
from pathlib import Path

import pytest

from drugpaper.config.settings import Settings
from drugpaper.domain.ids import new_id
from drugpaper.gateway.base import ChatRequest, ChatResponse, ToolCall, Usage
from drugpaper.persistence.migrate import upgrade_async
from drugpaper.services import Services

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parents[2]
URL = os.environ.get("TEST_DATABASE_URL", "")
if not URL:
    pytest.skip("TEST_DATABASE_URL 未设置", allow_module_level=True)


class FakeModel:
    async def chat(self, req: ChatRequest, *, task: str = "default") -> ChatResponse:
        if req.messages[-1].role == "tool":
            return ChatResponse(
                tool_calls=[
                    ToolCall(
                        id="s1",
                        name="submit_answer",
                        arguments={"answer": "pg ok", "citations": [], "warnings": []},
                    )
                ],
                usage=Usage(input_tokens=1, output_tokens=1),
                model="fake",
            )
        return ChatResponse(
            tool_calls=[ToolCall(id="e1", name="echo", arguments={"text": "hi"})],
            usage=Usage(input_tokens=1, output_tokens=1),
            model="fake",
        )


async def test_postgres_migration_checkpointer_and_run(tmp_path: Path) -> None:
    await upgrade_async(URL)
    settings = Settings(
        database_url=URL,
        blob_root=tmp_path / "blobs",
        runs_dir=tmp_path / "runs",
        skills_root=ROOT / "skills",
        skills_watch_enabled=False,
        redis_url="",
        trace_jsonl=False,
        models_config_path=ROOT / "config/models.yaml",
    )
    services = Services.from_settings(settings)
    services.model_override = FakeModel()
    await services.start()
    try:
        runner = await services.runner()
        result = await runner.run("assistant", "run on postgres", run_id=new_id("run"))
        assert result.stop_reason == "answered"
        assert result.answer["answer"] == "pg ok"
    finally:
        await services.aclose()
