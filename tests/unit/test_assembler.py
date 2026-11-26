from __future__ import annotations

import pytest

from drugpaper.capabilities.assembler import PromptAssembler, PromptBudgetError, PromptParts
from drugpaper.gateway.base import Message


def test_history_is_trimmed_within_budget() -> None:
    assembler = PromptAssembler(context_tokens=120, output_reserve=20, capability_budget=10)
    out = assembler.build(
        PromptParts(
            system_rules=["system"],
            task_material=["task"],
            history=[Message(role="user", content="x" * 2000)],
        )
    )
    assert out.over_budget is False
    assert "history:truncated" in out.degraded
    assert len(out.messages) == 2


def test_oversized_task_material_raises() -> None:
    assembler = PromptAssembler(context_tokens=40, output_reserve=10)
    with pytest.raises(PromptBudgetError):
        assembler.build(PromptParts(system_rules=["s" * 200], task_material=["q"]))
