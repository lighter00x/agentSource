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


async def test_postgres_text_snapshot_persistence_and_user_isolation(tmp_path: Path) -> None:
    """JSONB持久化与消息查询隔离；仅在明确配置的测试库运行。"""
    from drugpaper.conversations.service import ConversationError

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
    svc = services.conversations()
    user = new_id("text_test")
    conv = await svc.create_conversation(workspace_id=None, user_id=user)
    try:
        snapshot = {
            "document_id": "doc_test",
            "layout_blob_ref": "a" * 64,
            "page": 1,
            "block_number": 0,
            "source_page": 0,
            "source_block_number": 13,
            "text": "完整文本",
        }
        _, assistant = await svc.begin_turn(conv.id, "解释", user_id=user, text_contexts=[snapshot])
        await svc.finish_turn(conv.id, assistant.id, user_id=user, content="解释完成")
        messages = await svc.list_messages(conv.id, user_id=user)
        assert messages[0].text_contexts == [snapshot]
        assert messages[1].text_contexts == []
        with pytest.raises(ConversationError):
            await svc.list_messages(conv.id, user_id=new_id("other_user"))
    finally:
        await svc.delete_conversation(conv.id, user_id=user)
        await services.aclose()
