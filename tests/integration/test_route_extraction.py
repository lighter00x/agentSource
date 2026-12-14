"""PostgreSQL migration, cross-connection state CAS and tenant isolation."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

import pytest
from sqlalchemy import delete

from drugpaper.collaboration.service import CollaborationService
from drugpaper.documents.route_extraction.tools import state_tool
from drugpaper.domain.ids import new_id
from drugpaper.gateway.base import ToolCall
from drugpaper.json_files.schemas import CreateFile
from drugpaper.json_files.service import JsonFileService
from drugpaper.persistence.db import Database
from drugpaper.persistence.migrate import upgrade_async
from drugpaper.persistence.models import AgentSessionRow, JsonFileRow, JsonFileVersionRow
from drugpaper.storage.localfs import LocalFsBlobStore
from drugpaper.tools.protocol import ToolContext
from drugpaper.tools.registry import ToolRegistry

URL = os.environ.get("TEST_DATABASE_URL", "")
pytestmark = pytest.mark.integration
if not URL:
    pytest.skip("TEST_DATABASE_URL 未设置", allow_module_level=True)


async def test_postgres_controller_cas_restart_and_isolation(tmp_path: Path) -> None:
    await upgrade_async(URL)
    first, second = Database(URL), Database(URL)
    user = new_id("routetest")
    blobs = lambda uid: LocalFsBlobStore(tmp_path / "blobs", user_id=uid)  # noqa: E731
    files = JsonFileService(first, blobs)
    collab = CollaborationService(first)
    session = await collab.create_session(goal={"test": "route CAS"}, user_id=user)
    task = await collab.create_task(
        session_id=session, agent_name="route_extractor", description="PG CAS", output_schema={}, user_id=user
    )
    receipt = await files.create(
        user,
        session,
        CreateFile(
            logical_key="route-test", writer_task_id=task, editable_paths=["/route"], initial={"route": {}}
        ),
    )
    ctx = ToolContext(
        user_id=user,
        session_id=session,
        task_id=task,
        run_id="owner",
        trace_id="trace",
        capability_state={"_trusted_skill_tool_call": True},
    )

    async def invoke(db: Database, **args):
        tools = ToolRegistry([state_tool(db, JsonFileService(db, blobs))])
        return await tools.invoke(
            ctx,
            ToolCall(
                id=new_id("call"),
                name="route_execution_state",
                arguments={"file_id": receipt["file_id"], **args},
            ),
            allowed={"route_execution_state"},
        )

    try:
        initial = await invoke(first)
        assert initial.ok and initial.data["revision"] == 1
        a, b = await asyncio.gather(
            invoke(first, expected_revision=1, state={"structure_reviews": 1}),
            invoke(second, expected_revision=1, state={"structure_reviews": 2}),
        )
        assert sorted([a.ok, b.ok]) == [False, True]
        saved = await invoke(second)
        assert saved.ok and saved.data["revision"] == 2
        assert saved.data["state"]["structure_reviews"] in {1, 2}
        ctx.user_id = new_id("other")
        denied = await invoke(second)
        assert not denied.ok
    finally:
        async with first.session(user) as sql:
            await sql.execute(
                delete(JsonFileVersionRow).where(
                    JsonFileVersionRow.session_id == session, JsonFileVersionRow.user_id == user
                )
            )
            await sql.execute(
                delete(JsonFileRow).where(JsonFileRow.session_id == session, JsonFileRow.user_id == user)
            )
            await sql.execute(
                delete(AgentSessionRow).where(AgentSessionRow.id == session, AgentSessionRow.user_id == user)
            )
        await first.dispose()
        await second.dispose()
