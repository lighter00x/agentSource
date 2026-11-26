"""Adapter that publishes a validated AgentRuntime answer as a task result."""

from __future__ import annotations

from typing import Any

from drugpaper.agent.state import AgentState
from drugpaper.collaboration.service import CollaborationService
from drugpaper.tools.protocol import ToolContext


class SessionResultSink:
    def __init__(
        self,
        service: CollaborationService,
        *,
        schema_name: str | None = None,
        schema_version: str = "1",
    ) -> None:
        self.service = service
        self.schema_name = schema_name
        self.schema_version = schema_version

    async def publish(self, result: dict[str, Any], state: AgentState) -> None:
        ctx = ToolContext.model_validate(state["ctx"])
        if ctx.session_id is None or ctx.task_id is None:
            raise ValueError("SessionResultSink 需要 ToolContext.session_id 和 task_id")
        await self.service.submit_task_result(
            session_id=ctx.session_id,
            task_id=ctx.task_id,
            payload=result,
            user_id=ctx.user_id,
            schema_name=self.schema_name,
            schema_version=self.schema_version,
        )
