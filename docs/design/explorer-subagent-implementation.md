# 子 Agent 自主探索 — 详细实施方案

> 状态：**已实施完成（2026-12-03）**。依据 `docs/design/explorer-subagent.md`（规划定稿）编制并落地；§0.2 的 6 项核验修正均已按本方案执行。验证结果见 `CHANGELOG.md` 对应段（ruff/mypy 全绿、pytest 325 passed，含 `test_explorer.py` 18 项 + `test_pdf_render.py` 5 项）。
>
> 配套：`AGENTS.md`（约束，重点 §2.4 显式失败、§7 上下文、§10 变更约束）、`web/docs/EXPLORER-PLAN.md`（前端契约，本方案 §2.5 的 SSE 事件是它的输入，**前端部分未实现**）。

## 0. 核验结论与必要修正

### 0.1 核验通过的关键锚点（可直接按设计文档实施）

| 设计文档假设 | 核验结果 |
|---|---|
| `RunRow.parent_run_id` / `trace_id` 列已有 | ✅ `persistence/models.py:60-61`，索引 `ix_runs_parent` 已建 |
| runtime `run_start` 已透传 `ctx.parent_run_id` 给 tracer | ✅ `agent/runtime.py:238-251`，`component=payload["agent"]`（tracing/db.py:99）→ 子 run `component="explorer"` 自动成立，**DbTracer 零改动** |
| `AgentRunner` 未注册工具名显式抛错 | ✅ `agent/runner.py:142-147`（`_validated_tool_names`） |
| `ToolResult.refs → seen_refs → CitationValidator` 链路 | ✅ runtime `_execute_tools` L479 聚合 refs → state.seen_refs（Annotated add）→ validators.py 比对 |
| `_resolve_images` 的"请求副本、state 原样"模式可模仿 | ✅ runtime.py:701-731 |
| `Services.runner` 惰性 async 方法可作 provider | ✅ services.py:193-207 |
| 非流式分支无 stream 参数 | ✅ conversations.py:242-249 |
| `AgentConfig.answer_model` 字段已有，runtime 全部经 `self.config.answer_model` 消费 | ✅ config.py:21；runtime.py:125/420/572/841 |

### 0.2 对设计文档的必要修正（编码时以本节为准）

1. **explorer AgentDefinition 不得进 `DEFAULT_AGENTS`（依赖方向）**。
   设计文档 §5 要求写入 `agent/runner.py` 的 `DEFAULT_AGENTS`，但其 `answer_model=ExploreFindings` 定义在 `documents/explorer.py`，`agent/runner.py` 势必 import documents → 违反 AGENTS.md §3（低层不得依赖宿主业务层）。
   **修正**：`AgentDefinition` 的 explorer 定义放 `documents/explorer.py`（documents → agent 方向合法）；`AgentRunner.__init__` 新增 `agents: Mapping[str, AgentDefinition] | None` 注入合并；`Services.runner()` 构造时传入（services 单向指向各层，合法）。`doc_qa` 先例不动（其 prompt 文本提及工具名不构成 import）。

2. **`CitationValidator` 无需任何改动**。`validators.py:16-17` 已有 `isinstance(answer, AgentAnswer)` 守卫：非 AgentAnswer 直接跳过。`answer_model=ExploreFindings` 时子 agent 侧不做引用校验（引用闭环在主 agent 侧：`explore_document` 的 `ToolResult.refs` → 主 run seen_refs → 主答案 citations 校验），设计文档 §7 的闭环链路不变、更简单。

3. **`side_effect="internal"` 不存在**。`tools/protocol.py:19` 的 `SideEffect = Literal["read","compute","write_fact","external_model"]`。`explore_document` 触发嵌套模型调用 → 用 `external_model`。

4. **findings 原文无法经 tracer 落库（summarize 截断 + run_end 不写 answer）**。
   `tracing/db.py:81` 对**所有**事件 payload 先过 `summarize()` 截断长字符串；`run_end` 分支（L115-128）只写 `{"warnings","published"}`。设计文档 §9"children 端点返回 findings 原文"的数据源不存在。
   **修正**：`explore_document` 成功后**直接 UPDATE explorer 子 run 行**（工具工厂已持 `db`，与 `document_tools(db, blobs_for)` 同先例）：`outputs = {**outputs, "findings": findings_dict, "explore_id": ...}`。时序安全：子 `runner.run` 尾部已 `_flush_tracer()`（runner.py:299），run_end 行先落库，工具再读改写。findings 随 7 天清理该行时自然删除（与"清理后只保留主回答结论"一致）。步骤文本维持 summarize 摘要（回看是过程浏览，可接受，不为业务改框架）。

5. **`StreamCallback` "默认空实现"的落地方式**：Python Protocol 无法给未继承它的类提供默认方法体；现有实现类仅两个（`api/conversations.py:72` `_QueueStreamCallback`、`tests/unit/test_streaming.py:245` Fake），均未显式继承。
   **修正**：Protocol 新增 5 方法**带空方法体**（非 `...`）；两个实现类加显式继承声明 `class _QueueStreamCallback(StreamCallback):`——既有行为零改动，新增方法按需覆盖。mypy 结构匹配由此通过。

6. **`parent_run_id` / `trace_id` 无需触碰 runtime**。`ToolContext.parent_run_id` 字段已有（protocol.py:69），仅 `AgentRunner.run/resume`（runner.py:286-293）构造 ctx 时未接收——新增两个关键字参数即可，runtime / tracer 零改动（改动面小于设计文档 §7 表述）。

### 0.3 实施不变量（每个任务的测试都要锁死）

- 主会话 checkpoint **不含任何探索消息**（子 run 独立 `thread_id`）；
- `ToolContext.stream` **不进 checkpoint**（`exclude=True` + `_execute_tools` 执行副本，state 原样）；
- 引用闭环：`ExploreFindings.findings[].ref` ⊆ `explore_document` 的 `ToolResult.refs` → 主 run `seen_refs`；
- explorer 工具集结构性不含 `explore_document`（无递归）；
- 探索结束（成功/失败/异常）即删子 thread checkpoint；
- 一切失败显式 `ok=false`（预算尽 / 校验失败 / runtime 异常 / 未绑定文档 / origin 缺失），绝不静默降级为成功。

## 1. 实施顺序与依赖

```text
T1 tools/pdf_render.py（渲染共享实现）──┐
T2 documents/tools.py 三工具 ◄────────┘（依赖 T1）
T3 agent 层五项框架改动（与 T1/T2 并行）
T4 documents/explorer.py（依赖 T2+T3）
T5 api/conversations.py SSE 转发（依赖 T3 契约，可与 T4 并行）
T6 children 端点 + 7 天清理（依赖 T4 落库契约）
T7 测试补全 → T8 全量门禁 + 文档同步
```

建议提交粒度：T1+T2 一个提交；T3 一个提交；T4+T5 一个提交；T6 一个提交。每个提交过 `ruff format/check` + `mypy` + 相关单测。

---

## 2. 任务详案

### T1 `drugpaper/tools/pdf_render.py` — 渲染共享实现（P0）

**来源**：`skills/pdf_pages/scripts/pdf_ops.py` 整体移植（**复制**，Skill 冻结快照 P0 不动，P1 统一共源）。保留：`_open_document`、`_validate_pages`、`_zoom`、`_page_longest_pt`、`_jpeg`、`render_pages`（1-based 页码）、`stitch_pages`（≤4 页 2×2）、`MAX_STITCH_PAGES=4`、`RenderedImage`、`StitchedSheet`。模块 docstring 保持"无业务语义"。

**验收**（`tests/unit/test_pdf_render.py` 新增，用 PyMuPDF 生成 2 页内存 PDF）：
- single 渲染返回 JPEG 魔数 `b"\xff\xd8"`；
- `>4` 页、空 pages、重复页、越界页、非 PDF、加密 → `ValueError`（消息明确）；
- grid 拼接 `columns/rows` 正确（3 页 → 2 列 2 行）。

### T2 `drugpaper/documents/tools.py` — 三个 scope 工具（P0）

与 `search_document` 同居、同模式（scope 前置校验、`@tool` 装饰、`document_tools(db, blobs_for)` 工厂内注册）。

**layout 读取**（三个工具共用，按 `blob_ref` 内容寻址缓存）：

```python
_LAYOUT_CACHE: dict[str, list[dict[str, Any]]] = {}
_LAYOUT_CACHE_MAX = 16

async def _load_layout(blobs: BlobStore, files: list[dict[str, Any]]) -> list[dict[str, Any]]:
    entry = _find_by_suffix(files, "_layout.json")   # 与 service.py:110 同逻辑（本文件内复制小函数）
    blob_ref = entry.get("blob_ref") if isinstance(entry, dict) else None
    if not blob_ref:
        raise DocumentToolError("解析产物缺少 *_layout.json")   # 工具内转 ok=False
    if blob_ref not in _LAYOUT_CACHE:
        raw = await blobs.get(blob_ref)
        data = orjson.loads(raw)
        pages = data if isinstance(data, list) else data.get("pdf_info", [])  # 兼容两种顶层形态
        _LAYOUT_CACHE[blob_ref] = pages  # FIFO 淘汰，同 _SEGMENT_CACHE 模式
    return _LAYOUT_CACHE[blob_ref]
```

**块文本提取**（MinerU layout 块结构，`type`/`bbox`/`text`/`img_path`/`merged_img_path`，caption 在 `img_caption`/`table_caption` 数组，见 `test_document_viewer.py:65-108` 夹具）：

```python
def _block_text(block: dict[str, Any]) -> str:
    parts = [block.get("text") or ""]
    for key in ("img_caption", "table_caption"):
        for cap in block.get(key) or []:
            if isinstance(cap, dict):
                parts.append(cap.get("text") or "")
    return " ".join(p for p in parts if p).strip()
```

**1. `search_layout`**（`timeout_s=20, max_output_chars=8000, side_effect="read"`）：
- 输入 `{query: str(1-200), page_idx: int | None}`；
- 遍历 `para_blocks`（页可过滤 `page_idx`），`_block_text` 与 query 分词匹配（复用 `_search` 的词命中 + 简单密度打分，命中数上限 8 条）；
- 每命中：`{page_idx, block_type(=type), bbox, text: 摘要≤160, merged_img_path(块为 image_body/table_body 时)}`；
- **`refs = [f"blk:{page_idx}:{i}"]`**（`i` 为页内块序号，与 `search_document` 的 `refs=block_ids`（tools.py:228）同模式——explorer findings 引此才过主 agent CitationValidator）；
- 无命中返回 `ok=True, hits=[], refs=[]`（显式空，不报错）。

**2. `list_figures`**（`timeout_s=10, max_output_chars=4000, side_effect="read"`）：
- 输入 `{page_idx: int | None}`；过滤 `type in ("image_body","table_body")` 的块；
- 返回 `[{page_idx, caption_text(_block_text), merged_img_path or img_path}]`；**`refs=[]`**（路径非稳定对象 ID，模型需 `lookup_figure` 后才有可引用 blob）。

**3. `render_pages`**（`timeout_s=60, max_output_chars=4000, side_effect="compute"`）：
- 输入 `{pages: list[int]（0-based，1-4 页，去重），style: "single"|"grid"}`；
- 前置校验（顺序）：scope 非空 → 文档 `status=parsed` → `_origin.pdf` 存在（`_find_by_suffix(files,"_origin.pdf")`，同 service.py:220 模式）；
- 页码 `+1` 转 1-based 调 T1：single → 每页一 blob；grid → `stitch_pages` 一 blob；
- 产物 `blobs.put(jpeg_bytes, "image/jpeg")`（内容寻址，重复渲染同页自动去重，随文档删除清理——文档 `delete` 的引用计数需确认把渲染产物计入 refs？**否**：渲染 blob 不入文档 refs，是独立内容寻址 blob，与 crop 子图同生命周期语义）；
- 返回 `{pages: [{page_idx(0-based), blob_ref}]}`；**`refs=[blob_ref,...]`**；
- 越界/>4 页/origin 缺失 → `ok=False` 消息明确（§10 失败表）。

**验收**（`tests/unit/test_explorer.py` §12-1/2/3 映射，直接用 `test_document_viewer.py` 的 LAYOUT 夹具与假 parse_result 文件表）：
- search_layout 命中文本块（`blk:{p}:{i}` 稳定）、caption 检索命中图表块带 `merged_img_path`、无命中空、未绑定 scope 拒绝；
- list_figures 按页列出/空页空列表/未绑定拒绝；
- render_pages single/grid/越界/超 4 页/origin 缺失/未 parsed 各显式失败、refs 为真实存在 blob（`blobs.exists` 校验）。

### T3 agent 层框架改动（P0，全部无业务语义）

**3.1 `agent/interfaces.py` — StreamCallback 扩 5 方法（空体）**：

```python
class StreamCallback(Protocol):
    def on_token(self, delta: str) -> None: ...
    def on_tool_start(self, call: ToolCall) -> None: ...
    def on_tool_end(self, call: ToolCall, *, ok: bool, refs_count: int) -> None: ...

    # 子 agent（探索类）事件：默认空实现，宿主按需覆盖（explore_id 贯穿一轮内的多次探索）
    def on_explore_start(self, explore_id: str, query: str) -> None: ...
    def on_explore_token(self, explore_id: str, delta: str) -> None: ...
    def on_explore_tool_start(self, explore_id: str, call_id: str, name: str, args_summary: str) -> None: ...
    def on_explore_tool_end(self, explore_id: str, call_id: str, name: str, ok: bool, refs_count: int) -> None: ...
    def on_explore_end(self, explore_id: str, ok: bool, steps: int, conclusion: str, error: str | None) -> None: ...
```

**3.2 `tools/protocol.py` — `ToolContext` 加 stream 字段**：

```python
    # 流式回调：仅在工具执行的副本上注入（runtime._execute_tools），不进 checkpoint。
    # Any + exclude：Protocol 不可作 pydantic 字段类型；exclude=True 保证 model_dump 无此键。
    stream: Any = Field(default=None, exclude=True)
```

**3.3 `agent/runtime.py` — `_execute_tools` 注入执行副本（L442 后插 2 行）**：

```python
        ctx.capability_state = copy.deepcopy(state.get("capability_state", {}))
        if self.stream is not None:  # 工具执行副本：state["ctx"] 原样，checkpoint 不含回调对象
            ctx = ctx.model_copy(update={"stream": self.stream})
```

（`_invoke_tool` → `registry.invoke(ctx, ...)` → 工具函数 `ctx.stream` 可及；`model_copy` 不走校验，直接携带回调对象。）

**3.4 `agent/runner.py`**：
- `AgentDefinition` 增：`answer_model: type[BaseModel] | None = None`（`_runtime_for` 中 `answer_model=definition.answer_model or AgentAnswer`，替换 runner.py:222 的硬编码）、`optional_scope_tools: list[str] = field(default_factory=list)`（条件注册工具：**未注册的名字静默不开放**；与 `scope_tools` 合并进 ScopeAwareToolset，装配分支改 `elif definition.scope_tools or definition.optional_scope_tools:`，scope 名单 = scope_tools 全量校验 + optional 中已注册的子集过滤）；
- `AgentRunner.__init__` 增 `agents: Mapping[str, AgentDefinition] | None = None`；`self._agents = {**DEFAULT_AGENTS, **(agents or {})}`；`catalog/definitions/run/resume` 四处 `DEFAULT_AGENTS.get` 改 `self._agents.get`；
- `run/resume` 增 `parent_run_id: str | None = None`、`trace_id: str | None = None` 关键字参数，ctx 构造处（runner.py:286-293 / 328-335）透传 `parent_run_id=parent_run_id, trace_id=trace_id or run_id`；
- **doc_qa 定义调整**（runner.py:101-115）：`tools=["load_image", "explore_document"]`；system_prompt 追加："当上下文不足以回答时，调用 explore_document 并给出充分的信息需求描述（信息主题、涉及对象、期望形态）；探索失败时如实说明信息不足并基于有限信息作答，不要编造。"；`budget=Budget(max_steps=8, max_model_calls=12, max_tool_calls=12, max_wall_time_s=600)`（决策 §6：现 180s 必被内部 240s 探索拖垮）。

**3.5 `services.py` — `runner()` 构造注入 explorer 定义**：

```python
        from drugpaper.documents.explorer import explorer_definition
        self._runner = AgentRunner(self, bundle, tracer=self._tracer, checkpointer=self._checkpointer,
                                   model=self.model_override, agents={"explorer": explorer_definition()})
```

（`documents/explorer.py` import `agent.runner.AgentDefinition`——documents → agent 方向合法；explorer.py 反向不 import services，仅 TYPE_CHECKING 引用。无循环。）

**验收**：mypy 严格通过；`test_agent_runner.py` 增例——`optional_scope_tools` 含未注册名不抛错且不开放、`answer_model` 透传（自定义小模型作为最终答案）、`parent_run_id/trace_id` 出现在 run_start tracer 事件、`agents` 注入后 `runner.catalog()` 含 explorer。

### T4 `drugpaper/documents/explorer.py` — explorer 子 Agent（P0，本方案核心新文件）

**4.1 Schema（回填契约）**：

```python
class ExploreDocumentInput(BaseModel):
    query: str = Field(min_length=1, max_length=500)   # 信息主题/涉及对象/期望形态
    anchor_page: int | None = Field(default=None, ge=0)
    anchor_blob_ref: str | None = None

class ExploreFinding(BaseModel):
    kind: Literal["text", "figure", "page", "molecule"]
    ref: str                                            # seg_* | blk:{p}:{i} | page:{n} | blob_ref
    page_idx: int | None = None
    quote: str | None = Field(default=None, max_length=240)
    relevance: str = Field(max_length=400)

class ExploreFindings(BaseModel):
    query: str
    findings: list[ExploreFinding] = Field(default_factory=list, max_length=20)
    conclusion: str = Field(max_length=2000)
    gaps: list[str] = Field(default_factory=list, max_length=10)
    confidence: Literal["high", "medium", "low"]
```

**4.2 explorer AgentDefinition（`explorer_definition()`，设计文档 §5 骨架 + §0.2 修正 1）**：`tools=["load_image","search_layout","list_figures","render_pages"]`、`optional_scope_tools=["search_document","lookup_figure","detect_molecules","recognize_molecules"]`、`include_skills=False`、`task="vision"`、`budget=Budget(max_steps=8, max_model_calls=8, max_tool_calls=12, max_wall_time_s=240)`、`max_tokens=2048`、`model_timeout_s=120`、`answer_model=ExploreFindings`、system_prompt 按设计文档 §5。

**4.3 `explore_document` 工具**（`explore_document_tool(db, blobs_for, runner_provider: Callable[[], Awaitable[AgentRunner]]) -> Tool`，bootstrap 无条件注册，`side_effect="external_model", timeout_s=360, max_output_chars=8000`）：

```python
    @tool("explore_document", "当上下文不足以回答时调用：派生探索子 agent 在论文原文中检索…", ...)
    async def explore_document(ctx: ToolContext, args: ExploreDocumentInput) -> ToolResult:
        if not ctx.scope_id:
            return ToolResult(ok=False, error="当前会话未绑定文档，无法探索")
        key = (ctx.run_id, ctx.scope_id, args.query, args.anchor_page, args.anchor_blob_ref)
        if cached := _EXPLORE_CACHE.get(key):            # 按 run 隔离的幂等缓存（FIFO 8）
            return ToolResult(ok=True, data=cached.model_dump(),
                              refs=[f.ref for f in cached.findings])
        seq = _next_seq(ctx.run_id)                      # 每 run 递增；thread 唯一性见 §3 风险 6
        thread_id = explore_id = f"explore-{ctx.run_id}-{seq}"
        runner = await runner_provider()                 # 惰性：此时主 run 持有 runner，必然已构造
        user_input: list[ContentPart] = [TextPart(text=任务说明 + args.query + 锚点描述)]
        if args.anchor_blob_ref:
            user_input.append(ImagePart(blob_ref=args.anchor_blob_ref))   # 首轮即见主图
        proxy = _ExploreStreamProxy(explore_id, ctx.stream) if ctx.stream else None
        if ctx.stream:
            ctx.stream.on_explore_start(explore_id, args.query)
        child_run_id = new_id("run")
        result = await runner.run("explorer", user_input, user_id=ctx.user_id,
                                  scope_id=ctx.scope_id, run_id=child_run_id, thread_id=thread_id,
                                  parent_run_id=ctx.run_id, trace_id=ctx.trace_id, stream=proxy)
        try:
            if result.stop_reason == "answered" and isinstance(result.answer, dict):
                findings = ExploreFindings.model_validate(result.answer)   # 再校验（不信任中途状态）
                _EXPLORE_CACHE[key] = findings
                _persist_findings(db, child_run_id, findings, explore_id)  # §0.2 修正 4：直写 RunRow.outputs
                if ctx.stream:
                    ctx.stream.on_explore_end(explore_id, True, result.steps, findings.conclusion, None)
                return ToolResult(ok=True, data=findings.model_dump(),
                                  refs=[f.ref for f in findings.findings])
            reason = {"budget_exhausted": "探索未完成（预算 8 次耗尽），建议缩小 query 范围重试或基于现有信息作答"
                      }.get(result.stop_reason, f"探索失败：{result.stop_reason}: {result.error or ''}")
            if ctx.stream:
                ctx.stream.on_explore_end(explore_id, False, result.steps, "", reason)
            return ToolResult(ok=False, error=reason)
        finally:
            if runner.checkpointer is not None:
                with suppress(Exception):                # 删 checkpoint 是清理性动作，失败仅告警不阻断回填
                    await runner.checkpointer.adelete_thread(thread_id)   # 探索一次性，防 thread 堆积
```

要点：
- **`runner_provider` 注入**：bootstrap 注册时传 `services.runner`（方法引用，不调用）——绕开"bootstrap 注册工具 → 工具需 runner → runner 依赖工具"的构造环（设计文档 §6 决策已定）；
- **`_persist_findings`**：`UPDATE RunRow SET outputs = {**outputs, "findings":…, "explore_id":…} WHERE id=child_run_id AND user_id=ctx.user_id`（子 run 已 `_flush_tracer()`，run_end 行先落库，读改写安全；失败记 warning 不阻断探索回填——追踪层语义）；
- **`_ExploreStreamProxy`**：显式继承 `StreamCallback`（获得 5 个空默认体），覆盖 3 个基础方法转发为 `on_explore_token / on_explore_tool_start / on_explore_tool_end`（补 `explore_id`；`args_summary` 本地实现 120 字截断，不 import api 层）；子 agent 的 `submit_answer` 最终轮 token 不会误透出（ExploreFindings 无 `answer` 键，打字机提取器不命中——设计文档 §8 细节核验成立）；
- **失败两档**（决策 12）：结构化成功 → `ok=true`（不完整由 `gaps/confidence` 表达）；预算尽/校验失败/异常 → `ok=false` 明示。

**验收**（`tests/unit/test_explorer.py`，§12-4/5 映射；假子模型脚本化 `search_layout → load_image → submit findings`）：
- findings 校验通过、refs 透传（且全部 `blobs.exists` / `blk:` 格式合法）、**主 thread checkpoint 无探索消息**（`aget_state` 消息列表断言）、子 run 行 `parent_run_id=主run / component="explorer"`、同 `(query, anchor)` 二次调用命中缓存、不同锚点不命中、**探索结束子 thread checkpoint 已删**、未绑定文档拒绝；
- 分子服务未配置（Settings 不含 yolo/molparser）时 explorer 可装配可运行（optional_scope_tools 静默降级，需求落 gaps）；
- 非流式路径（ctx.stream=None）探索正常完成且不发射事件；
- 预算耗尽 → `ok=false` 明示建议；子 runtime 异常 → `ok=false`；**端到端**：探索失败后主 agent（假模型）继续作答不中断；
- doc_qa 调整后预算（600s/12 调用）端到端不超时。

### T5 `drugpaper/api/conversations.py` — SSE 转发（P0）

- `class _QueueStreamCallback(StreamCallback):`（加显式继承）+ 覆盖 5 个 `on_explore_*`，`put_nowait` 对应事件（data 契约 = 设计文档 §8 表）：

| 方法 | 队列项 |
|---|---|
| `on_explore_start(id, query)` | `("explore.start", {"explore_id": id, "query": query})` |
| `on_explore_token(id, delta)` | `("explore.token", {"explore_id": id, "delta": delta})` |
| `on_explore_tool_start(id, call_id, name, args_summary)` | `("explore.tool.start", {...五字段})` |
| `on_explore_tool_end(id, call_id, name, ok, refs_count)` | `("explore.tool.end", {...})` |
| `on_explore_end(id, ok, steps, conclusion, error)` | `("explore.end", {"explore_id", "ok", "steps", "conclusion", "error"})` |

`_stream_turn` 的队列消费循环是通用 `(event, data) → _sse(event, data)` yield（`message.end` 等同路直达），**事件名无需白名单改动**；实施时以 L396 后的循环体为准复核一次。

**验收**（§12-6）：SSE 事件序列 `explore.start → token* → tool.start/end → … → explore.end`；多轮探索按 `explore_id` 区分；代理回调断言（Fake 子模型 + 捕获型 StreamCallback）。

### T6 children 端点 + 7 天清理（P0）

**6.1 `GET /api/v1/runs/{run_id}/children`**（新文件 `drugpaper/api/runs.py`，`create_app` 挂载）：
- 主 run 行不存在或 `user_id` 不匹配 → **404**（跨用户同 404，不泄漏存在性）；
- 查 `RunRow.parent_run_id == run_id AND component == "explorer" AND user_id == user`（按 `started_at` 序）→ `explorations[]`：
  - `query`：`inputs.user_input`（run_start 摘要，够用）；`status`：行 `status`（answered / budget_exhausted / error…）；`findings`：`outputs.findings`（无则 null）；`explore_id`：`outputs.explore_id` 兜底 `f"explore-{run_id}-{idx}"`；
  - `steps`：查 `parent_run_id == explorer行.id`（按 `started_at` 排序）：`run_type="tool"` → `{run_id, run_type:"tool_call", name(=component), args: inputs.args, ok: status=="ok", started_at, outputs}`；`run_type="model_call"` → `{run_id, run_type:"model_call", text: outputs.content(摘要), started_at}`；其余 run_type 跳过；
- 无探索 → `{"run_id": …, "explorations": []}`；响应结构 = 设计文档 §9 JSON 契约（前端 EXPLORER-PLAN §4 的实现依据）。

**6.2 7 天清理**（`app.py` lifespan，`asyncio.create_task` + 停止 `Event`，照 watcher 的周期任务模式 L39-54）：
- 每 24h：`DELETE FROM runs WHERE component="explorer" AND ended_at < now()-7d`，**同时** `DELETE ... WHERE parent_run_id IN (被删 id 集)`（防孤儿子行——设计文档 §9 细化）+ 删除对应 `runs/<run_id>.jsonl` 文件（jsonl 根目录与 `tracing/jsonl.py` 一致，实施时核对路径拼接）；
- `ended_at IS NULL`（运行中/悬挂）不动；非 explorer 的 runs 不动；每次清理 `logger.info` 记条数（维护操作非静默）；清理任务自身异常 `logger.warning` 不崩 lifespan。

**验收**（§12-7/8）：子树返回含步骤摘要、无子 run 空列表、跨用户 404；造 8 天前 explorer run → 行+子行+jsonl 删除、7 天内保留、非 explorer 不动、`ended_at` 为空不动。

### T7 测试汇总与 T8 门禁文档

- 新文件 `tests/unit/test_explorer.py`（T2/T4/T5 用例）+ `test_pdf_render.py`（T1）+ `test_agent_runner.py`/`test_streaming.py` 增例（T3/T5）；假模型模式复用 `test_agent_runner.py` 现有 Fake ModelClient；
- 门禁（AGENTS.md §11）：`ruff format --check` / `ruff check` / `mypy` / `pytest tests -q` 全绿；
- 文档同步（设计文档 §13）：`CHANGELOG.md` Unreleased（新工具×4 / explorer / explore.* SSE / children 端点 / 7 天清理 + 实际验证结果）；`docs/code-map.md`（§3 架构图、§4 tools 表、§7 documents 补 explorer.py、§9 端点表）；`README.md` 子 agent 探索章节；`explorer-subagent.md` 状态头改"已实现"（P2 项保留）；本方案文档标记完成态。

---

## 3. 风险清单与对策

| # | 风险 | 对策/结论 |
|---|---|---|
| 1 | 子 run 与主 run 共用同一 checkpointer 实例并发 | LangGraph 按 `thread_id` 隔离，thread 不同即无共享 state；DbTracer 后台单 worker 串行写库，无写竞态 |
| 2 | 工具超时 360s vs 子内部 240s wall time | 外层 > 内层留余量 ✅；子 run 预算自身兜底（预算尽 → ok=false 显式） |
| 3 | doc_qa 600s 内多次顺序探索仍可能耗尽 | 属失败语义兜底范畴：主 agent 收到 `ok=false` 如实作答（决策 12），非缺陷 |
| 4 | `thread_id=f"explore-{run_id}-{seq}"` 崩溃后 resume 撞同 seq 旧 thread（pending 守卫拒绝） | 对话场景探索一次性、无交互式恢复（设计文档 §14 边界）：失败显式 `ok=false`，重试由主 agent 决定；若测试暴露高频，seq 加随机后缀（一行改动，留实施决定） |
| 5 | 主轮 cancel 传播到 `explore_document` 内 `await runner.run` | 子 run 的 finally 删 thread checkpoint；DbTracer 子行可能停留 running（7 天清理兜底，children 端点如实显示 status）；取消语义与现有非流式/流式一致 |
| 6 | `_persist_findings` 与 DbTracer 后台写库竞态 | 子 `runner.run` 尾部 `_flush_tracer()` 先行（runner.py:299），UPDATE 在 flush 之后读改写；仍失败仅 warning（追踪层不阻断回填） |
| 7 | `ToolContext.stream` 的 `Any` 类型与 `exclude=True` | `model_copy(update=…)` 不走校验直接携带回调；dump 恒不含该键，checkpoint 干净（测试断言锁死） |
| 8 | `optional_scope_tools` 静默降级 vs "显式失败"原则 | 语义边界已在 AgentDefinition 注释写明：显式失败保留给**必选**工具（`tools/scope_tools`）未注册场景；可选能力缺失不阻断装配（分子服务未配置时 explorer 仍可用，需求落 gaps） |
| 9 | render_pages 产物 blob 的生命周期 | 内容寻址 + 幂等（重复渲染同页去重）；不入文档 refs（与 crop 子图一致语义），不随文档删除——量级为 KB 级 JPEG，长期随 7 天数据治理评估（P1 记录） |

## 4. 实施边界（完成后写入文档，不得表述为已实现）

- 探索**串行**（多信息缺口按 ReAct 顺序逐个探索；并发多 query 属 P2 完整 Supervisor 编排）；
- 完整 Supervisor（任务冻结 Schema / 会话级恢复 / AgentRunner 父子编排通用化）仍是 AGENTS.md §9 未完成项；本方案仅落地其最小子集（`parent_run_id` + 共享 `trace_id`）；
- 子 agent 中间 token 只推流不逐字落库（runs 的 model_call 存摘要，回看按步骤渲染）；
- 非流式路径不发射 `explore.*`（探索照常执行）；未绑定文档的普通会话不可探索；
- `pdf_pages` Skill 与 `render_pages` Tool 两份实现并存（P1 共源统一）。
