"""Skill 执行、预算、缓存和原子提交；失败不留下半份 Artifact。"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field, replace
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError as JsonSchemaError
from sqlalchemy.exc import IntegrityError

from drugpaper.domain.artifacts import Artifact
from drugpaper.domain.ids import new_id
from drugpaper.domain.work_units import work_unit_key
from drugpaper.gateway.affinity import affinity_ids
from drugpaper.gateway.base import (
    ChatRequest,
    ChatResponse,
    ModelClient,
    SchemaViolation,
    StreamEvent,
    StreamFinal,
)
from drugpaper.persistence.db import Database
from drugpaper.persistence.models import RunRow, utcnow
from drugpaper.persistence.repos import artifacts as repo
from drugpaper.skills.execution import execute
from drugpaper.skills.loader import LoadedSkill
from drugpaper.skills.protocol import SkillBudget, SkillContext, SkillResult
from drugpaper.skills.registry import SkillRegistry


@dataclass
class SkillOutcome:
    status: str
    run_id: str
    artifacts: list[Artifact] = field(default_factory=list)
    error: str | None = None
    error_details: dict[str, Any] | None = None
    cached: bool = False


class BudgetedModel:
    def __init__(
        self,
        model: ModelClient,
        skill: LoadedSkill,
        budget: SkillBudget,
        *,
        session_id: str | None = None,
        thread_seed: str = "",
    ) -> None:
        self.model, self.skill, self.budget = model, skill, budget
        self.session_id, self.thread_seed = session_id, thread_seed

    def identify(self, req: ChatRequest, task: str) -> ChatRequest:
        if self.session_id is None:
            return req
        _, thread = affinity_ids(self.session_id, self.thread_seed, task)
        return req.model_copy(
            update={"session_id": self.session_id, "prompt_cache_key": self.session_id, "thread_id": thread}
        )

    def observe(self, response: ChatResponse, task: str, started: float) -> None:
        self.budget.usage = self.budget.usage + response.usage
        self.budget.observations.append(
            {
                "task": task,
                "model": response.model,
                "latency_ms": round((time.perf_counter() - started) * 1000),
                "usage": response.usage.model_dump(),
                "request_identity": response.request_identity,
            }
        )

    async def chat_stream(self, req: ChatRequest, *, task: str = "default") -> AsyncIterator[StreamEvent]:
        """流式变体：预算约束与 chat() 完全一致（任务白名单、次数、max_tokens 封顶）。"""
        started = time.perf_counter()
        req = self.identify(req, task)
        manifest = self.skill.manifest
        assert manifest is not None
        if task not in manifest.model_tasks.values():
            raise PermissionError(f"Skill 未声明模型任务：{task}")
        if self.budget.model_calls >= self.budget.max_model_calls:
            raise ValueError("max_model_calls budget exhausted")
        self.budget.model_calls += 1
        if manifest.budgets.max_tokens:
            req = req.model_copy(update={"max_tokens": min(req.max_tokens, manifest.budgets.max_tokens)})
        stream = getattr(self.model, "chat_stream", None)
        if stream is None:  # 内部模型不支持流式：退化为 chat() + 单个 final
            response = await self.model.chat(req, task=task)
            self.observe(response, task, started)
            yield StreamFinal(response=response)
            return
        async for ev in stream(req, task=task):
            if isinstance(ev, StreamFinal):
                self.observe(ev.response, task, started)
            yield ev

    async def chat(self, req: ChatRequest, *, task: str = "default") -> ChatResponse:
        started = time.perf_counter()
        req = self.identify(req, task)
        manifest = self.skill.manifest
        assert manifest is not None
        if task not in manifest.model_tasks.values():
            raise PermissionError(f"Skill 未声明模型任务：{task}")
        if self.budget.model_calls >= self.budget.max_model_calls:
            raise ValueError("max_model_calls budget exhausted")
        self.budget.model_calls += 1
        if manifest.budgets.max_tokens:
            req = req.model_copy(update={"max_tokens": min(req.max_tokens, manifest.budgets.max_tokens)})
        response = await self.model.chat(req, task=task)
        self.observe(response, task, started)
        return response


def input_fingerprint(skill: LoadedSkill, inputs: dict[str, Any], ctx: SkillContext) -> str:
    router = getattr(ctx.model, "router", None)
    manifest = skill.manifest
    specs = (
        {task: router.public_config(task) for task in manifest.model_tasks.values()}
        if router and manifest
        else ctx.extras.get("model_spec", {})
    )
    materials = ctx.materials
    record = {
        "execution_contract": "skill-delivery-v3",
        "framework_version": __import__("drugpaper").__version__,
        "inputs": inputs,
        "target": ctx.target_ref,
        "skill": skill.content_hash,
        "prompt": skill.prompt_hash,
        "model": specs,
        "user_id": ctx.user_id,
        "tool_fingerprints": ctx.extras.get("tool_fingerprints", {}),
        "debug_code": ctx.extras.get("debug_code", ""),
        "upstreams": materials.upstream_versions if materials else {},
        "material_hash": materials.material_hash if materials else "",
        "target_material": materials.target if materials else {},
        "images": [i.model_dump() for i in materials.images] if materials else [],
    }
    return hashlib.sha256(
        json.dumps(record, sort_keys=True, ensure_ascii=False, default=str).encode()
    ).hexdigest()


def validate_result(skill: LoadedSkill, target_ref: str, result: SkillResult, ctx: SkillContext) -> None:
    manifest = skill.manifest
    assert manifest is not None
    if len(result.artifacts) != 1:
        raise ValueError("每个 Work Unit 必须提交一个 Artifact")
    if result.quality.status == "failed" and any(draft.status == "failed" for draft in result.artifacts):
        raise ValueError("质量失败的产物不得标记为已完成")
    for draft in result.artifacts:
        Draft202012Validator(skill.output_schema).validate(draft.payload)
        if draft.artifact_type != manifest.produces.artifact_type or draft.target_ref not in {
            None,
            target_ref,
        }:
            raise PermissionError("Artifact 类型或目标越权")


Validator = Callable[[LoadedSkill, SkillResult, SkillContext], Awaitable[None]]
LockCheck = Callable[[str, SkillResult, SkillContext], Awaitable[bool]]
EventSink = Callable[[str, dict[str, Any]], Awaitable[None]]


class SkillRuntime:
    MAX_INPROCESS_LOCKS = 256

    def __init__(
        self,
        registry: SkillRegistry,
        db: Database,
        *,
        validators: dict[str, Validator] | None = None,
        lock_check: LockCheck | None = None,
        event_sink: EventSink | None = None,
    ) -> None:
        self.registry, self.db = registry, db
        self.validators = validators or {}
        self.lock_check, self.event_sink = lock_check, event_sink
        self._locks: dict[str, asyncio.Lock] = {}

    def _prune_locks(self) -> None:
        """清理未被持有的锁，避免长期运行进程的字典无界增长。"""
        if len(self._locks) <= self.MAX_INPROCESS_LOCKS:
            return
        for stale in [key for key, lock in self._locks.items() if not lock.locked()]:
            del self._locks[stale]
            if len(self._locks) <= self.MAX_INPROCESS_LOCKS:
                break

    async def run(
        self,
        skill_name: str,
        target_ref: str,
        inputs: dict[str, Any],
        ctx: SkillContext,
        *,
        force: bool = False,
    ) -> SkillOutcome:
        skill = await self.registry.resolve(skill_name, ctx.user_id)
        manifest = skill.manifest
        assert manifest is not None
        run_id = new_id("run")
        budget = SkillBudget(
            min(
                manifest.budgets.max_model_calls,
                ctx.extras.get("max_model_calls", manifest.budgets.max_model_calls),
            ),
            min(
                manifest.budgets.max_wall_time_s,
                ctx.extras.get("max_wall_time_s", manifest.budgets.max_wall_time_s),
            ),
        )
        current = replace(ctx, target_ref=target_ref, run_id=run_id, skill_id=skill.skill_id, budget=budget)
        fp = input_fingerprint(skill, inputs, current)
        session_id, _ = affinity_ids(ctx.user_id, "run:" + ctx.run_id, ctx.run_id)
        current.model = BudgetedModel(
            ctx.model,
            skill,
            budget,
            session_id=ctx.extras.get("model_session_id") or session_id,
            thread_seed=skill.name + ":" + target_ref,
        )
        current.tools = replace(ctx.tools, allowed=frozenset(manifest.tools))
        key = work_unit_key(skill_name, target_ref)
        # 同进程去重；跨进程 PostgreSQL 在提交中使用事务级 advisory lock。
        async with self._locks.setdefault(key, asyncio.Lock()):
            # 持锁期间清理空闲锁；当前 key 正被持有，不会被清掉。
            self._prune_locks()
            if manifest.cache.enabled and not force:
                async with self.db.session(ctx.user_id) as s:
                    hit = await repo.find_by_fingerprint(s, key, fp)
                    if hit:
                        s.add(
                            RunRow(
                                id=run_id,
                                user_id=ctx.user_id,
                                scope_id=ctx.scope_id,
                                run_type="skill",
                                component=skill.name,
                                component_version=skill.version,
                                component_hash=skill.content_hash,
                                inputs=inputs,
                                outputs={"artifact_ids": [hit.id], "cached": True},
                                trace_id=ctx.trace_id,
                                parent_run_id=ctx.run_id,
                                status="completed",
                                ended_at=utcnow(),
                                metrics={"model_calls": 0},
                            )
                        )
                        return SkillOutcome("completed", run_id, [repo.to_domain(hit)], cached=True)
            try:
                async with asyncio.timeout(budget.max_wall_time_s):
                    Draft202012Validator(skill.input_schema).validate(inputs)
                    target_type = current.materials.target.get("type") if current.materials else None
                    if manifest.accepts.target_types and target_type not in manifest.accepts.target_types:
                        raise ValueError("Skill 不接受该 target 类型")
                    result = await execute(skill, inputs, current)
                    for artifact in result.artifacts:
                        payload = artifact.payload
                        if result.quality.status == "failed":
                            artifact.status = "failed"
                        elif result.quality.status == "needs_review" and artifact.status == "completed":
                            artifact.status = "needs_review"
                        if artifact.status == "completed" and (
                            payload.get("status") in {"unclear", "failed", "needs_review"}
                            or payload.get("needs_review")
                            or payload.get("errors")
                            or payload.get("semantic_errors")
                        ):
                            artifact.status = "needs_review"
                    validate_result(skill, target_ref, result, current)
                    if self.lock_check and await self.lock_check(target_ref, result, current):
                        raise PermissionError("目标已人工锁定，结果需解决冲突")
                    for name in manifest.validators:
                        if name != "schema":
                            validator = self.validators.get(name)
                            if validator is None:
                                raise ValueError(f"未知校验器：{name}")
                            await validator(skill, result, current)
                    artifacts = await self._commit(skill, key, fp, inputs, result, current)
            except Exception as exc:
                message = (
                    (
                        "输入/产物Schema校验失败，字段 "
                        + ".".join(map(str, exc.absolute_path))
                        + ": "
                        + (
                            "is not of type " + str(exc.validator_value)
                            if exc.validator == "type"
                            else exc.message[:400]
                        )
                    )
                    if isinstance(exc, JsonSchemaError)
                    else str(exc)
                )
                error_details: dict[str, Any] = {"type": type(exc).__name__, "message": message}
                if isinstance(exc, SchemaViolation):
                    error_details["validation_errors"] = exc.errors
                    if ctx.blobs is not None and exc.raw:
                        raw = exc.raw.encode("utf-8")
                        try:
                            json.loads(exc.raw)
                            content_type = "application/json"
                        except ValueError:
                            content_type = "text/plain"
                        error_details["raw_response_blob_ref"] = await ctx.blobs.put(raw, content_type)
                        error_details["raw_response_bytes"] = len(raw)
                async with self.db.session(ctx.user_id) as s:
                    s.add(
                        RunRow(
                            id=run_id,
                            user_id=ctx.user_id,
                            scope_id=ctx.scope_id,
                            run_type="skill",
                            component=skill.name,
                            component_version=skill.version,
                            component_hash=skill.content_hash,
                            inputs=inputs,
                            outputs={},
                            trace_id=ctx.trace_id,
                            parent_run_id=ctx.run_id,
                            status="failed",
                            error=error_details,
                            metrics={
                                "model_calls": budget.model_calls,
                                "usage": budget.usage.model_dump(),
                                "model_observations": budget.observations,
                            },
                            ended_at=utcnow(),
                        )
                    )
                return SkillOutcome(
                    "failed",
                    run_id,
                    error=f"{type(exc).__name__}: {message}",
                    error_details=error_details,
                )
            if self.event_sink:
                try:
                    await self.event_sink(
                        "artifact.updated",
                        {
                            "run_id": run_id,
                            "user_id": ctx.user_id,
                            "artifact_ids": [a.artifact_id for a in artifacts],
                            "artifact_type": manifest.produces.artifact_type,
                        },
                    )
                except Exception:
                    # 提交已经成功；通知失败不能把可交付产物报告为执行失败。
                    logging.getLogger(__name__).exception(
                        "Artifact notification failed for run %s (artifacts: %s)",
                        run_id,
                        [a.artifact_id for a in artifacts],
                    )
            return SkillOutcome("completed", run_id, artifacts)

    async def _commit(
        self,
        skill: LoadedSkill,
        key: str,
        fp: str,
        inputs: dict[str, Any],
        result: SkillResult,
        ctx: SkillContext,
    ) -> list[Artifact]:
        for attempt in range(3):
            try:
                async with self.db.session(ctx.user_id) as s:
                    if self.db.is_postgres:
                        from sqlalchemy import text

                        await s.execute(
                            text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
                            {"key": "scope:" + (ctx.scope_id or key)},
                        )
                    draft = result.artifacts[0]
                    row = await repo.create_version(
                        s,
                        scope_id=ctx.scope_id or ctx.target_ref,
                        artifact_type=draft.artifact_type,
                        target_ref=ctx.target_ref,
                        work_unit_key=key,
                        payload=draft.payload,
                        input_fingerprint=fp,
                        run_id=ctx.run_id,
                        status=draft.status,
                        confidence=draft.confidence,
                        schema_name=draft.schema_name,
                        schema_version=draft.schema_version,
                        user_id=ctx.user_id,
                    )
                    upstreams = list(draft.upstreams)
                    if ctx.materials:
                        upstreams.extend(ctx.materials.upstream_versions)
                    await repo.add_dependencies(s, row.id, sorted(set(upstreams)), user_id=ctx.user_id)
                    s.add(
                        RunRow(
                            id=ctx.run_id,
                            user_id=ctx.user_id,
                            scope_id=ctx.scope_id,
                            run_type="skill",
                            component=skill.name,
                            component_version=skill.version,
                            component_hash=skill.content_hash,
                            inputs=inputs,
                            outputs={
                                "artifact_ids": [row.id],
                                "prompt_hash": skill.prompt_hash,
                                "quality": result.quality.model_dump(),
                            },
                            model=ctx.extras.get("model_spec"),
                            parent_run_id=ctx.extras.get("parent_run_id"),
                            trace_id=ctx.trace_id,
                            status="completed",
                            ended_at=utcnow(),
                            metrics={
                                "model_calls": ctx.budget.model_calls,
                                "usage": ctx.budget.usage.model_dump(),
                                "model_observations": ctx.budget.observations,
                            },
                        )
                    )
                    return [repo.to_domain(row)]
            except IntegrityError:
                if attempt == 2:
                    raise
        raise RuntimeError("Artifact 提交重试耗尽")
