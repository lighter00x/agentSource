"""答案校验器。

框架默认提供引用校验：模型给出的 citation 必须出现在本轮工具结果中。
业务层可以追加自己的校验器，或把 `CitationValidator` 作为默认值。
"""

from __future__ import annotations

from pydantic import BaseModel

from drugpaper.agent.state import AgentAnswer, AgentState, seen_ref_set


class CitationValidator:
    def validate(self, answer: BaseModel, state: AgentState) -> list[str]:
        if not isinstance(answer, AgentAnswer):
            return []
        seen = seen_ref_set(state)
        return [
            f"引用 {citation.ref} 未在工具结果中出现"
            for citation in answer.citations
            if citation.ref not in seen
        ]

    def sanitize(self, answer: BaseModel, state: AgentState) -> BaseModel:
        if not isinstance(answer, AgentAnswer):
            return answer
        seen = seen_ref_set(state)
        kept = [citation for citation in answer.citations if citation.ref in seen]
        if len(kept) == len(answer.citations):
            return answer
        return answer.model_copy(update={"citations": kept})
