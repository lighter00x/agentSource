"""确定性预选：可见性 → 关键词匹配 → 评分 → 按预算降级。"""

from __future__ import annotations

from dataclasses import dataclass, field

from drugpaper.capabilities.index import CapabilityIndex
from drugpaper.compose import (
    CapabilityCandidate,
    DisclosedItem,
    estimate_tokens,
    pack_capabilities,
    render_capability_block,
)


@dataclass
class DisclosureContext:
    user_id: str = "default"
    audience: str = "chat"
    intents: list[str] = field(default_factory=list)
    loaded: list[str] = field(default_factory=list)
    token_budget: int = 1500
    toolkit: str | None = None
    invocations: list[str] = field(default_factory=list)
    # 只在这些能力种类中预选（如 agent 侧渐进式 Skill 披露只看 skill/toolkit）
    kinds: list[str] | None = None
    max_candidates: int | None = None


@dataclass
class Disclosure:
    items: list[DisclosedItem]
    total_tokens: int
    candidates: list[CapabilityCandidate]
    text: str


class CapabilityRouter:
    def __init__(self, index: CapabilityIndex) -> None:
        self.index = index

    def preselect(self, ctx: DisclosureContext) -> Disclosure:
        candidates: list[CapabilityCandidate] = []
        for cap in self.index.visible(ctx.user_id, ctx.audience, ctx.toolkit):
            if ctx.kinds and cap.kind not in ctx.kinds:
                continue
            if ctx.invocations and cap.invocation not in ctx.invocations:
                continue
            if cap.name in ctx.loaded:
                continue
            keywords = cap.triggers.get("keywords", [])
            score = 10 * sum(
                any(word.lower() in intent.lower() for intent in ctx.intents) for word in keywords
            )
            if score:
                candidates.append(CapabilityCandidate(cap.name, score, cap.l0, cap.l1))
        candidates.sort(key=lambda c: (-c.score, c.name))
        if ctx.max_candidates is not None:
            candidates = candidates[: ctx.max_candidates]
        for c in candidates[: ctx.max_candidates or 3]:
            c.level = "L1"
        items, _ = pack_capabilities(candidates, ctx.token_budget)
        text = render_capability_block(candidates, items)
        return Disclosure(items, estimate_tokens(text), candidates, text)
