# 子 Agent 探索过程展示 — 前端实施细节（web/）

> 状态：**已实现（2026-12-03）**。按 §6 任务清单实施完成：`npm run build` 通过 + `molSummary` Node 冒烟断言通过（§2.2 修正项全部落地）；§7 手动验收清单（真实论文 + 浏览器）待联调执行。实现同步记录于根 `CHANGELOG.md` Unreleased 与 `web/docs/CODEMAP.md`。
> 契约权威：后端 `docs/design/explorer-subagent.md`（§8 SSE、§9 回看端点）+ 实际代码（`api/conversations.py`、`api/agents.py`，见 §2 核实锚点）。
> 配套阅读：`web/docs/CODEMAP.md`（前端现状）、`web/docs/MOLECULAR-PLAN.md`（分子层——`context_note` 摘要是探索的输入锚点，本规划在其上追加页码括注）、`web/docs/PDF-VIEWER-PLAN.md`（查看器，chips/附件机制沿用）。

## 1. 目标与范围

后端子 agent 自主探索（`explore_document` 工具 + explorer 子 Runtime）已实现，前端负责：

1. **实时过程展示**：SSE `explore.*` 事件 → 流式气泡内插入探索区块（子 agent 思考 token 流 + 工具步骤徽标）；
2. **折叠交互**：`explore.end` 后区块折叠为摘要行（「🔍 已探索 N 步 · conclusion」），点击展开/收起；
3. **历史回看**：历史 assistant 消息尾部「🔍 探索轨迹」按钮 → 调 `GET /runs/{run_id}/children` 懒加载，复用同一区块组件渲染；
4. **页码锚点**：`context_note` 分子摘要每图段段尾括注页码（`…，smiles为X（该图位于文档第 N 页）`），让主 agent 发探索 query 时天然带页码锚点。

**范围外（明确不做，写入边界）：**

- 探索触发 UI（模型自主判断，无显式按钮/开关）；
- 探索过程逐 token 落库回放（回看按步骤渲染，非逐字动画）；
- 手动重跑探索/探索管理界面（后端未提供入口）；
- 主 agent 工具徽标改造（现状 `tool.start/end` 徽标已满足多步展示，仅样式沿用）。

## 2. 后端完成情况核实（2026-12-03，逐项对照代码）

### 2.1 已实现清单

| 能力 | 后端锚点（已核实） | 结论 |
|---|---|---|
| SSE `explore.*` 五事件转发 | `drugpaper/api/conversations.py:96-145`（`_QueueStreamCallback` 覆盖 5 方法，`put_nowait` 直达 SSE 队列） | ✅ 与规划字段一致（除 §2.2-1 的 `error` 条件键） |
| `GET /api/v1/runs/{run_id}/children` | `drugpaper/api/agents.py:139-218` | ✅ 已挂载，响应见 §4（形状与规划有差异） |
| 7 天清理 | `api/app.py` lifespan `_explore_cleanup_loop`（每 24h；`purge_expired_explorations` 删 runs 行+子行+jsonl） | ✅ |
| `args_summary` | `documents/explorer.py:104-110`（JSON dumps 或 raw_arguments，**120 字截断**） | ✅ |
| `explore.end` 语义 | `documents/explorer.py`：成功 `conclusion=findings.conclusion, error=None`；失败 `conclusion="", error=原因` | ✅（见 §2.2-2） |
| findings 回看数据源 | `_persist_findings` 直写子 run 行 `outputs.findings`（不走 tracer summarize，**完整原文**） | ✅ |
| 端点测试 | `tests/unit/test_explorer.py:656-736`（children 含步骤/空列表/跨用户 404）、`test_purge_expired_explorations` | ✅ |

### 2.2 与原规划的差异（类型与实现以本节为准）

| # | 原规划 | 后端实际 | 前端修正 |
|---|---|---|---|
| 1 | `SseExploreEnd.error: string \| null` | `error` 是**条件键**：`conversations.py:142` `**({"error": error} if error else {})`——成功时整个键缺省 | 类型 `error?: string`；store 读取 `ev.data.error ?? null` |
| 2 | `conclusion` 失败为 null | 失败时后端传**空字符串** `""` | store 映射 `conclusion: ev.data.conclusion \|\| null`（空串归一为 null） |
| 3 | `RunChildStep` 单一接口（name/args/text/ok 均「model_call 为 null」） | tool_call 项：`{run_id, run_type, name, args, ok, started_at, outputs}`（**多 `outputs` 键**）；model_call 项：`{run_id, run_type, text, started_at}`（**无 name/args/ok 键**，`agents.py:186-207`） | 判别联合 `RunChildToolStep \| RunChildModelStep`（§4） |
| 4 | `RunExploration.status: "answered" \| "budget_exhausted" \| "error"` | `child.status` = run_end 的 stop_reason **原文**（`tracing/db.py:120`），另可能出现 `validation_failed`、`running`（运行中断悬挂行）、`unknown` | 类型放宽 `status: string`；映射逻辑 `answered 且 findings 非空 → ok=true`，其余 → ok=false（不依赖枚举完备） |
| 5 | 回看 `query` = query 原文 | 成功探索：`findings.query`（原文）；**失败探索**：`inputs.user_input` 的 summarize 摘要（`tracing/jsonl.py:17` SUMMARY_CHARS=200，可能是 TextPart 列表的 repr 截断形态） | 头部完整显示（可换行，无省略号）；类型保持 `string` |
| 6 | `explore.end.steps`（number）与 `ExplorationState.steps`（工具数组）同形 | 前者 = runtime 总步数（含模型轮），后者 = 工具调用序列，**含义不同** | `ExplorationState` 增 `stepCount: number \| null`（end 写入权威值）；头部「N 步」优先取它，回看时取全部子行数 |
| 7 | `ExplorationState` 无 error 字段 | 失败态头部需显示 error 摘要（§5.3 失败态） | 增 `error: string \| null` |
| 8 | 回看 steps 含 model_call 文本 | model_call 的 `text` 是 200 字摘要（非原文思考流） | **不展示**（诚实边界：摘要≠思考流）；回看只映射 tool_call 项，与实时态形状一致 |

## 3. SSE 契约（照后端实现修正；`types/index.ts` 据此实现）

```ts
export interface SseExploreStart {
  explore_id: string;
  query: string;
}
export interface SseExploreToken {
  explore_id: string;
  delta: string;
}
export interface SseExploreToolStart {
  explore_id: string;
  call_id: string;
  name: string;
  args_summary: string; // 后端 500 字截断（blob_ref 必须完整：参数解析 + 图像缩略依赖完整 JSON）
}
export interface SseExploreToolEnd {
  explore_id: string;
  call_id: string;
  name: string;
  ok: boolean;
  refs_count: number;
}
export interface SseExploreEnd {
  explore_id: string;
  ok: boolean;
  steps: number;           // runtime 总步数（含模型轮）
  conclusion: string;      // 失败时为 ""（前端归一 null）
  error?: string;          // 条件键：仅失败时存在（§2.2-1）
}
// 并入既有 SseEvent 判别联合（types/index.ts:213-220）：追加 5 个成员
```

`api/sse.ts` 无需改动（分帧/`parseFrame` 按 event 名通用分发，已核实）。

## 4. children 回看契约（照后端 `agents.py:139-218` 修正）

```ts
export interface RunChildToolStep {
  run_id: string;
  run_type: "tool_call";
  name: string | null;      // DbTracer 写的 component（工具名）
  args: Record<string, unknown> | null;
  ok: boolean | null;        // 行 status == "ok"
  error: string | null;      // 工具失败原因（成功 null）
  started_at: string | null;
  outputs: Record<string, unknown> | null; // {output 结果文本（200 字摘要）, refs 数量, truncated}
}
export interface RunChildModelStep {
  run_id: string;
  run_type: "model_call";
  text: string | null;      // 200 字摘要（可能为空——纯 tool call 响应）
  tool_calls: string[];     // 该轮发起的工具名（含 submit_answer）——"每一步"的还原依据
  started_at: string | null;
}
export type RunChildStep = RunChildToolStep | RunChildModelStep;

export interface ExploreFindingItem {
  kind: string;             // "text" | "figure" | "page" | "molecule"
  ref: string;              // seg_* | blk:{p}:{i} | page:{n} | blob_ref
  page_idx: number | null;
  quote: string | null;
  relevance: string;
}
export interface ExploreFindings {
  query: string;
  findings: ExploreFindingItem[];
  conclusion: string;
  gaps: string[];
  confidence: string;       // "high" | "medium" | "low"
}
export interface RunExploration {
  explore_id: string;       // outputs.explore_id，兜底 f"explore-{run_id}-{index}"
  query: string;            // 成功=findings.query 原文；失败=user_input 摘要（§2.2-5）
  status: string;           // stop_reason 原文（§2.2-4）
  steps: RunChildStep[];    // 按 started_at 排序的全量子行
  findings: ExploreFindings | null; // 失败/清理前丢失为 null
}
export interface RunChildren {
  run_id: string;
  agent_steps: RunChildStep[]; // 主 agent 的模型轮与工具调用（含 explore_document；explorer 子 run 行不在其中）
  explorations: RunExploration[]; // 无探索 → []
}
```

- `api/client.ts` 新增 Runs 分组：`getRunChildren(runId: string): Promise<RunChildren>` → `request(\`/runs/${runId}/children\`)`；
- 404（不存在/跨用户）走既有 `ApiError` 通道，调用方 alert。

## 5. 组件与数据流设计

```text
src/
├── types/index.ts         + 5 个 SseExplore*、Run/ExploreFindings 系（§3/§4）
├── api/client.ts          + getRunChildren(runId)（Runs 分组）
├── lib/exploration.ts     新增：ExplorationState/Step 接口 + RunChildren → ExplorationState[]
│                          转换纯函数（§5.1/§5.2；依赖方向 lib → types，不碰 store/api）
├── lib/molSummary.ts      buildMoleculeContextNote 签名扩展：picks 带 page，段尾括注页码（§5.6）
├── stores/app.ts          + streaming.explorations 状态族、handleSse 5 分支、
│                            explorationTrails 回看缓存 + loadRunChildren（§5.1/§5.5）
└── components/
    ├── ExplorationBlock.vue  新增：探索折叠区块（实时+回看复用，§5.3）
    └── ChatMessages.vue      流式气泡挂载区块 + 历史消息「探索轨迹」入口（§5.4）
```

### 5.1 状态接口（定义在 `lib/exploration.ts`，store/组件 import——依赖方向 lib → types）

```ts
export interface ExplorationStep {
  call_id: string;
  name: string;
  args_summary: string;
  ok: boolean | null;      // null = 进行中
  run_type?: "tool" | "model"; // tool（默认，实时态唯一）；model = 回看穿插的模型轮
  text?: string;           // model 步骤的该轮模型响应文本（200 字摘要，如实展示）
}
export interface ExplorationState {
  explore_id: string;
  query: string;
  text: string;             // 子 agent 思考文本累积（explore.token 拼接）；回看为空（model 步骤承载）
  steps: ExplorationStep[]; // 实时态 = 工具序列；回看 = 工具+模型轮穿插（started_at 时序）
  conclusion: string | null; // explore.end 写入（"" 归一 null）
  ok: boolean | null;       // null = 进行中
  stepCount: number | null; // explore.end 的权威总步数；回看 = 全部子行数（§2.2-6）
  error: string | null;     // explore.end.error（§2.2-7）；回看由 status 映射
}
// stores/app.ts：StreamingState 增字段 explorations: ExplorationState[]（类型从 lib/exploration 导入）
```

- **两处重置点**（`send()` 开头 L208 与 finally L250 的对象字面量）同步补 `explorations: []`；`message.end` / `error` / 取消 → `refreshMessages()` 权威替换后，`explorations` 随 `streaming` 整体重置（区块消失；历史回看走 §5.4 懒加载）；
- `handleSse`（L262-299 switch）增 5 个分支，按 `explore_id` 定位或新建：
  - `explore.start`：`explorations.push({explore_id, query, text: "", steps: [], conclusion: null, ok: null, stepCount: null, error: null})`（同 id 已存在则跳过——防御重复事件）；
  - `explore.token`：定位 → `text += delta`；
  - `explore.tool.start`：定位 → `steps.push({call_id, name, args_summary, ok: null})`；
  - `explore.tool.end`：定位 step（`steps.find(s => s.call_id === ev.data.call_id)`）→ `ok = ev.data.ok`；
  - `explore.end`：定位 → `ok = ev.data.ok`、`conclusion = ev.data.conclusion || null`、`stepCount = ev.data.steps`、`error = ev.data.error ?? null`；
- 多轮探索并存：数组按 `explore_id` 区分，渲染顺序 = 事件到达顺序；
- 失败时 `conclusion` 与 `error` 的关系：后端保证失败时 conclusion=""（§2.2-2），前端头部失败态只显示 error，成功态只显示 conclusion。

### 5.2 `lib/exploration.ts` 回看转换（纯函数，不依赖 store/api）

```ts
export function runChildrenToExplorations(children: RunChildren): ExplorationState[] {
  return children.explorations.map((ex) => {
    const f = ex.findings;
    const ok = ex.status === "answered" && f !== null;
    return {
      explore_id: ex.explore_id,
      query: f?.query ?? ex.query,          // 成功取原文；失败为摘要（展示侧截断）
      text: "",                             // 回看无逐字思考流（由 model 步骤 text 承载）
      steps: trailSteps(ex.steps),          // 保持后端 started_at 时序：模型轮与工具轮穿插
      conclusion: f?.conclusion ?? null,
      ok,
      stepCount: ex.steps.length,           // 全部子行数（模型轮+工具轮）
      error: ok ? null : trailFailureMessage(ex.status),
    };
  });
}

function trailSteps(steps: RunChildStep[]): ExplorationStep[] {
  return steps.map((s) =>
    s.run_type === "tool_call"
      ? { call_id: s.run_id, name: s.name ?? "", args_summary: s.args ? JSON.stringify(s.args) : "", ok: s.ok, run_type: "tool" }
      : { call_id: s.run_id, name: "", args_summary: "", ok: null, run_type: "model", text: s.text ?? "" },
  );
}
```

### 5.3 `ExplorationBlock.vue`（核心新组件）

```text
┌────────────────────────────────────────────┐
│ 🔍 已探索 5 步 · conclusion 摘要（一行） [▾] │  ← 折叠态头部（点击切换）
├────────────────────────────────────────────┤
│ （思考流：子 agent 中间文本，滚动区域）        │  ← 展开态（实时态）
│ ┌─ 步骤卡 ─────────────────────────────┐   │
│ │ ● search_layout          进行中…/完成  │   │  ← 工具名 + 状态（dot 状态机）
│ │   query: "synthesis route…"（强制换行）│   │  ← 参数详情（解析 JSON 键值行，
│ │ ● load_image               完成        │   │     持久显示不随完成消失）
│ │   blob_ref: sha256:…                 │   │
│ │   [缩略图 84px]（blobUrl 渲染）         │   │  ← 参数中 blob 引用 → "看了哪张图"
│ │ ┄ 模型轮响应 ┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┐   │   │  ← 回看态穿插 model 轮文本
│ │ ┄ （200 字摘要，dim 样式）         ┄┄   │   │     （按 started_at 时序穿插）
│ └──────────────────────────────────────┘   │
│ ── conclusion（探索结束显示，dim 样式）       │
└────────────────────────────────────────────┘
```

- Props：`exploration: ExplorationState`（实时流式态与回看转换态同形状，复用渲染）；
- **折叠状态本地 ref（不进 store——回看区块与实时区块互不影响）**：
  ```ts
  const collapsed = ref(props.exploration.ok !== null); // 回看（初始即终态）→ 折叠
  watch(() => props.exploration.ok, (ok, prev) => {
    if (prev === null && ok !== null) collapsed.value = true; // explore.end → 折叠
  });
  ```
- 头部文案（computed）：
  - `ok === null`：`🔍 正在探索：{query}`（默认展开）；
  - `ok === true`：`🔍 已探索 {stepCount ?? steps.length} 步 · {conclusion 截断}`（§2.2-6）；
  - `ok === false`：`🔍 探索失败 · {error 截断}`（红色，`.fail` 类）；
  - 头部摘要**完整显示不截断**（无省略号；query ≤500 / conclusion ≤2000 / error 为后端契约上限，头部 CSS 已支持换行）；
- 展开态分区：
  1. 思考流 `exploration.text`（实时态）：`pre-wrap` 纯文本、`max-height: 180px` 区内自动滚底（`nextTick` 后设置，不影响外层消息列表滚动）；
  2. **步骤卡列表（每一步完整可见）**：工具步骤 = 状态行（dot + 工具名 + 进行中…/完成/失败）+ **参数详情行**（`args_summary` 解析 JSON 键值逐行展示，**持久显示不随完成消失**——完成后参数仍可见是"每一步做了什么"的关键；解析失败原文显示）+ **blob 缩略**（参数值匹配 `^sha256:[0-9a-f]{16,}$` 的以 `blobUrl` 渲染 84px 缩略图——`load_image` 看了哪张图 / `render_pages` 渲染的页面直接可视化）；model 步骤（回看态）= 「模型轮响应」标签 + 200 字摘要文本（dim）；
  3. conclusion：`exploration.conclusion` 非空时 dim 样式显示；失败态显示 `error` 原文（不截断——回看排查需要完整原因）；
- **强制换行**：全部文本容器（思考流/参数/模型轮文本/conclusion/error/主级与区块徽标 args）`overflow-wrap: anywhere; word-break: break-word`——长 token（SMILES / blob_ref / URL）不换行会撑破容器宽度，后续内容不可见（用户反馈问题）；
- 样式 `style.css`：`.explore-block/head/caret/head-text`、`.explore-step`（步骤卡：边框圆角、model 虚线）、`.explore-step-head`（dot 状态机复用 `@keyframes pulse`）、`.explore-args/arg-line/arg-key`、`.explore-thumbs`（缩略图 flex-wrap）、`.explore-step-kind/step-text`、`.explore-conclusion/error`、`.explore-trail-btn/trail-empty`。

### 5.4 `ChatMessages.vue` 集成与历史回看

**流式气泡**（L53-64）：在工具徽标循环（L56）之后、`MarkdownContent` 正文（L61）之前插入：

```html
<ExplorationBlock v-for="ex in store.streaming.explorations" :key="ex.explore_id" :exploration="ex" />
```

- 主 agent 调 `explore_document` 时主级徽标与探索区块并存：徽标列表（含该工具的 start/end）在前、explorations 区块在中间——多轮探索时后续轮的徽标会追加在全部区块之前（徽标列表是主循环扁平记录，可接受，与规划一致）；
- 自动滚动 watch（L17-21）触发数组追加 `store.streaming.explorations.length`（新探索开始时滚一次；区块内文本滚动由组件自理）。

**历史回看**：assistant 消息（citations 之后）尾部入口，仅当 `m.run_id` 非空：

- 组件本地状态（不进 store 的 UI 态）：
  ```ts
  const openTrails = ref(new Set<string>()); // run_id → 已展开
  const trailsLoading = ref(new Set<string>()); // 防重复点击
  async function toggleTrail(runId: string): Promise<void> {
    if (openTrails.value.has(runId)) { openTrails.value.delete(runId); return; }
    if (!store.explorationTrails.has(runId) && !trailsLoading.value.has(runId)) {
      trailsLoading.value.add(runId);
      try { await store.loadRunChildren(runId); }
      catch (e) { alert(e instanceof Error ? e.message : "探索轨迹加载失败"); return; } // 显式失败，不静默
      finally { trailsLoading.value.delete(runId); }
    }
    openTrails.value.add(runId);
  }
  // 切会话 → 清空（回看数据权威在后端，会话内不重复请求；切走即弃）
  watch(() => store.currentConversationId, () => { openTrails.value.clear(); });
  ```
- 展开渲染：`store.explorationTrails.get(m.run_id)` 非空数组 → 逐个 `ExplorationBlock`（默认折叠，§5.3 初始 ref）；空数组（或 findings 全空但行在）→ 灰字提示「探索记录已清理（7 天）或本次回答无探索」；
- 按钮文案：`🔍 探索轨迹`（loading 时「加载中…」禁用）；
- 权威替换语义不变：`message.end` 后 `refreshMessages()` 替换消息，流式区块消失，回看入口接管。

### 5.5 store 回看动作（`stores/app.ts`）

```ts
const explorationTrails = ref<Map<string, ExplorationState[]>>(new Map());

/** 懒加载并缓存一次（按 run_id 键控；失败抛 ApiError 由调用方 alert）。 */
async function loadRunChildren(runId: string): Promise<void> {
  if (explorationTrails.value.has(runId)) return;
  const children = await api.getRunChildren(runId);
  explorationTrails.value.set(runId, runChildrenToExplorations(children));
}
```

- 切会话清空：复用既有 `watch(currentConversationId)` 或新增一行 `explorationTrails.value.clear()`（与 `openTrails` 清空联动）；
- 404（跨用户/不存在）与网络错误统一 `ApiError` → ChatMessages alert。

### 5.6 `lib/molSummary.ts` 页码括注

```ts
// 签名扩展：携带 pick 的 page（ContextPick.page，0-based，与 chips 显示 P{page+1} 同源）
export function buildMoleculeContextNote(
  byImgPath: Map<string, MolecularFigure>,
  picks: Array<{ imgPath: string | null; page: number }>,
): string | null
// figureSegment(figure, page) 每图段末尾追加：
//   `图中红色方框，编号为0的分子，smiles为X，编号为1的分子，smiles为Y（该图位于文档第 {page + 1} 页）`
// imgPath 为 null 的 pick 跳过（非图表来源本就不入摘要）
```

- `store.send()` 调用处（L224-228）同步改传全量 picks 映射：`contextPicks.value.map(p => ({ imgPath: p.imgPath, page: p.page }))`（原 `noteImgPaths` 过滤逻辑移入 `buildMoleculeContextNote` 内部跳过）；
- 格式与已验证的摘要原文兼容：仅段尾追加括注，不动分子片段格式（`编号为N的分子，smiles为…` 与 markush `esmi` 追加规则原样保留）。

### 5.7 数据流（探索时序）

```text
后端 explore_document 工具（ToolContext.stream 代理回调 → _QueueStreamCallback → SSE）
  → explore.start → store 新建 ExplorationState（展开态）
  → explore.token × N → text 累积（区块内实时滚动）
  → explore.tool.start/end × N → steps 徽标状态机（ok: null→true/false）
  → explore.end → conclusion/error/stepCount + collapsed=true → 区块折叠
  → （主 agent 继续作答 → token 流 → message.end → refreshMessages 权威替换）
  → 刷新页面后：消息 run_id →「探索轨迹」→ getRunChildren 懒加载 → 转换 → 同一区块组件
```

## 6. 分阶段任务清单（文件/函数级）

| # | 任务 | 改动点 | 验收 |
|---|---|---|---|
| 1 | 类型 | `types/index.ts`：+5 个 `SseExplore*`（`error?` 条件键）、SseEvent 联合 +5 成员、+`RunChildToolStep/RunChildModelStep/RunChildStep/ExploreFindingItem/ExploreFindings/RunExploration/RunChildren` | `vue-tsc` 通过 |
| 2 | API | `api/client.ts`：+Runs 分组 `getRunChildren(runId)` | 类型对齐 §4 |
| 3 | 转换纯函数 | `lib/exploration.ts` 新建：`runChildrenToExplorations` + `trailFailureMessage` | 独立可测（无框架依赖）；§2.2-4/5/6/7/8 语义正确 |
| 4 | store | `stores/app.ts`：`ExplorationState`（含 error/stepCount）、`StreamingState.explorations`、`send()` 两处重置补 `explorations: []`、`handleSse` +5 分支、`explorationTrails` + `loadRunChildren` + 切会话清空、L224-228 note 传参改造 | 事件驱动状态机正确（多轮按 id 区分、end 折叠、error 条件键归一） |
| 5 | 区块组件 | `ExplorationBlock.vue` 新建 + `style.css` 追加 `.explore-*` 类 | §7 清单 2–6 |
| 6 | 集成 | `ChatMessages.vue`：流式气泡挂载（徽标后/正文前）+ watch 滚动数组追加 + 历史回看按钮/懒加载/空态提示/alert | §7 清单 1/7/8/9 |
| 7 | 页码括注 | `lib/molSummary.ts` 签名扩展 + 段尾括注；`stores/app.ts` 调用处传 picks | §7 清单 10；Node 冒烟格式断言（临时脚本跑完删除） |
| 8 | 构建与文档 | `npm run build`；`web/docs/CODEMAP.md`（§2 目录/§3.2 API/§3.3 类型/§3.4 store/§3.5 组件/§5 端点表/§8 边界）；根 `CHANGELOG.md` Unreleased；本文件状态头改「已实现」 | build 通过；文档与实现一致 |

依赖：1 → 2 → 3 → 4 → 5 → 6；7 独立可并行；8 最后。后端已就绪（§2.1），无需联调等待。

## 7. 手动验收清单（真实论文 + 浏览器）

1. 提问"Figure 1 两个化合物的合成路线"（上下文仅 SMILES 摘要）→ 模型自主发起探索：流式气泡出现「🔍 正在探索：query」区块，默认展开。
2. 区块内实时出现：子 agent 思考文本流 + 步骤徽标（search_layout / render_pages / load_image 依次 `进行中→✓/✗`）。
3. 探索结束 → 区块折叠为「🔍 已探索 N 步 · conclusion 一行摘要」；主回答继续打字机流出并引用页码/块（citations 含 `blk:`/`page:` ref）。
4. 点击折叠头展开：完整思考文本 + 步骤列表 + conclusion；再点收起。
5. 探索失败场景（后端预算尽）→ 区块红色「🔍 探索失败 · 原因」（展开可见完整原因与已执行步骤）；主回答如实说明信息不足（不编造）。
6. 一轮内多轮探索（两个信息缺口）→ 两个区块按 id 独立渲染、独立折叠。
7. 发送完成 `message.end` 权威替换 → 流式区块消失；历史消息尾部出现「🔍 探索轨迹」按钮。
8. 点击「探索轨迹」→ 懒加载子 run 树 → 同款区块（默认折叠）渲染；Network 确认 `GET /api/v1/runs/{run_id}/children`；重复点击收起再展开**不重复请求**（会话内缓存）。
9. 刷新页面重开该会话 → 重复 8（回看不依赖前端缓存，权威在后端）。
10. 选中图表加入上下文发送 → Network 抓包 `context_note` 逐字含段尾「（该图位于文档第 N 页）」；模型探索 query 引用该页码锚点。
11. 7 天后（或后端手动触发清理）点击「探索轨迹」→ 提示"探索记录已清理（7 天）或本次回答无探索"，消息与结论不受影响。
12. `npm run build` 通过。

## 8. 已知边界（写入 CODEMAP §8，不说成已实现）

- 探索区块实时态仅在流式期间存在（`message.end` 权威替换后由回看入口接管）；刷新页面后不自动恢复展开。
- 回看按步骤渲染（工具调用 + 模型轮文本穿插，非逐 token 动画——后端 runs 表粒度）；model_call 的 `text` 是追踪层 200 字摘要（非完整思考流），回看时如实展示并视觉区分（dim 虚线卡）。
- 实时思考流（`explore.token`）是子 agent 各轮模型响应文本增量拼接，取决于模型是否在中间轮输出文本（vision 模型可能直接发 tool call 短文本）——过程完整性的兜底是步骤卡（工具名+参数+图像缩略持久显示）。
- 工具参数展示依赖 `args_summary`（实时 500 字截断/回看 args 摘要 200 字/字符串值）：`load_image` 的 blob_ref（sha256+64hex）可完整展示并渲染缩略图。
- 回看失败探索的 `query` 是后端追踪层摘要（可能为列表 repr 截断形态），展示截断容错，非原文（成功探索为 findings.query 原文）。
- 探索触发无显式 UI（模型自主）；无手动重跑入口。
- 回看 7 天窗口：超期后端清理，前端如实提示；会话内回看缓存切会话即弃（权威在后端）。
- `explore.token` 只含子 agent 中间思考（结构化提交不透出），后端契约保证（`explorer-subagent.md` §8 细节）。
- 非流式请求（`sendMessage`）后端不发射 `explore.*`（探索照常执行）——前端流式路径不受影响，回看数据两路径一致。
