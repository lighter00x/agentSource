"""Skill 协议：manifest 契约、执行结果与运行时上下文。

这里只保留与具体业务无关的概念：Skill 包、输入/输出 Schema、预算、工具白名单、
材料、披露与产物。文档、化合物、图像类型等业务语义由具体 Skill 或宿主应用提供。
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from drugpaper.gateway.base import Usage

if TYPE_CHECKING:
    from drugpaper.gateway.base import ModelClient
    from drugpaper.skills.materials import Materials
    from drugpaper.storage.base import BlobStore

SkillKind = Literal["prompt", "python", "graph"]
Trust = Literal["builtin", "sandboxed"]
Scope = Literal["builtin", "system", "user"]
Mode = Literal["pipeline", "agent"]
Invocation = Literal["tool_call", "internal"]

_STRICT = ConfigDict(extra="forbid")


class Accepts(BaseModel):
    """Skill 对 target 的接受条件；空列表表示不限制。"""

    model_config = _STRICT
    target_types: list[str] = Field(default_factory=list)
    requires_artifacts: list[str] = Field(default_factory=list)


class Produces(BaseModel):
    model_config = _STRICT
    artifact_type: str


class PromptSpec(BaseModel):
    model_config = ConfigDict(extra="allow")  # 其余键：具名模板
    main: str | None = None
    includes: list[str] = Field(default_factory=list)  # 公共片段
    system: str | None = None

    def templates(self) -> dict[str, str]:
        out = {"main": self.main} if self.main else {}
        for k, v in (self.model_extra or {}).items():
            if isinstance(v, str):
                out[k] = v
        if self.system:
            out["system"] = self.system
        return out


class Budgets(BaseModel):
    model_config = _STRICT
    max_model_calls: int = Field(default=2, ge=0)
    max_wall_time_s: float = Field(default=120, gt=0)
    max_tokens: int | None = None


class SandboxSpec(BaseModel):
    """预留的沙箱描述；当前运行时只在进程内执行，字段用于后续实现。"""

    model_config = _STRICT
    image: str | None = None
    cpu: float = 1
    memory_mb: int = 1024
    network: Literal["none", "egress_proxy"] = "none"


class CacheSpec(BaseModel):
    model_config = _STRICT
    key_fields: list[str] = Field(default_factory=list)
    enabled: bool = True


class Triggers(BaseModel):
    model_config = _STRICT
    keywords: list[str] = Field(default_factory=list)


class DisclosureBudgets(BaseModel):
    model_config = _STRICT
    l0_tokens: int = 40
    l1_tokens: int = 350


class DisclosureSpec(BaseModel):
    model_config = _STRICT
    audiences: list[str] = Field(default_factory=lambda: ["chat"])
    toolkit: str | None = None
    triggers: Triggers = Field(default_factory=Triggers)
    budgets: DisclosureBudgets = Field(default_factory=DisclosureBudgets)
    invocation: Invocation = "internal"


class SkillManifest(BaseModel):
    """`manifest.yaml`。未知键报错（防止拼写错误被静默忽略）。"""

    model_config = _STRICT

    name: str = Field(pattern=r"^[a-z][a-z0-9_]{1,63}$")
    version: str = Field(pattern=r"^\d+\.\d+\.\d+([.-][0-9A-Za-z.]+)?$")
    kind: SkillKind
    trust: Trust = "builtin"
    scope: Scope | None = None
    mode: list[Mode] = Field(default=["pipeline"])
    enabled: bool = True
    auto_activate: bool = True
    override: bool = False
    accepts: Accepts = Field(default_factory=Accepts)
    entry: str | None = None
    prepare: str | None = None
    postprocess: str | None = None
    input_schema: str
    output_schema: str
    produces: Produces
    tools: list[str] = Field(default_factory=list)
    model_tasks: dict[str, str] = Field(default_factory=dict)
    prompts: PromptSpec = Field(default_factory=PromptSpec)
    budgets: Budgets = Field(default_factory=Budgets)
    sandbox: SandboxSpec = Field(default_factory=SandboxSpec)
    cache: CacheSpec = Field(default_factory=CacheSpec)
    validators: list[str] = Field(default_factory=lambda: ["schema"])
    disclosure: DisclosureSpec = Field(default_factory=DisclosureSpec)

    @field_validator("entry", "prepare", "postprocess")
    @classmethod
    def _entry_format(cls, v: str | None) -> str | None:
        if v is not None and (":" not in v or not v.split(":", 1)[0].endswith(".py")):
            raise ValueError("入口格式应为 scripts/xxx.py:function")
        return v

    @property
    def main_task(self) -> str | None:
        """prompt 型 Skill 的模型任务：`model_tasks.main`，否则取第一个。"""
        if "main" in self.model_tasks:
            return self.model_tasks["main"]
        return next(iter(self.model_tasks.values()), None)


# ---------------------------------------------------------------- 输出


class ArtifactDraft(BaseModel):
    artifact_type: str
    payload: dict[str, Any]
    target_ref: str | None = None
    schema_name: str | None = None
    schema_version: str | None = None
    confidence: float | None = None
    status: Literal["completed", "needs_review", "failed"] = "completed"
    upstreams: list[str] = Field(default_factory=list)


class QualityCheck(BaseModel):
    code: str
    ok: bool
    message: str = ""


class SkillQuality(BaseModel):
    status: Literal["ok", "needs_review", "failed"] = "ok"
    checks: list[QualityCheck] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class SkillResult(BaseModel):
    artifacts: list[ArtifactDraft] = Field(default_factory=list)
    quality: SkillQuality = Field(default_factory=SkillQuality)


# ---------------------------------------------------------------- 上下文


class ToolNotAllowed(PermissionError):
    pass


ToolFn = Callable[..., Awaitable[Any]]


@dataclass
class ToolCaller:
    """受 manifest `tools` 白名单约束的工具调用器。"""

    allowed: frozenset[str]
    impls: dict[str, ToolFn] = field(default_factory=dict)

    async def call(self, name: str, **kwargs: Any) -> Any:
        if name not in self.allowed:
            raise ToolNotAllowed(f"Skill 未声明工具 {name!r}（manifest.tools 白名单）")
        fn = self.impls.get(name)
        if fn is None:
            raise ToolNotAllowed(f"工具 {name!r} 在当前运行环境中不可用")
        return await fn(**kwargs)


@dataclass
class SkillBudget:
    max_model_calls: int
    max_wall_time_s: float
    model_calls: int = 0
    usage: Usage = field(default_factory=Usage)
    observations: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class SkillContext:
    user_id: str
    scope_id: str | None
    target_ref: str
    run_id: str
    trace_id: str
    model: ModelClient  # 已按 model_tasks 与预算包装
    tools: ToolCaller
    blobs: BlobStore | None
    budget: SkillBudget
    materials: Materials | None = None
    skill_id: str = ""
    extras: dict[str, Any] = field(default_factory=dict)


def manifest_json_schema() -> dict[str, Any]:
    schema = SkillManifest.model_json_schema()
    schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    schema["title"] = "drugpaper Skill manifest.yaml"
    return schema
