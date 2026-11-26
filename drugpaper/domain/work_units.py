"""Work Unit：同一 Skill + 同一 target 的可复用工作单元。"""

from __future__ import annotations


def work_unit_key(skill: str, target_ref: str, suffix: str | None = None) -> str:
    if not skill or ":" in skill:
        raise ValueError(f"非法 Skill 名：{skill!r}")
    if not target_ref:
        raise ValueError("target_ref 不能为空")
    return f"{skill}:{target_ref}" + (f":{suffix}" if suffix else "")


def split_work_unit_key(key: str) -> tuple[str, str]:
    """→ (skill, target_ref[:suffix])。"""
    skill, _, rest = key.partition(":")
    return skill, rest
