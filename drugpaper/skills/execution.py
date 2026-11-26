"""无持久化的包执行器：注册测试与正式 Runtime 共用同一条执行路径。"""

from __future__ import annotations

import asyncio
import importlib
import inspect
import json
import sys
import types
from typing import Any, ClassVar, cast

from jsonschema import Draft202012Validator
from pydantic import RootModel, create_model, model_validator

from drugpaper.capabilities.assembler import PromptAssembler, PromptParts
from drugpaper.gateway.base import ChatRequest, ContentPart
from drugpaper.skills.loader import LoadedSkill
from drugpaper.skills.protocol import ArtifactDraft, SkillContext, SkillResult


class PackageOutput(RootModel[dict[str, Any]]):
    """Expose package JSON Schema verbatim, including its local definitions.

    Pydantic json_schema_extra cannot resolve arbitrary package $defs references.
    The runtime validates the actual payload using jsonschema before commit.
    """

    package_schema: ClassVar[dict[str, Any]] = {}

    @model_validator(mode="before")
    @classmethod
    def validate_package(cls, value: Any) -> Any:
        errors = list(Draft202012Validator(cls.package_schema).iter_errors(value))
        if errors:

            def details(error: Any, alternative: bool = False) -> list[str]:
                if error.context:
                    return [message for child in error.context for message in details(child, True)]
                # Nullable alternatives otherwise obscure the actual object-field error.
                if (
                    alternative
                    and error.validator == "type"
                    and error.validator_value == "null"
                    and error.instance is not None
                ):
                    return []
                path = "/" + "/".join(map(str, error.absolute_path))
                message = error.message
                if error.validator == "type":
                    message = f"expected type {error.validator_value}"
                return [f"{path}: {message[:300]}"]

            messages = list(dict.fromkeys(message for error in errors for message in details(error)))
            raise ValueError("package schema: " + "; ".join(messages[:10]))
        return value

    @classmethod
    def model_json_schema(cls, *args: Any, **kwargs: Any) -> dict[str, Any]:
        # Keep the complete package schema for local validation, but do not
        # spend model context on annotations that have no validation effect.
        def wire(value: Any) -> Any:
            if isinstance(value, dict):
                return {
                    key: wire(child)
                    for key, child in value.items()
                    if key not in {"title", "description", "default"}
                }
            if isinstance(value, list):
                return [wire(child) for child in value]
            return value

        return cast(dict[str, Any], wire(cls.package_schema))


async def invoke_entry(skill: LoadedSkill, entry: str, *args: Any) -> Any:
    path, function = entry.split(":", 1)
    source = (skill.path / path).resolve()
    if not source.is_relative_to(skill.path.resolve()):
        raise ValueError("入口不在 Skill 包内")
    # 版本化命名空间支持包内相对导入，也保证 dataclass 的 __module__ 可解析。
    namespace = f"drugpaper_skill_{skill.content_hash}"
    if namespace not in sys.modules:
        package = types.ModuleType(namespace)
        package.__path__ = [str(skill.path)]
        sys.modules[namespace] = package
    relative = source.relative_to(skill.path.resolve()).with_suffix("").parts
    module = importlib.import_module(namespace + "." + ".".join(relative))
    fn = getattr(module, function)
    if inspect.iscoroutinefunction(fn):
        return await fn(*args)
    result = await asyncio.to_thread(fn, *args)
    return await result if inspect.isawaitable(result) else result


def _skill_variables(skill: LoadedSkill, inputs: dict[str, Any], ctx: SkillContext) -> dict[str, Any]:
    if ctx.materials is not None:
        return ctx.materials.variables(inputs)
    return {"inputs": inputs, "target": {}, **inputs}


def _artifact_status(payload: dict[str, Any]) -> str:
    confidence = payload.get("confidence")
    if (
        payload.get("needs_review")
        or payload.get("status") in {"unclear", "failed", "needs_review"}
        or payload.get("semantic_errors")
        or isinstance(confidence, int | float)
        and confidence < 0.6
    ):
        return "needs_review"
    return "completed"


async def execute(skill: LoadedSkill, inputs: dict[str, Any], ctx: SkillContext) -> SkillResult:
    manifest = skill.manifest
    assert manifest is not None
    if manifest.kind == "python":
        variables = _skill_variables(skill, inputs, ctx)
        if manifest.prompts.main:
            ctx.extras["skill_prompt"] = skill.render("main", **variables)
        assert manifest.entry is not None
        raw = await invoke_entry(skill, manifest.entry, inputs, ctx)
        return raw if isinstance(raw, SkillResult) else SkillResult.model_validate(raw)
    if manifest.kind != "prompt":
        raise ValueError("不支持的 Skill 类型")

    variables = _skill_variables(skill, inputs, ctx)
    if manifest.prepare:
        variables.update(await invoke_entry(skill, manifest.prepare, inputs, ctx))
    task_text = skill.render("main", **variables)
    material: list[str | ContentPart] = [task_text]
    if ctx.materials is not None:
        material.extend(ctx.materials.images)
    prompt = PromptAssembler().build(PromptParts(system_rules=[skill.system_text()], task_material=material))
    output_model = create_model(f"{manifest.name}_output", __base__=PackageOutput)
    output_model.package_schema = skill.output_schema
    response = await ctx.model.chat(
        ChatRequest(messages=prompt.messages, response_schema=output_model),
        task=manifest.main_task or "default",
    )
    payload = (
        response.parsed.model_dump() if response.parsed is not None else json.loads(response.content or "{}")
    )
    if manifest.postprocess:
        payload = await invoke_entry(skill, manifest.postprocess, payload, ctx)
    return SkillResult(
        artifacts=[
            ArtifactDraft(
                artifact_type=manifest.produces.artifact_type,
                payload=payload,
                confidence=payload.get("confidence"),
                status=_artifact_status(payload),
            )
        ]
    )
