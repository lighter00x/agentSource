"""AgentRuntime：基于 LangGraph 的 ReAct 循环（执行方案 S1.7）。

图结构：
    START → assemble → call_model ─┬─ tools    → execute_tools ─┬─ continue → assemble
                                   │                            ├─ answer   → validate
                                   │                            └─ finalize → force_finalize
                                   ├─ answer   → validate
                                   ├─ finalize → force_finalize → validate
                                   └─ error    → END
    validate ─┬─ done  → END
              └─ retry → assemble

结束方式：运行时给模型额外提供 submit_answer 工具（参数即 answer_model 的 Schema）。
模型直接输出纯文本时，再发起 1 次结构化请求把文本转成 answer_model（计入预算）。
"""

from __future__ import annotations

import asyncio
import time
from typing import Any, cast

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.errors import NodeCancelledError
from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel, ValidationError

from drugpaper.agent.config import AgentConfig
from drugpaper.agent.interfaces import (
    AgentContextInjector,
    AgentResultSink,
    AnswerSanitizer,
    ImageResolver,
    StreamCallback,
    Tracer,
)
from drugpaper.agent.state import (
    STOP_ANSWERED,
    STOP_BUDGET_EXHAUSTED,
    STOP_ERROR,
    STOP_VALIDATION_FAILED,
    AgentRunResult,
    AgentState,
    initial_state,
    user_input_text,
)
from drugpaper.gateway.affinity import affinity_ids
from drugpaper.gateway.base import (
    ChatRequest,
    ChatResponse,
    ContentPart,
    ImagePart,
    Message,
    ModelBadResponse,
    ModelClient,
    ModelError,
    SchemaViolation,
    TextPart,
    ToolCall,
    ToolSchema,
    Usage,
)
from drugpaper.tools.images import image_from_tool_result
from drugpaper.tools.protocol import ToolContext, ToolResult, compact_json_schema
from drugpaper.tools.registry import ToolRegistry

SUBMIT_ANSWER = "submit_answer"

FINALIZE_PROMPT = "预算已用尽，请只基于已获取的信息，调用 submit_answer 作答，并在 warnings 中说明“预算用尽，答案可能不完整”。"
CONVERT_PROMPT = "请把你上面的回答整理为一个 JSON 对象，符合要求的 Schema。只输出 JSON，不要输出其他内容。"
FALLBACK_BUDGET_TEXT = "未能在预算内完成"
BUDGET_WARNING = "预算已用尽，答案仅基于已获取的信息，可能不完整"
SANITIZED_WARNING = "已删除无效引用，部分陈述未找到原文依据"

SUBMIT_ACK_OK = '{"ok":true}'
SUBMIT_ACK_FAIL = '{"ok":false,"error":"答案未通过校验"}'
SUBMIT_ACK_PUBLISH_FAILED = '{"ok":false,"error":"最终 JSON 持久化失败"}'

ARG_SUMMARY_CHARS = 200


def _summ(value: Any, limit: int = ARG_SUMMARY_CHARS) -> str:
    s = value if isinstance(value, str) else repr(value)
    return s if len(s) <= limit else s[:limit] + "…"


def _submit_ack(call_ids: list[str], content: str) -> list[dict[str, Any]]:
    """为 submit_answer 的每个 tool_call 生成成对的 role=tool 消息，保持协议完整。"""
    return [
        Message(role="tool", tool_call_id=cid, name=SUBMIT_ANSWER, content=content).model_dump()
        for cid in call_ids
    ]


def _format_validation_error(e: ValidationError) -> list[str]:
    return [f"{'.'.join(str(x) for x in err['loc']) or '<root>'}: {err['msg']}" for err in e.errors()[:8]]


class AgentRuntime:
    def __init__(
        self,
        config: AgentConfig,
        model: ModelClient,
        registry: ToolRegistry,
        tracer: Tracer,
        checkpointer: BaseCheckpointSaver[Any] | None = None,
        result_sink: AgentResultSink | None = None,
        context_injector: AgentContextInjector | None = None,
        image_resolver: ImageResolver | None = None,
        stream: StreamCallback | None = None,
    ) -> None:
        self.config = config
        self.model = model
        self.registry = registry
        self.tracer = tracer
        self.result_sink = result_sink
        self.context_injector = context_injector
        self.image_resolver = image_resolver
        self.stream = stream
        self._assembler = config.get_assembler()
        self._submit_schema = ToolSchema(
            name=SUBMIT_ANSWER,
            description="提交最终答案。作答时必须调用此工具，参数必须符合 Schema；引用只能使用工具结果中出现过的块 ID。",
            parameters=compact_json_schema(config.answer_model.model_json_schema()),
        )
        self._graph = self._build_graph().compile(checkpointer=checkpointer or InMemorySaver())

    # ================================================================ 图

    def _build_graph(self) -> StateGraph[AgentState]:
        g: StateGraph[AgentState] = StateGraph(AgentState)
        g.add_node("assemble", self._assemble)
        g.add_node("call_model", self._call_model)
        g.add_node("execute_tools", self._execute_tools)
        g.add_node("force_finalize", self._force_finalize)
        g.add_node("validate", self._validate)
        g.add_edge(START, "assemble")
        g.add_edge("assemble", "call_model")
        g.add_conditional_edges(
            "call_model",
            self._route_after_model,
            {"tools": "execute_tools", "answer": "validate", "finalize": "force_finalize", "error": END},
        )
        g.add_conditional_edges(
            "execute_tools",
            self._route_after_tools,
            {"continue": "assemble", "finalize": "force_finalize", "answer": "validate"},
        )
        g.add_edge("force_finalize", "validate")
        g.add_conditional_edges("validate", self._route_after_validate, {"done": END, "retry": "assemble"})
        return g

    @staticmethod
    def _route_after_model(state: AgentState) -> str:
        return state["route"] or "error"

    @staticmethod
    def _route_after_tools(state: AgentState) -> str:
        return state["route"] or "continue"

    @staticmethod
    def _route_after_validate(state: AgentState) -> str:
        return state["route"] or "done"

    # ================================================================ 对外接口

    def _graph_config(self, thread_id: str) -> RunnableConfig:
        budget = self.config.budget
        return {
            "configurable": {"thread_id": thread_id},
            # 每步最多 3 个节点，再加 finalize / validate / 重答的余量
            "recursion_limit": budget.max_steps * 3 * (self.config.max_validation_retries + 1) + 20,
        }

    async def run(
        self,
        user_input: str | list[ContentPart],
        ctx: ToolContext,
        *,
        thread_id: str | None = None,
    ) -> AgentRunResult:
        """启动一次运行。

        ``thread_id`` 是 LangGraph checkpoint 的线程键，默认等于 ``ctx.run_id``（单次运行、
        无跨轮历史）。多轮对话场景由宿主层传入会话级 ``thread_id``（如 conversation_id），
        使同一线程内的所有 run 共享累积的历史消息；此时每轮 ``run_id`` 必须不同。
        """
        tid = thread_id or ctx.run_id
        model_session, model_thread = affinity_ids(
            ctx.user_id, "session:" + ctx.session_id if ctx.session_id else "thread:" + tid, tid
        )
        ctx = ctx.model_copy(
            update={
                "model_session_id": ctx.model_session_id or model_session,
                "model_thread_id": ctx.model_thread_id or model_thread,
            }
        )
        cfg = self._graph_config(tid)
        snap = await self._graph.aget_state(cfg)
        # 防御：thread 有未完成的 pending 节点时，新 run 会从断点续跑旧流程，
        # 新输入追加到悬空 tool-call 之后（违反成对协议）。必须先 resume() 或清理该 thread。
        if snap.next:
            raise RuntimeError(
                f"thread_id={tid} 有未完成的运行（pending: {sorted(snap.next)}）；"
                "请先 resume() 续跑或删除该 thread 的 checkpoint 后再发起新运行"
            )
        # 拒绝「同一 thread 下 run_id 重复」：遍历该 thread 的全部 checkpoint 历史，而不只看最后一个
        # （多轮对话时最后一个 checkpoint 的 run_id 是上一轮的，只查它会漏掉更早轮次的重复）。
        seen_run_ids: set[str] = set()
        async for checkpoint in self._graph.aget_state_history(cfg):
            values = checkpoint.values
            if isinstance(values, dict) and isinstance(values.get("run_id"), str):
                seen_run_ids.add(values["run_id"])
        if ctx.run_id in seen_run_ids:
            raise ValueError(f"run_id={ctx.run_id} 已有检查点；新运行请使用新的 run_id，恢复请使用 resume()")
        state = initial_state(ctx.run_id, user_input, ctx.model_dump())
        # 本轮 user 输入作为历史的第一条消息进入 checkpoint，使后续轮次能看到完整对话。
        state["messages"] = [Message(role="user", content=user_input).model_dump()]
        return await self._execute(state, ctx, resumed=False, thread_id=tid)

    async def resume(self, ctx: ToolContext, *, thread_id: str | None = None) -> AgentRunResult:
        """从 checkpointer 中 `thread_id` 的最后一个检查点继续执行（进程中断后恢复）。

        ``thread_id`` 默认等于 ``ctx.run_id``（单次运行场景）；多轮会话场景由宿主层传入
        会话级 ``thread_id``。已经结束的运行直接返回结果；耗时预算从恢复时刻重新计算。
        """
        tid = thread_id or ctx.run_id
        model_session, model_thread = affinity_ids(
            ctx.user_id, "session:" + ctx.session_id if ctx.session_id else "thread:" + tid, tid
        )
        ctx = ctx.model_copy(
            update={
                "model_session_id": ctx.model_session_id or model_session,
                "model_thread_id": ctx.model_thread_id or model_thread,
            }
        )
        cfg = self._graph_config(tid)
        snap = await self._graph.aget_state(cfg)
        values = snap.values
        if not isinstance(values, dict) or not values:
            raise KeyError(f"没有 thread_id={tid} 的检查点，无法恢复")
        state = cast(AgentState, values)
        if not snap.next:  # 已经结束
            return self._to_result(state, 0)
        state["ctx"] = {
            **state["ctx"],
            "model_session_id": ctx.model_session_id,
            "model_thread_id": ctx.model_thread_id,
        }
        await self._graph.aupdate_state(cfg, {"started_at": time.time(), "ctx": state["ctx"]})
        return await self._execute(state, ctx, resumed=True, thread_id=tid)

    async def _execute(
        self, state: AgentState | None, ctx: ToolContext, *, resumed: bool, thread_id: str
    ) -> AgentRunResult:
        run_id = ctx.run_id
        budget = self.config.budget
        graph_config = self._graph_config(thread_id)
        user_input = user_input_text(state) if state is not None else ""
        self.tracer.event(
            run_id,
            "run_start",
            {
                "agent": self.config.name,
                "trace_id": ctx.trace_id,
                "parent_run_id": ctx.parent_run_id,
                "scope_id": ctx.scope_id,
                "user_id": ctx.user_id,
                "user_input": _summ(user_input),
                "budget": budget.model_dump(),
                "resumed": resumed,
            },
        )
        started = time.perf_counter()
        final_state: AgentState
        fallback = state if state is not None else initial_state(run_id, user_input, ctx.model_dump())
        try:
            async with asyncio.timeout(budget.max_wall_time_s + 30):
                final_state = cast(AgentState, await self._graph.ainvoke(state, graph_config))
        except TimeoutError:
            self.tracer.event(run_id, "cancelled", {"reason": "wall_time_exceeded"})
            final_state = await self._last_state(graph_config, fallback)
            final_state["stop_reason"] = STOP_ERROR
            final_state["error"] = f"运行超时（>{budget.max_wall_time_s + 30:.0f}s）"
            final_state["final"] = None
        except asyncio.CancelledError:
            self.tracer.event(run_id, "cancelled", {"reason": "cancelled"})
            raise
        except NodeCancelledError:
            # LangGraph 把节点内的取消包装为 NodeCancelledError；恢复为取消语义，
            # 让调用方与检查点都保持“可恢复”，而不是最终失败。
            self.tracer.event(run_id, "cancelled", {"reason": "cancelled"})
            raise asyncio.CancelledError() from None
        except Exception as exc:  # noqa: BLE001 - 节点异常必须变成显式运行失败
            error = f"运行异常：{type(exc).__name__}: {exc}"
            self.tracer.event(run_id, "run_failed", {"error": _summ(error)})
            final_state = await self._last_state(graph_config, fallback)
            final_state["stop_reason"] = STOP_ERROR
            final_state["error"] = error
            final_state["final"] = None

        result = self._to_result(final_state, int((time.perf_counter() - started) * 1000))
        self.tracer.event(
            run_id,
            "run_end",
            {
                "stop_reason": result.stop_reason,
                "steps": result.steps,
                "model_calls": result.model_calls,
                "tool_calls": result.tool_calls,
                "usage": result.usage.model_dump(),
                "elapsed_ms": result.elapsed_ms,
                "error": result.error,
                "warnings": result.warnings,
                "published": result.published,
            },
        )
        return result

    async def _last_state(self, graph_config: RunnableConfig, fallback: AgentState) -> AgentState:
        try:
            snap = await self._graph.aget_state(graph_config)
            values = snap.values
            if isinstance(values, dict) and values:
                return cast(AgentState, values)
        except Exception:  # noqa: BLE001 - 只用于超时后的尽力恢复
            pass
        return fallback

    def _to_result(self, s: AgentState, elapsed_ms: int) -> AgentRunResult:
        final = s.get("final")
        if final is None:
            final = self._fallback_answer(s.get("error") or FALLBACK_BUDGET_TEXT, list(s.get("warnings", [])))
        return AgentRunResult(
            run_id=s["run_id"],
            answer=final,
            stop_reason=s.get("stop_reason") or STOP_ERROR,
            steps=s["steps"],
            model_calls=s["model_calls"],
            tool_calls=s["tool_calls"],
            usage=Usage.model_validate(s["usage"]),
            seen_refs=sorted(set(s.get("seen_refs", []))),
            warnings=list(s.get("warnings", [])),
            error=s.get("error"),
            elapsed_ms=elapsed_ms,
            published=bool(s.get("published", False)),
        )

    # ================================================================ 节点

    async def _assemble(self, state: AgentState) -> dict[str, Any]:
        prepare = getattr(self.config.toolset, "prepare", None)
        capabilities = prepare(state) if prepare else state.get("capability_state", {})
        current: AgentState = {**state, "capability_state": capabilities}
        prompt_messages = self._assembler.build(current)
        shared_cursor = state.get("shared_event_cursor", 0)
        if self.context_injector is not None:
            injected = await self.context_injector.load(current)
            prompt_messages.extend(injected.messages)
            shared_cursor = max(shared_cursor, injected.shared_event_cursor)
        prompt = [m.model_dump() for m in prompt_messages]
        last_for = getattr(self._assembler, "last_for", None)
        assembled = (
            last_for(state["run_id"]) if callable(last_for) else getattr(self._assembler, "last", None)
        )
        if assembled:
            capabilities["prompt_disclosed"] = [
                {"name": d.name, "level": d.level, "tokens": d.tokens} for d in assembled.disclosed
            ]
        return {
            "prompt": prompt,
            "route": None,
            "capability_state": capabilities,
            "shared_event_cursor": shared_cursor,
        }

    async def _call_model(self, state: AgentState) -> dict[str, Any]:
        reason = self.config.budget.exhausted_reason(state)
        if reason is not None:
            self.tracer.event(
                state["run_id"], "budget_exhausted", {"reason": reason, "where": "before_model"}
            )
            return {"route": "finalize", "budget_exhausted": True}

        tools = self.config.toolset.tools_for(state)
        prompt = [Message.model_validate(m) for m in state["prompt"]]
        req = self._request(prompt, [t.spec.to_schema() for t in tools] + [self._submit_schema])
        updates: dict[str, Any] = {"steps": state["steps"] + 1}
        try:
            resp = await self._chat(state, req, updates, phase="agent")
        except ModelError as e:
            return {**updates, **self._error_update(state, f"模型调用失败：{type(e).__name__}: {e}")}

        record = getattr(self.config.toolset, "record", None)
        if record:
            observed: AgentState = {**state, "pending_calls": [c.model_dump() for c in resp.tool_calls]}
            try:
                await record(observed)
            except Exception as exc:  # noqa: BLE001 - 观测写入失败不能打断已完成模型调用
                self.tracer.event(
                    state["run_id"],
                    "capability_record_failed",
                    {"error": _summ(f"{type(exc).__name__}: {exc}")},
                )

        assistant = Message(
            role="assistant",
            content=resp.content,
            tool_calls=resp.tool_calls,
            response_items=resp.response_items,
        )
        updates["messages"] = [assistant.model_dump()]
        submit_calls = [c for c in resp.tool_calls if c.name == SUBMIT_ANSWER]
        other_calls = [c for c in resp.tool_calls if c.name != SUBMIT_ANSWER]
        submission: dict[str, Any] | None = None
        if submit_calls:
            first = submit_calls[0]
            submission = {
                "source": "tool",
                "arguments": first.arguments,
                "arguments_error": first.arguments_error,
                "call_ids": [c.id for c in submit_calls],
            }

        if other_calls:
            return {
                **updates,
                "pending_calls": [c.model_dump() for c in other_calls],
                "submission": submission,
                "route": "tools",
            }
        if submission is not None:
            return {**updates, "submission": submission, "route": "answer"}

        # 纯文本：再发起 1 次结构化请求，把文本转为 answer_model
        text = (resp.content or "").strip()
        if not text:
            return {**updates, "submission": {"source": "empty"}, "route": "answer"}
        convert_req = self._request(
            [*prompt, assistant, Message(role="user", content=CONVERT_PROMPT)],
            [],
            response_schema=self.config.answer_model,
        )
        try:
            converted = await self._chat(state, convert_req, updates, phase="convert")
        except SchemaViolation as e:
            err = f"结构化转换失败（已重试 1 次）：{'; '.join(e.errors[:5])}"
            return {**updates, **self._error_update(state, err, draft=text)}
        except ModelError as e:
            return {
                **updates,
                **self._error_update(state, f"结构化转换调用失败：{type(e).__name__}: {e}", draft=text),
            }
        parsed = converted.parsed
        if parsed is None:
            return {**updates, **self._error_update(state, "结构化转换没有返回解析结果", draft=text)}
        return {**updates, "submission": {"source": "text", "parsed": parsed.model_dump()}, "route": "answer"}

    async def _execute_tools(self, state: AgentState) -> dict[str, Any]:
        calls = [ToolCall.model_validate(c) for c in state["pending_calls"]]
        ctx = ToolContext.model_validate(state["ctx"])
        import copy

        ctx.capability_state = copy.deepcopy(state.get("capability_state", {}))
        if self.stream is not None:
            # 执行副本：工具可通过 ctx.stream 发射事件（如子 agent 探索的代理回调）。
            # 与 _resolve_images 同模式——只改本次执行的副本，state["ctx"] 原样保留，
            # 回调对象绝不进入 checkpoint（字段本身 exclude=True）。
            ctx = ctx.model_copy(update={"stream": self.stream})
        allowed = {t.spec.name for t in self.config.toolset.tools_for(state)}
        remaining = max(0, self.config.budget.max_tool_calls - state["tool_calls"])
        to_run, skipped = calls[:remaining], calls[remaining:]

        results: list[ToolResult] = list(
            await asyncio.gather(*(self._invoke_tool(state["run_id"], ctx, c, allowed) for c in to_run))
        )
        results += [ToolResult(ok=False, error="budget exhausted: 工具调用次数已达上限") for _ in skipped]
        loaded = ctx.capability_state.get("loaded", {})
        for c, result in zip(to_run, results, strict=False):
            if result.ok:
                for name in loaded:
                    index = getattr(self.config.toolset, "index", None)
                    capability = index.entries.get(name) if index else None
                    if capability and c.name in capability.tools:
                        loaded[name] = state["steps"]

        messages = [
            Message(role="tool", tool_call_id=c.id, name=c.name, content=r.to_message_content()).model_dump()
            for c, r in zip(calls, results, strict=True)
        ]
        # load_image 的结果需要以图像形式进入上下文。role=tool 只能是字符串，
        # 因此紧跟一条 user 消息携带 ImagePart（只存 blob_ref，发请求前才解析为字节）。
        images = [
            img for c, r in zip(calls, results, strict=True) if (img := image_from_tool_result(c.name, r))
        ]
        if images:
            messages.append(
                Message(
                    role="user",
                    content=[
                        TextPart(text=f"已加载 {len(images)} 张图像，对应上方工具返回的图像结果。"),
                        *images,
                    ],
                ).model_dump()
            )
        refs = [ref for r in results if r.ok for ref in r.refs]
        new_state: AgentState = {**state, "tool_calls": state["tool_calls"] + len(to_run)}
        if self.stream is not None:
            for c, r in zip(calls, results, strict=True):
                self.stream.on_tool_end(c, ok=r.ok, refs_count=len(r.refs))

        route = "continue"
        if state["submission"] is not None:
            route = "answer"  # 同一轮既有 submit_answer 又有其他工具：先执行工具，再校验答案
        else:
            reason = f"tool_calls: {len(skipped)} 个调用因超出上限未执行" if skipped else None
            reason = reason or self.config.budget.exhausted_reason(new_state)
            if reason is not None:
                self.tracer.event(
                    state["run_id"], "budget_exhausted", {"reason": reason, "where": "after_tools"}
                )
                route = "finalize"
        return {
            "capability_state": ctx.capability_state,
            "messages": messages,
            "seen_refs": refs,
            "tool_calls": new_state["tool_calls"],
            "pending_calls": [],
            "route": route,
            "budget_exhausted": route == "finalize" or state["budget_exhausted"],
        }

    async def _force_finalize(self, state: AgentState) -> dict[str, Any]:
        prompt = [*self._assembler.build(state), Message(role="user", content=FINALIZE_PROMPT)]
        req = self._request(prompt, [self._submit_schema])
        updates: dict[str, Any] = {
            "budget_exhausted": True,
            "messages": [Message(role="user", content=FINALIZE_PROMPT).model_dump()],
        }
        warnings = [*state["warnings"], BUDGET_WARNING]
        try:
            resp = await self._chat(
                state, req, updates, phase="force_finalize"
            )  # 不受 max_model_calls 限制，但计数
        except ModelError as e:
            warnings.append(f"强制作答调用失败：{type(e).__name__}: {e}")
            resp = None

        submission: dict[str, Any]
        submit = next((c for c in resp.tool_calls if c.name == SUBMIT_ANSWER), None) if resp else None
        if resp is not None:
            assistant = Message(role="assistant", content=resp.content, tool_calls=resp.tool_calls)
            updates["messages"] = [*updates["messages"], assistant.model_dump()]
        if submit is not None:
            submission = {
                "source": "forced",
                "arguments": submit.arguments,
                "arguments_error": submit.arguments_error,
                "call_ids": [submit.id],
            }
        else:
            submission = {
                "source": "fallback",
                "parsed": self._fallback_answer(FALLBACK_BUDGET_TEXT, warnings),
            }
        return {
            **updates,
            "submission": submission,
            "warnings": warnings,
            "stop_reason": STOP_BUDGET_EXHAUSTED,
        }

    async def _validate(self, state: AgentState) -> dict[str, Any]:
        sub = state["submission"] or {"source": "empty"}
        source = sub.get("source")
        warnings = list(state["warnings"])
        exhausted = state["budget_exhausted"]
        base_stop = STOP_BUDGET_EXHAUSTED if exhausted else None
        call_ids = [str(cid) for cid in sub.get("call_ids", [])]

        if source == "fallback":
            self.tracer.event(state["run_id"], "validation", {"source": source, "ok": False, "issues": []})
            return {
                "final": sub["parsed"],
                "stop_reason": STOP_BUDGET_EXHAUSTED,
                "route": "done",
                "warnings": warnings,
            }

        answer: BaseModel | None = None
        issues: list[str] = []
        if source == "empty":
            issues = ["模型没有给出答案：请调用 submit_answer 提交答案"]
        elif sub.get("arguments_error"):
            issues = [f"submit_answer 的参数不是合法 JSON：{sub['arguments_error']}"]
        else:
            try:
                raw = sub["parsed"] if "parsed" in sub else sub.get("arguments", {})
                answer = self.config.answer_model.model_validate(raw)
            except ValidationError as e:
                issues = ["submit_answer 参数不符合 Schema：" + "; ".join(_format_validation_error(e))]
        if answer is not None:
            for v in self.config.validators:
                issues.extend(v.validate(answer, state))

        retries = state["validation_retries"]
        can_retry = bool(issues) and retries < self.config.max_validation_retries and not exhausted
        self.tracer.event(
            state["run_id"],
            "validation",
            {
                "source": source,
                "ok": not issues,
                "issues": issues,
                "retry": can_retry,
                "attempt": retries + 1,
            },
        )
        # submit_answer 不经过 _execute_tools；它的 on_tool_end 在校验完成时触发
        if self.stream is not None and call_ids:
            for cid in call_ids:
                self.stream.on_tool_end(ToolCall(id=cid, name=SUBMIT_ANSWER), ok=not issues, refs_count=0)

        if can_retry:
            feedback: list[dict[str, Any]] = [
                Message(
                    role="tool",
                    tool_call_id=cid,
                    name=SUBMIT_ANSWER,
                    content=SUBMIT_ACK_FAIL,
                ).model_dump()
                for cid in call_ids
            ]
            feedback.append(
                Message(
                    role="user",
                    content="答案未通过校验：\n- "
                    + "\n- ".join(issues)
                    + "\n请修正后重新调用 submit_answer 提交。",
                ).model_dump()
            )
            return {
                "messages": feedback,
                "validation_retries": retries + 1,
                "submission": None,
                "route": "retry",
            }

        if answer is None:
            warnings.extend(issues)
            final = self._fallback_answer("未能给出符合格式的答案", warnings)
            return {
                "messages": _submit_ack(call_ids, SUBMIT_ACK_FAIL),
                "final": final,
                "stop_reason": base_stop or STOP_VALIDATION_FAILED,
                "warnings": warnings,
                "route": "done",
            }

        if issues:
            for v in self.config.validators:
                if isinstance(v, AnswerSanitizer):
                    cleaned = v.sanitize(answer, state)
                    if cleaned is not answer and SANITIZED_WARNING not in warnings:
                        warnings.append(SANITIZED_WARNING)
                    answer = cleaned
            warnings.extend(issues)
        stop = base_stop or (STOP_VALIDATION_FAILED if issues else STOP_ANSWERED)
        final = self._merge_warnings(answer, warnings)
        ack = _submit_ack(call_ids, SUBMIT_ACK_OK if not issues else SUBMIT_ACK_FAIL)
        if not issues and self.result_sink is not None:
            try:
                await self.result_sink.publish(final, state)
                self.tracer.event(
                    state["run_id"],
                    "result_published",
                    {
                        "session_id": state.get("ctx", {}).get("session_id"),
                        "task_id": state.get("ctx", {}).get("task_id"),
                    },
                )
            except Exception as exc:  # noqa: BLE001 - 持久化失败必须变成显式运行结果
                error = f"最终 JSON 持久化失败：{type(exc).__name__}: {exc}"
                failed_warnings = [*warnings, error]
                self.tracer.event(state["run_id"], "result_publish_failed", {"error": _summ(error)})
                return {
                    "messages": _submit_ack(call_ids, SUBMIT_ACK_PUBLISH_FAILED),
                    "final": self._merge_warnings(answer, failed_warnings),
                    "stop_reason": STOP_ERROR,
                    "error": error,
                    "warnings": failed_warnings,
                    "route": "done",
                }
            return {
                "messages": ack,
                "final": final,
                "stop_reason": stop,
                "warnings": warnings,
                "route": "done",
                "published": True,
            }
        return {
            "messages": ack,
            "final": final,
            "stop_reason": stop,
            "warnings": warnings,
            "route": "done",
        }

    # ================================================================ 辅助

    def _request(
        self,
        messages: list[Message],
        tools: list[ToolSchema],
        *,
        response_schema: type[BaseModel] | None = None,
    ) -> ChatRequest:
        return ChatRequest(
            messages=messages,
            tools=tools,
            response_schema=response_schema,
            temperature=self.config.temperature,
            max_tokens=self.config.max_tokens,
            timeout_s=self.config.model_timeout_s,
        )

    async def _resolve_images(self, state: AgentState, req: ChatRequest) -> ChatRequest:
        """把请求里所有带 ``blob_ref`` 的图像解析为 ``data_b64``，返回新的请求对象。

        只替换发给模型的请求副本；state / checkpoint 里的 ``blob_ref`` 原样保留，不进入图像字节。
        没有配置 resolver 且请求里确有未解析图像时，由网关显式报错，不静默丢弃。
        """
        if self.image_resolver is None:
            return req
        resolver = self.image_resolver
        changed = False
        out: list[Message] = []
        for m in req.messages:
            if not isinstance(m.content, list) or not any(
                isinstance(p, ImagePart) and p.blob_ref for p in m.content
            ):
                out.append(m)
                continue
            parts: list[ContentPart] = []
            for p in m.content:
                if isinstance(p, ImagePart) and p.blob_ref and not p.data_b64:
                    try:
                        parts.append(await resolver.resolve(p, state))
                    except Exception as exc:  # noqa: BLE001 - 解析失败必须变成显式的模型调用失败
                        raise ModelError(
                            f"图像 {p.blob_ref[:12]}… 解析失败：{type(exc).__name__}: {exc}"
                        ) from exc
                    changed = True
                else:
                    parts.append(p)
            out.append(m.model_copy(update={"content": parts}))
        return req.model_copy(update={"messages": out}) if changed else req

    async def _chat(
        self, state: AgentState, req: ChatRequest, updates: dict[str, Any], *, phase: str
    ) -> ChatResponse:
        """调用模型并把计数、usage、追踪事件写入 updates。异常向上抛出（计数仍记录）。

        有 stream 回调且模型实现 chat_stream 时走流式：边消费边回调 on_token /
        on_tool_start，流末的 final ChatResponse 与非流式完全等价（usage 累计、
        tracer 事件读取同一组字段）。结构化请求（convert 阶段）不走流式，
        避免 SchemaViolation 修复重试造成 token 重复。
        """
        req = req.model_copy(
            update={
                "session_id": state["ctx"].get("model_session_id"),
                "thread_id": state["ctx"].get("model_thread_id"),
                "prompt_cache_key": state["ctx"].get("model_session_id"),
            }
        )
        model_calls = updates.get("model_calls", state["model_calls"]) + 1
        updates["model_calls"] = model_calls
        started = time.perf_counter()
        try:
            resolved = await self._resolve_images(state, req)
            chat_stream = getattr(self.model, "chat_stream", None)
            if self.stream is not None and chat_stream is not None and req.response_schema is None:
                resp: ChatResponse | None = None
                async for ev in chat_stream(resolved, task=self.config.task):
                    if ev.type == "delta":
                        self.stream.on_token(ev.text)
                    elif ev.type == "final":
                        resp = ev.response
                if resp is None:
                    raise ModelBadResponse("模型流缺少 final 事件")
            else:
                resp = await self.model.chat(resolved, task=self.config.task)
            if self.stream is not None:
                # on_tool_start 基于最终响应统一触发（流式/非流式/退化路径对称），
                # 保证每个 on_tool_end 都有对应的 on_tool_start。
                for c in resp.tool_calls:
                    self.stream.on_tool_start(c)
        except ModelError as e:
            self.tracer.event(
                state["run_id"],
                "model_call",
                {
                    "phase": phase,
                    "task": self.config.task,
                    "ok": False,
                    "error": _summ(f"{type(e).__name__}: {e}"),
                    "latency_ms": int((time.perf_counter() - started) * 1000),
                    "structured": req.response_schema is not None,
                },
            )
            raise
        usage = Usage.model_validate(updates.get("usage", state["usage"])) + resp.usage
        updates["usage"] = usage.model_dump()
        self.tracer.event(
            state["run_id"],
            "model_call",
            {
                "phase": phase,
                "task": self.config.task,
                "model": resp.model,
                "ok": True,
                "input_tokens": resp.usage.input_tokens,
                "output_tokens": resp.usage.output_tokens,
                "cached_tokens": resp.usage.cached_tokens,
                "cached_tokens_reported": resp.usage.cached_tokens_reported,
                "request_identity": resp.request_identity,
                "latency_ms": resp.latency_ms or int((time.perf_counter() - started) * 1000),
                "tool_calls": [c.name for c in resp.tool_calls],
                "structured": req.response_schema is not None,
                "content": _summ(resp.content or ""),
            },
        )
        return resp

    async def _invoke_tool(
        self, run_id: str, ctx: ToolContext, call: ToolCall, allowed: set[str]
    ) -> ToolResult:
        started = time.perf_counter()
        result = await self.registry.invoke(ctx, call, allowed=allowed)
        self.tracer.event(
            run_id,
            "tool_call",
            {
                "name": call.name,
                "call_id": call.id,
                "args": call.raw_arguments if call.arguments_error else call.arguments,
                "ok": result.ok,
                "error": result.error,
                "truncated": result.truncated,
                "latency_ms": int((time.perf_counter() - started) * 1000),
                "refs": len(result.refs),
                "output": _summ(result.to_message_content()),
                "artifact_ids": [
                    a["artifact_id"]
                    for a in (result.data or {}).get("artifacts", [])
                    if isinstance(a, dict) and "artifact_id" in a
                ],
                "content_needs_review": (result.data or {}).get("needs_review"),
            },
        )
        return result

    def _error_update(self, state: AgentState, error: str, *, draft: str | None = None) -> dict[str, Any]:
        warnings = [*state["warnings"], error]
        return {
            "stop_reason": STOP_ERROR,
            "error": error,
            "warnings": warnings,
            "final": self._fallback_answer(draft or "运行出错，未能给出答案", warnings),
            "route": "error",
        }

    def _fallback_answer(self, text: str, warnings: list[str]) -> dict[str, Any]:
        """运行时生成的兜底答案；answer_model 不接受时退回通用结构。"""
        raw = {"answer": text, "citations": [], "warnings": list(warnings)}
        try:
            return self.config.answer_model.model_validate(raw).model_dump()
        except ValidationError:
            return raw

    @staticmethod
    def _merge_warnings(answer: BaseModel, warnings: list[str]) -> dict[str, Any]:
        data = answer.model_dump()
        if isinstance(data.get("warnings"), list):
            merged = list(data["warnings"])
            merged.extend(w for w in warnings if w not in merged)
            data["warnings"] = merged
        return data
