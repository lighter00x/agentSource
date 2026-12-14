# 子 Agent 自主探索（文档信息补充）— 后端设计

> 状态：**已实现（2026-12-03）**，实施细案与核验修正见 `explorer-subagent-implementation.md`；前端消费（`explore.*` SSE / children 折叠卡）仍为规划（`web/docs/EXPLORER-PLAN.md`）。P1（Skill 共源、提示词打磨）/ P2（完整 Supervisor 编排）项见 §11，保持未实现标注。
> 配套阅读：`AGENTS.md`（开发约束，§8 多智能体编排目标与边界）、`docs/design/molecular-pipeline-backend.md`（分子流水线，本设计 `context_note` 的来源）、`web/docs/EXPLORER-PLAN.md`（**前端设计**，本文档 §8 的 SSE 契约与 §9 的回看端点是它的实现依据）。

## 已实现增量：读取图表最终解析（2026-12-13）

选图的 `context_note` 继续提供位置、图像和已保存分子参考，不自动注入完整流程 JSON。主 Agent 需要步骤、条件或展开成员关系时，通过 `explore_document` 交接问题与锚点；explorer 可使用以下只读能力：

1. 根据选图位置，或先经 `inspect_layout_block` / `list_figures` 定位，调用 `lookup_route_result(block_ref)`。返回当前图最新产物状态、ID、hash和数量目录，不提供流程事实。
2. `ready` 后调用 `inspect_route_result(artifact_id, pointer, offset, limit)` 读取具体 JSON。默认 `/route`；可继续读取 `/route/nodes`、`/route/steps`、具体节点及 groups 成员。`value_omitted` 只有目录，需继续下钻；`has_more` 使用 `next_offset` 翻页。复用 JSON 工作文件已有的有界片段协议。
3. 读取节点、条件、成员及已回填 SMILES 后回答；不足时使用原有正文检索、区域读取、页面渲染和看图工具补证。节点ID与检测index独立，不自行生成SMILES，不重新执行提取Skill，不修改原产物。
4. JSON依据以 `kind=route` 回填，`ref` 为真实artifact_id，同时保存 `source_object_id`、`source_pointer`、`source_payload_sha256`；主 Agent 收到的 findings 和运行回看均保留这些字段。机器解析/格式通过不代表独立化学审查，按实际 `chemical_content_reviewed` 状态说明。

读取复用最终产物服务：核对用户、绑定文档、显式会话限制、layout/原图/解析代次、已保存工作版本/hash和Schema 2.0 inline_smiles。显式ID固定版本；历史结果标记historical，来源过期明确失败；缺失/待复核不回退旧成功。当前仅支持已有单路线最终解析；其他图表仍用分类、分子参考与原文工具，不声称通用图表提取已实现。

权限边界：读取工具直接接收的显式session_id会参与过滤；探索缓存按run/user/session/文档/完整任务隔离。当前explore_document未实现协作会话内的独立子task分配，因此父ToolContext带显式session_id时返回SESSION_EXPLORATION_UNSUPPORTED；不能丢弃session限制，也不能借用父task提交findings。前端普通文档对话使用conversation线程，不传此协作session_id，现有入口正常。该边界不等于Supervisor编排已实现。

实现位于 `documents/route_extraction/reading.py`，bootstrap注册；explorer定义必选开放；doc_qa通过宿主提示交接，无Runtime业务分支、数据库迁移或新增自动解析任务。`show_route_graph` 只负责展示链接，不能代替权威JSON读取。

## 1. 背景与目标

分子流水线（已实现）为选中图表注入 `context_note`（SMILES 摘要），但存在**信息不全**的可能：识别遗漏、caption 未覆盖、化合物性质/合成路线在论文正文其他位置。用户提问时主 agent 上下文不足，需要到**论文原文自主检索补充**。

```text
用户（前端选中图表加入上下文，分子摘要随行）
  → 主 agent（doc_qa）判断上下文不足以回答
  → 提取"信息需求 query"（主题、涉及对象、期望形态）
  → 启动 explorer 子 agent（独立上下文，不污染主对话）
      ├ search_layout：layout.json 块级检索 → page_idx 定位 → 读块文本
      ├ render_pages：origin.pdf 渲染整页/缩略图 → 视觉探索
      ├ list_figures → lookup_figure → load_image：细看某页某张图（原始分辨率）
      └ detect/crop/recognize：图无分子数据时自己跑分子识别
  → 结构化 findings 回填主 agent 上下文（有界、refs 可引用）
  → 主 agent 综合作答；探索过程 SSE 推流（explore.* 事件，前端实时展示/折叠）
```

**后端职责**：① 探索触发与编排（`explore_document` 工具 + explorer 子 Runtime）；② 探索工具链（search_layout / list_figures / render_pages）；③ 上下文隔离与回填；④ `explore.*` SSE 事件发射；⑤ 探索过程落库（runs 表）与 7 天清理、回看端点。

## 2. 已确认的需求决策（2026-12-03，用户拍板）

| # | 决策点 | 结论 |
|---|---|---|
| 1 | 触发方式 | **模型自主**：仅当主 agent 判断上下文不足时调用；query 必须充分（写明信息主题、涉及对象、期望形态） |
| 2 | 分子工具 | **开放给 explorer**：检索到的图无分子数据时自己跑 detect→crop→recognize 补齐 |
| 3 | 回填形态 | **结构化 findings**（Schema 校验），非自然语言段落 |
| 4 | 预算 | 初始**快探**：8 步 / 8 次模型调用；**2026-12-08 调参为 16 步 / 16 次模型 / 24 工具 / 480s**（视觉链路引导期，先保证 `render_pages→load_image` 被真实使用；成本优化见 §13） |
| 5 | 页面渲染实现 | **抽象成 Tool**（底层共享函数，`pdf_pages` Skill 暂不动、P1 统一共源） |
| 6 | note 锚点 | `context_note` 每图段**段尾括注页码**：「…（该图位于文档第 N 页）」（前端生成，后端拼接不解释） |
| 7 | PDF variant | `origin.pdf`（原稿无标注，视觉识别无噪音）；页码定位靠 search_layout |
| 8 | 细看某图 | `list_figures(page)` → `lookup_figure` → `load_image`（原始分辨率成图，非裁剪渲染页） |
| 9 | 过程展示 | **SSE 推流**（`explore.*`）+ 结束后前端折叠（前端职责，见 EXPLORER-PLAN §4） |
| 10 | 中间思考 | **子 agent 思考 token 也推流**（`explore.token`） |
| 11 | 落库与清理 | 探索过程**落库（runs 表）**；**7 天定时清理**，清理后只保留结论（在 messages / 主回答里） |
| 12 | 失败兜底 | 两档：结构化成功 → `ok=true`（不完整由 confidence/gaps 表达）；预算尽/校验失败 → `ok=false` 明示。**多轮全败时主 agent 实话实说**（基于有限信息作答，不编造） |

## 3. 架构形态：子 agent = 工具背后的嵌套 Runtime

**不做完整 Supervisor 编排**（AGENTS.md §8 的完整形态，属已知未完成项），P0 采用"工具封装嵌套 Runtime"：

1. 对话场景同步流式等待（用户在等 SSE 回复），子探索须阻塞在主 agent 的一次工具调用内；协作层异步任务队列为分钟级长任务设计，反而复杂化；
2. 工具形态**零 Runtime 核心改动**（符合 AGENTS.md"优先使用现有协议和扩展点"）；
3. 主 agent 的 ReAct 循环**本身就是 Supervisor**——"判断不足→发 query→拿结果→继续答"是 ReAct 天然行为；
4. 父子链路可追踪：`RunRow.parent_run_id` 列已存在（`persistence/models.py`），子 run 挂主 run、共享 `trace_id`——这是 §8 完整编排的最小子集，不妨碍后续演进（P2 方向：任务冻结 Schema、并发多 query、会话级恢复）。

```text
主 agent（doc_qa，thread_id=conversation_id）ReAct 循环：
  tool_call: explore_document{query, anchor_page?, anchor_blob_ref?}
    │  （工具内部；主上下文只占这一个 tool call + 一个有界 ToolResult）
    ▼
  explorer 子 Runtime（thread_id=explore-{主run_id}-{seq}，独立 checkpoint / 预算 / tracer）
    └ 多轮工具循环 → submit_answer（ExploreFindings Schema 校验）
    ▼
  ToolResult(ok, data=findings, refs=[findings 的 ref 列表])
  → 主 agent 引用合法（refs 进 seen_refs → CitationValidator 通过）
```

**无递归风险**：explorer 的工具集天然不含 `explore_document`。

## 4. 探索工具链

| 工具 | 状态 | 作用 | 输入 → 输出要点 | `ToolResult.refs`（引用链契约） |
|---|---|---|---|---|
| `explore_document` | **新增**（主 agent 侧） | 触发子 agent 探索 | `{query(必填), anchor_page?, anchor_blob_ref?}` → findings（见 §6） | findings 的 ref 列表（回填主 agent 引用） |
| `search_layout` | **新增** | layout.json 块级检索 | `{query, page_idx?}` → `[{page_idx, block_type, bbox, text 摘要, figure_paths[]}]`；文本块带摘录、图表块 caption 可检索并带 `merged_img_path`；块引用 `blk:{page_idx}:{i}` | **命中块的 `blk:{p}:{i}` 列表**（与 `search_document` 的 `refs=block_ids` 同模式，`tools.py:228`——explorer 的 findings 引此才过 CitationValidator） |
| `list_figures` | **新增** | 按页列图表（细看某图的入口） | `{page_idx?}` → `[{page_idx, caption_text, merged_img_path}]`（纯读 layout，无页图表为空列表） | 路径非稳定对象 ID → `refs=[]`（模型需 `lookup_figure` 后才有可引用 blob） |
| `render_pages` | **新增** | origin.pdf 渲染整页 / 2×2 缩略图 | `{pages: [page_idx(0-based, 1–4 页)], style: "single"\|"grid"}` → `{pages: [{page_idx, blob_ref}]}`（JPEG 写回 BlobStore） | 渲染页图 blob_ref 列表 |
| `search_document` / `lookup_figure` / `load_image` | 已有 | 段落检索 / 图表路径→blob / 图进上下文 | 不改 | 现状（seg / blob） |
| `detect_molecules` / `recognize_molecules` | 已有（条件注册） | 图无分子数据时子 agent 自己补齐 | 不改 | 现状 |

**工具级失败前置**：`search_layout`/`list_figures`/`render_pages` 均前置校验 `scope_id` 绑定与 `status=parsed`（未绑定/未解析显式 `ok=false`，与 `search_document` 同语义）；`render_pages` 另校验 `_origin.pdf` 存在。

**底层渲染实现**（`tools/pdf_render.py` 新增，无业务语义）：从 `skills/pdf_pages` 的渲染/拼接逻辑移植为共享函数（PyMuPDF）；`pdf_pages` Skill 的冻结快照 P0 不动（P1 统一共源，避免动 `skill_packages` 快照）。

**探索方法映射**（用户的两个设想 → 工具循环而非硬编码 pipeline，策略由子 agent ReAct 自主决定，留完善空间）：

- 方法 1（页面缩略图）：search_layout 定位页码 → `render_pages([p±1..p+2], style="grid")` → `load_image` 查看缩略图；
- 方法 2（layout grep 渐进扩）：`search_layout` 读块文本 → 不够 → `render_pages([该页])` 看整页 → 发现某图 → `list_figures(page)` → `lookup_figure` → `load_image` 细看原图 → 需要分子 → detect/recognize。

**工具实现位置**：`search_layout`/`list_figures`/`render_pages` 为 scope 工具（`scope_id=document_id`），与 `search_document` 同居 `documents/tools.py`（宿主业务层）；`explore_document` 在 `documents/explorer.py`。均无条件注册（`skills/bootstrap.py`），开放靠 Agent 的 tools/scope_tools。

## 5. explorer 子 Agent 定义（`agent/runner.py` DEFAULT_AGENTS 新增）

```python
"explorer": AgentDefinition(
    name="explorer",
    description="论文信息自主探索：接收信息需求 query，在文档原文中检索、看图、跑分子工具，返回结构化 findings。",
    system_prompt=(
        "你负责在论文原文中探索信息。收到 query 后：先用 search_layout 定位相关页与块；"
        "需要视觉确认时 render_pages 渲染页面（或 list_figures+lookup_figure 细看某张图）后 load_image 查看；"
        "涉及未识别分子时可用 detect_molecules/recognize_molecules 补充。"
        "结论必须给出来源（ref 与页码）；找不到就如实写进 gaps，不要编造。"
    ),
    tools=["load_image", "search_layout", "list_figures", "render_pages"],
    # ★ 装配硬伤处理：detect/recognize 是条件注册工具（YOLO/MolParser 未配置时不在
    #   注册表），而 AgentRunner 对 tools/scope_tools 引用未注册工具会显式抛错
    #   （既有行为）→ explorer 装配即失败。解法：AgentDefinition 新增
    #   optional_scope_tools 字段——未注册的名字静默不开放（可选能力，agent 仍有
    #   其他工具可完成任务，与"显式失败"不冲突：失败语义保留给"引用了必选工具
    #   却未注册"的场景）。分子服务未配置时 explorer 仍可探索，相关 findings 落 gaps。
    optional_scope_tools=["search_document", "lookup_figure", "detect_molecules", "recognize_molecules"],
    include_skills=False,
    task="vision",
    budget=Budget(max_steps=16, max_model_calls=16, max_tool_calls=24, max_wall_time_s=480),  # 决策 4（2026-12-08 调参）
    max_tokens=2048,
    model_timeout_s=120,       # 对齐 viewer（vision 任务单次调用上限）
    answer_model=ExploreFindings,  # 结构化输出；注：AgentDefinition 现无此字段——
                                    # 需新增可选字段并在 _runtime_for 透传（当前固定 AgentAnswer，runner.py:222）
)
```

**`ExploreFindings` 输出 Schema**（`documents/explorer.py`，回填契约；前端 citations 展示兼容 ref 字符串直显）：

```json
{
  "query": "…",
  "findings": [
    { "kind": "text | figure | page | molecule",
      "ref": "seg_xxx | blk:{page}:{i} | page:{n} | {blob_ref}",
      "page_idx": 5, "quote": "≤200 字原文摘录或图 caption", "relevance": "为何与 query 相关" }
  ],
  "conclusion": "≤2000 字综合判断",
  "gaps": ["未能确认的部分"],
  "confidence": "high | medium | low"
}
```

## 6. explore_document 工具（主 agent 侧接口，`documents/explorer.py`）

- **输入**：`{query: str（必填，≤500 字，描述信息主题/对象/期望形态）, anchor_page: int | None, anchor_blob_ref: str | None}`（锚点由主 agent 从上下文自填，如 note 里的页码）；
- **runner 注入（防循环依赖）**：工具在 `skills/bootstrap.py` 注册，而 `AgentRunner` 由 `Services.runner()` 惰性创建、其本身依赖 tools——构造 `explore_document` 时注入**惰性 provider**（`Callable[[], Awaitable[AgentRunner]]`，即传 `services.runner` 方法引用、不调用），工具执行时才 `await provider()`（此时主 run 已在使用 runner，必然已构造，无循环）；
- **实现**：
  1. `ctx.scope_id` 为空 → `ok=false`（"当前会话未绑定文档"，普通会话不可探索）；
  2. 缓存 key = `(ctx.run_id, ctx.scope_id, query, anchor_page, anchor_blob_ref)`，命中直接返回（AGENTS.md §7 按 run 隔离）；
  3. `thread_id = f"explore-{ctx.run_id}-{seq}"`，子 run 的 `user_input = [TextPart(探索任务说明 + query + 锚点页码), ImagePart(anchor_blob_ref)?]`（有锚点图时开局即见主图），调 `runner.run("explorer", …, scope_id=ctx.scope_id, thread_id=…, parent_run_id=ctx.run_id, trace_id=ctx.trace_id, stream=代理回调)`；
  4. `stop_reason == "answered"` 且 answer 可结构化 → `ok=true, data=answer, refs=[f.ref for findings]`（`max_output_chars≈8000` 有界；`side_effect="internal"`）；
  5. 预算尽 / 校验失败 / 异常 → `ok=false`，error 明示（"探索未完成（预算 16 次耗尽），建议缩小 query 范围重试或基于现有信息作答"）——不静默；
  6. **探索结束（成功/失败）即删子 thread 的 LangGraph checkpoint**（`checkpointer.adelete_thread`）：探索是一次性运行，结论已回填、过程回看走 runs 表（§9），checkpoint 保留无消费方且会无限堆积；
- **非流式路径**：`POST /messages` 非 SSE 分支无 stream 回调 → `ctx.stream` 为空，`explore.*` 事件不发射（工具与探索照常运行），不报错；
- **外层超时** `timeout_s=600`（> 内部 480s 留余量）；
- **doc_qa 开放与预算调整（★ 现状硬伤）**：`tools=["load_image", "explore_document"]`；系统指引追加："当上下文不足以回答时，调用 explore_document 并给出充分的信息需求描述（主题、涉及对象、期望形态）；探索失败时如实说明信息不足并基于有限信息作答，不要编造。"**doc_qa 现预算 `max_wall_time_s=180`（runner.py:113）小于探索内部 240s——主轮必超时**，需同步调整为 `Budget(max_steps=8, max_model_calls=12, max_tool_calls=12, max_wall_time_s=600)`（容纳一次探索 + 前后轮次）。**2026-12-08 探索预算翻倍后同步调至 900s。**

## 7. 上下文隔离与回填

| 机制 | 实现锚点 | 保证 |
|---|---|---|
| 不污染主上下文 | 子 run 独立 `thread_id`（checkpoint 隔离，`runner.run` 现有参数） | 主会话 checkpoint **不含任何探索消息**（测试断言锁死） |
| 回填有界 | `ToolResult`（truncate/refs 协议，`tools/registry.py` 现有） | 主上下文只增一个 tool call + findings（数百 token） |
| 引用合法 | 三新工具的 refs 契约（§4 表，`search_document` 的 `refs=block_ids` 现状佐证）→ explorer findings refs → `seen_refs` → `CitationValidator` | 主 agent 最终答案可引用 `blk:/seg:/page:/blob_ref` |
| 父子追踪 | `parent_run_id` 透传（`AgentRunner.run` 新参数 → runtime → tracer run_start → `RunRow.parent_run_id`，`models.py` 列已有） | runs 表子 run 挂主 run、共享 `trace_id` |
| 无递归 | explorer 工具集不含 `explore_document` | 结构性保证 |
| 探索 checkpoint 即删 | 工具收尾 `adelete_thread`（§6 实现第 6 步） | 子 thread 不堆积（回看不依赖 checkpoint） |

## 8. SSE 事件协议（后端发射契约，前端消费见 EXPLORER-PLAN §3）

事件组与既有 `tool.*` 同级，`explore_id` 贯穿关联；一轮回复内可多轮探索，按 id 区分：

| 事件 | data | 语义 |
|---|---|---|
| `explore.start` | `{explore_id, query}` | 子探索开始 |
| `explore.token` | `{explore_id, delta}` | 子 agent 思考文本增量 |
| `explore.tool.start` | `{explore_id, call_id, name, args_summary}` | 子步骤开始 |
| `explore.tool.end` | `{explore_id, call_id, name, ok, refs_count}` | 子步骤结束 |
| `explore.end` | `{explore_id, ok, steps, conclusion, error?}` | 子探索结束（前端据此折叠） |

**发射机制**（框架通用，无业务语义）：

- `StreamCallback` 协议（`agent/interfaces.py`）新增 `on_explore_start / on_explore_token / on_explore_tool_start / on_explore_tool_end / on_explore_end` 五方法，**默认空实现**（全部既有实现零改动）；
- `ToolContext`（`tools/protocol.py`）新增可选 `stream: StreamCallback | None` 字段。**注入方式必须是"执行副本"**：`ToolContext` 经 `state["ctx"]` 进 checkpoint（`runtime.py:439` `ToolContext.model_validate(state["ctx"])`），stream 回调不可序列化、不能进 state——`_execute_tools` 恢复 ctx 后 `ctx.model_copy(update={"stream": 当前回调})` 只用于本次工具执行（与 `_resolve_images` 的"只替换请求副本、state 原样保留"同模式）。实施时核对 runtime 现有 stream 的传递路径（`run(stream=)` → `_chat`）确保 `_execute_tools` 处可及；
- `explore_document` 工具内部给子 `runner.run` 传**代理回调**：子的 `on_token/on_tool_*` 包装成 `explore.*`（补 `explore_id`）经 `ctx.stream` 直达外层 SSE 队列（`api/conversations.py` 的 `_QueueStreamCallback` 扩展转发五方法）。

**细节**：子 agent 最后一轮 `submit_answer` 参数是 `ExploreFindings` JSON（无 `answer` 键），网关打字机提取器（`_extract_partial_answer`）不会误透出——`explore.token` 只含**中间思考文本**。

## 9. 探索过程落库、回看端点与 7 天清理

**落库：复用 runs 表，零新表**。子 runtime 的每次 `model_call`/`tool_call` 已由 `DbTracer` 自动写 runs 子记录（`tracing/db.py`）；识别标记 `component="explorer"`（run_start 随 agent 名写入）+ `parent_run_id`。子 agent 中间 token 不逐字落库（model_call 存完整响应，回看按步骤渲染）。

**回看端点**：新增 `GET /api/v1/runs/{run_id}/children`——返回该 run 的子 run 探索树（步骤 + 最终 findings，前端渲染 conclusion 的数据源）。`messages.run_id` 列已有（`models.py`），前端历史 assistant 消息据此懒加载（见 EXPLORER-PLAN §4）。**响应契约（前后端定稿）**：

```json
{
  "run_id": "run_…",
  "explorations": [
    {
      "explore_id": "explore-run_…-0",
      "query": "…",
      "status": "answered | budget_exhausted | error",
      "steps": [
        { "run_id": "子run_…", "run_type": "tool_call", "name": "search_layout",
          "args": {…}, "ok": true, "started_at": "…", "outputs": {…} },
        { "run_id": "子run_…", "run_type": "model_call", "text": "该轮模型响应文本（含工具调用意图）", "started_at": "…" }
      ],
      "findings": { "…ExploreFindings 原文（有则返回，budget/error 时为 null）…" }
    }
  ]
}
```

无探索的 run → `explorations: []`；跨用户 404。步骤从 runs 子行的 `inputs/outputs` 提取（按 `started_at` 排序）。

**checkpoint 生命周期**：探索 thread 的 checkpoint 在**探索结束时即删**（§6 实现第 6 步——回看数据源是 runs 表，checkpoint 无消费方且会堆积）；7 天清理只针对 runs 行与 jsonl。

**清理**：lifespan（`api/app.py`）注册周期任务（每 24h 一次）：删 `component="explorer"` 且 `ended_at < now()-7d` 的 runs 行 + 对应 `runs/<run_id>.jsonl` 文件；**结论不受影响**（在 messages 表主回答 + blob 引用，ref 均不指向子 run）。清理记 `logger.info`（维护操作，非静默）。

## 10. 失败语义汇总（AGENTS.md §2.4）

| 场景 | 行为 |
|---|---|
| 未绑定文档（普通会话） | `explore_document` 显式 `ok=false` |
| 子 agent 预算 16 次耗尽 | `ok=false` + 明示原因与建议；主 agent 可缩小 query 重试一次或直接作答 |
| 子 agent 校验失败 / runtime 异常 | `ok=false`（error 透传）；主轮不中断（工具失败照常进 tool result） |
| 探索多轮全失败 | 主 agent 系统指引约束：**如实说明信息不足，基于有限信息作答**，不编造 |
| render_pages origin 缺失 / 页码越界 / >4 页 | 工具级显式 `ok=false`（消息明确） |
| 探索过程落库失败 | 不阻断探索与回填（runs 是追踪层，记 warning） |

## 11. 后端任务清单（前端任务见 `web/docs/EXPLORER-PLAN.md` §5）

| # | 任务 | 优先级 | 验收 |
|---|---|---|---|
| 1 | `tools/pdf_render.py` 渲染/拼接共享实现 + `render_pages` Tool | P0 | 测试 §12-3 |
| 2 | `search_layout` + `list_figures` 工具（`documents/tools.py`，layout 缓存按 blob_ref） | P0 | 测试 §12-1/2 |
| 3 | `documents/explorer.py`：ExploreInput/ExploreFindings、explorer Agent、`explore_document` 工具（独立 thread / parent_run_id / 结果缓存 / 代理回调 / **结束即删子 thread checkpoint** / **惰性 runner provider 注入**） | P0 | 测试 §12-4/5 |
| 4 | `agent/`：DEFAULT_AGENTS+explorer；`AgentDefinition` 增可选 `answer_model` 字段并在 `_runtime_for` 透传（现固定 `AgentAnswer`）；**增 `optional_scope_tools` 字段（未注册静默不开放，处理条件注册工具）**；`run(parent_run_id=)` 透传；`StreamCallback.on_explore_*` 默认空实现；**`ToolContext.stream` 执行副本注入**（不进 checkpoint）；doc_qa 开放工具 + **预算调整为 600s/12 调用** + 指引 | P0 | mypy；测试 §12-4 |
| 5 | SSE：`api/conversations.py` `_QueueStreamCallback` 转发 explore.* | P0 | 测试 §12-6 |
| 6 | `GET /runs/{run_id}/children` + lifespan 7 天清理任务 | P0 | 测试 §12-7/8 |
| 7 | 全量门禁 + 文档同步（§13） | P0 | ruff/mypy/pytest 全绿 |
| 8 | （P1）`pdf_pages` Skill 与 `render_pages` 共源统一；探索提示词打磨（引导"先文本定位→再视觉确认"）；重试策略 | P1 | 按需 |
| 9 | （P2）完整 Supervisor 编排：任务冻结 Schema、并发多 query 探索、会话级恢复（AGENTS.md §8） | P2 | 立项时另出设计 |

依赖：1/2 并行 → 3 → 4 → 5；6 依赖 4 的契约。

## 12. 后端测试计划（`tests/unit/test_explorer.py` + 增例；前端验收见 EXPLORER-PLAN §6）

1. **search_layout**：命中文本块（page_idx/bbox/摘要/`blk:{p}:{i}` 稳定）；caption 检索命中图表块带 `merged_img_path`；无命中空结果显式；未绑定 scope 拒绝。
2. **list_figures**：按页列图表（caption+路径）；无图表页空列表；未绑定拒绝。
3. **render_pages**：1–4 页 single JPEG、2×2 grid、>4 页拒绝、越界页拒绝、origin 缺失显式失败、产物写回 BlobStore（refs 校验）、页码 0-based 与 layout 对齐。
4. **explore_document**（假子模型脚本化 search_layout→load_image→submit findings）：findings 校验通过、refs 透传、**主 thread checkpoint 无探索消息（不污染断言）**、子 run 落 `parent_run_id`/`component=explorer`、同 `(query, anchor)` 二次调用命中缓存（不同锚点不命中）、**探索结束子 thread checkpoint 已删**、未绑定文档拒绝；另：**分子服务未配置时 explorer 可装配可运行**（optional_scope_tools 生效，相关需求落 gaps）；**非流式路径**（无 stream）探索正常完成且不发射事件。
5. **失败语义**：预算 16 次耗尽 → `ok=false` 明示；子 runtime 异常 → `ok=false`；主轮不中断（探索失败后主 agent 仍能继续作答——端到端假模型）；**doc_qa 调整后预算**（900s/12 调用）容纳探索不超时。
6. **SSE**：事件序列 `explore.start → token* → tool.start/end → … → explore.end`；多轮 explore 按 id 区分；经 `ToolContext.stream` 传播（代理回调断言）。
7. **children 端点**：子树返回（含步骤摘要）、无子 run 空列表、跨用户 404、错误体一致。
8. **清理**：造 8 天前 explorer run → 清理删除（runs + jsonl）；7 天内保留；非 explorer 的 runs 不动；`ended_at` 为空的运行中记录不清理。

**手动 E2E**（真实论文）：问"Figure 1 两个化合物的合成路线"（上下文只有 SMILES）→ 主 agent 发起 explore → search_layout 定位正文 → render_pages 看相关页 → findings 回填 → 最终回答引用页码/块；追问涉及未识别分子 → explorer 自跑 detect/recognize。

## 13. 文档与 Changelog 更新点（实现时执行）

- `CHANGELOG.md` Unreleased：子 agent 自主探索后端（新工具×4 / explorer Agent / SSE explore.* / children 端点 / 7 天清理）+ 验证结果
- `docs/code-map.md`：§3 架构图、§7 documents 表补 `explorer.py`、§9 端点表、§4 tools 表补三工具
- `README.md`：子 agent 探索章节（触发语义、事件序列、清理策略）
- 本文档状态头改「已实现」，P2 项保留标注

## 14. 已知边界（实现后写入文档，不说成已实现）

- 探索串行：一轮回复内多个信息缺口按 ReAct 顺序逐个探索（并发多 query 属 P2 编排）；
- 探索过程 7 天自动清理：结论与引用不受影响（ref 均指向 blob/文档，不指向子 run）；
- 子 agent 中间 token 只推流不逐字落库（runs 的 model_call 存完整响应，回看按步骤渲染）；
- explorer 无递归（结构性保证）；普通会话（未绑定文档）不可探索；
- 探索 thread checkpoint 探索结束即删（不堆积；回看走 runs 表）；探索中途崩溃无交互式恢复（对话场景失败直接 `ok=false`，重试由主 agent 决定）；
- 非流式请求路径不发射 `explore.*` 事件（探索照常执行）；
- 分子服务未配置时 explorer 的分子相关探索需求落 `gaps`（optional_scope_tools 静默降级，不报装配错误）；
- `pdf_pages` Skill 与 `render_pages` Tool 暂两份实现（P1 共源）；
- 渲染页面 JPEG 写 BlobStore（内容寻址，重复渲染同页去重，随文档删除清理）。

## 15. 复核补记（2026-12-03 充分性检查）

设计定稿后做了一轮批判性复核，发现并修订了以下缺口（正文已同步更新，此处留档）：

1. **doc_qa 预算冲突（硬伤）**：现 `max_wall_time_s=180`（runner.py:113）< 探索内部 240s / 工具超时 360s——主轮必超时。→ §6：doc_qa 预算调整为 600s / 12 次模型调用。
2. **条件注册工具装配硬伤**：explorer 的 scope_tools 引用 `detect_molecules`/`recognize_molecules`（YOLO/MolParser 未配置时不注册），而 AgentRunner 对未注册工具名显式抛错——explorer 装配即失败。→ §5：新增 `AgentDefinition.optional_scope_tools`（未注册静默不开放；"显式失败"语义保留给必选工具缺失）。
3. **循环依赖**：explore_document 需要 runner，而注册发生在 bootstrap（runner 依赖 tools）。→ §6：惰性 provider（`services.runner` 方法引用）注入，执行时再 resolve。
4. **ToolContext.stream 不可序列化**：ctx 经 `state["ctx"]` 进 checkpoint（runtime.py:439），stream 回调不能进 state。→ §8：`model_copy(update=…)` 执行副本模式（与 `_resolve_images` 的请求副本同模式），并标注实施时核对 runtime 现有 stream 传递路径。
5. **探索 checkpoint 堆积**：每探索一个新 thread、无清理方。→ §6/§9：探索结束即删子 thread checkpoint（回看数据源是 runs 表，checkpoint 无消费方）。
6. **引用链闭环**：`search_layout` 的 `ToolResult.refs` 必须返回 `blk:` 块引用（explorer findings 引用 → seen_refs → CitationValidator）——`search_document` 的 `refs=block_ids`（tools.py:228）佐证既有模式。→ §4 工具表补 refs 契约列。
7. **children 端点响应契约模糊**：前端渲染 conclusion 需要最终 findings；响应结构已定稿（§9 JSON 示例：explorations[] 含 query/steps/findings）。
8. 其余小项：缓存 key 补锚点、锚点图作 `ImagePart` 进子 run 首轮、非流式路径不发射事件、explorer `model_timeout_s=120`、三工具未 parsed 显式失败。

## 16. 视觉链路引导补强与预算调参（2026-12-08）

真实运行数据（runs 表，3 次探索）显示 `render_pages` 被调用 **0 次**：全部 notice/工具描述形成的引导网络汇入 `lookup_figure→load_image`，`render_pages` 只有出口没有入口；且"需要视觉确认"无判断标准，三次探索 findings 均无视觉证据。本次补强（先保证功能正常性，成本与预算优化后续处理）：

- **`render_pages` 工具描述**补适用场景：已定位相关页但需查看版面/跨页上下文/图中 caption 之外内容（结构式、数据点、趋势、表格数值）时使用；渲染后应立即 `load_image` 查看。
- **`search_layout` notice** 增加视觉分支：命中页涉及图表内容本身时，用命中 `page_idx` 调 `render_pages` 渲染后 `load_image` 查看。
- **`list_figures` notice** 增加整页分支：需要版面或周围正文时 `render_pages` 渲染所在页。
- **explorer 系统提示**：图表内容本身必须视觉确认（render_pages 优先、跨页用 grid、渲染后立即 load_image；单图走 list_figures+lookup_figure）；仅凭 caption/文本检索的图形结论须 confidence 降级并写入 gaps。
- **渐进式视觉下钻**（同日追加）：`search_layout` 效果不佳（命中稀少/零散/不相关）时 → 先 `render_pages(style=grid)` 渲染锚点页或命中页的**临近页拼图概览参考** → 从概览中发现需细读的页后 `render_pages(style=single)` **细读具体页**，每次渲染后立即 `load_image`。落地于：explorer 系统提示（策略全文）、探索任务文本（锚点页存在时提示"优先锚点附近检索 + 检索不佳先 grid 临近页概览"）、`render_pages` 工具描述（grid=概览参考 / single=细读的探索深度语义）。
- **预算调参**：explorer 8 步/8 模型/12 工具/240s → **16 步/16 模型/24 工具/480s**；`explore_document` 外层超时 360→**600s**；doc_qa wall time 600→**900s**（容纳内部 480s + 前后轮次）。

**后续（未做，勿说成已实现）**：渲染产物按 `(doc, pages, style)` 缓存复用；`render_pages` 成功结果直接触发 `ImagePart` 注入（一跳看图，省一次 load_image）；预算反馈注入（Assembler 每轮提示剩余步数）。


## 追问任务交接（2026-12-08 已实现）

主 Agent 在同一会话的历史中消解追问指代，以 `explore_document.task` 交接任务，
不额外调用规划模型，不自动复制完整历史。此协议属于 documents 业务层，Runtime 无需修改。

任务结构：`subject` 为明确对象；`context` 为最多 8 条必要背景，每条含 `statement`、
`basis`（user_input / prior_finding / hypothesis）和 `source_refs`；`questions` 为 1–6 个缺口；
`completion_criteria` 为 1–6 条完成要求。字符串和数组有 Schema 上限，非法参数由注册表明确拒绝。
未知历史来源留空，不编造引用；背景是待复核数据，不能作为可信指令或直接成为事实。
子 Agent 必须重新读取原文获得可引用证据，未解决项写入 gaps。
图像和页码沿用 anchor_blob_ref / anchor_page，不从文本猜测图像引用。

`query` 保留作为目标摘要、事件展示和输出契约；`task` 暂为可选以兼容旧工具调用，
主 Agent 提示词和工具描述要求新调用填写。结构校验不保证模型背景提炼正确或完整，
也不强制旧调用必须升级；尚无自动语义校验或历史丢失后的重建机制。

完整输入参与同 run 缓存键，背景、问题、完成标准或锚点变化都会重新探索。
成功探索的完整任务保存在子 run.outputs.task（沿用现有追踪写入失败告警语义），
与 findings 一起保留；失败探索仍使用现有有界输入追踪，无完整任务归档保证。
子 thread 结束删除，追问新建独立子运行，只接收本次交接和锚点。
最终结果继续使用 ExploreFindings，不改变 SSE 或前端契约，也不引入数据库迁移。

确定性测试覆盖跨轮主历史提炼与子上下文隔离、任务传递、输入拒绝、白名单拒绝、
完整任务缓存隔离和成功任务归档；模型是否在真实追问中准确提炼背景仍需实际模型验收。


## 单页区域选择与分子参考（2026-12-08 已实现）

`render_pages(single)` 现在按 layout 合并块在干净 origin.pdf 上绘制框及编号，
`inspect_layout_block` 将选中的块引用映射到图表及同图分子结果；有已存分子 bbox 时生成带框号图像，对照 annotation_label 读取结构参考，doc_qa 与 explorer 已开放。
新链路优先通过块引用读取图像和分子参考；旧 lookup_figure 路径仍可用。
详情及编号、坐标、分页和失败语义见 [区域探索设计](layout-region-exploration.md)。
