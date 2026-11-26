"""确定性 Skill：回显输入文本并产出 Artifact。"""

from __future__ import annotations

from typing import Any

from drugpaper.skills.protocol import ArtifactDraft, SkillContext, SkillResult


def run(inputs: dict[str, Any], ctx: SkillContext) -> SkillResult:
    text = str(inputs["text"])
    return SkillResult(
        artifacts=[
            ArtifactDraft(
                artifact_type="text_echo_result",
                payload={"text": text, "length": len(text)},
            )
        ]
    )
