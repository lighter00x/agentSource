"""版本固定的任务材料：由宿主或调用方提供。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from drugpaper.gateway.base import ImagePart


@dataclass
class Materials:
    target: dict[str, Any] = field(default_factory=dict)
    images: list[ImagePart] = field(default_factory=list)
    upstream_versions: dict[str, int] = field(default_factory=dict)
    # 目标材料的内容哈希；参与缓存键，避免同一 target_ref 下材料变化时复用旧产物。
    material_hash: str = ""

    def variables(self, inputs: dict[str, Any]) -> dict[str, Any]:
        return {"inputs": inputs, "target": self.target, **inputs}
