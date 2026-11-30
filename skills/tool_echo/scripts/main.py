"""Example Skill that exercises the manifest-whitelisted ToolCaller."""

from __future__ import annotations

from typing import Any

from drugpaper.skills.protocol import ArtifactDraft, SkillContext, SkillResult


async def run(inputs: dict[str, Any], ctx: SkillContext) -> SkillResult:
    tool_data = await ctx.tools.call("echo", text=str(inputs["text"]))
    if not isinstance(tool_data, dict) or not isinstance(tool_data.get("text"), str):
        raise ValueError("echo Tool 返回格式错误")
    text = tool_data["text"]
    return SkillResult(
        artifacts=[
            ArtifactDraft(
                artifact_type="tool_echo_result",
                payload={"text": text, "length": len(text)},
            )
        ]
    )
