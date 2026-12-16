# web 前端 CODEMAP

使用流程与主子 Agent/工具/Skill 总览见 [Agent 工作流程与能力说明书](../../docs/agent-workflow-guide.md)。

> 更新日期：2026-12-13。编号、聊天图表及追问链路以本文当前契约为准；最终解析节点图见末节。

本文档是 `web/` 前端子项目的代码地图，供后续智能体和人快速定位代码。描述均基于当前仓库真实实现，不包含计划中的能力（未实现项见 §8）。

前端对应的后端 API 契约、SSE 事件序列详见仓库根设计文档 §6.2；后端实现位于 `drugpaper/`（conversations / documents / blobs 等服务）。本目录自身只有前端。

已实现：子 Agent 探索过程展示（`web/docs/EXPLORER-PLAN.md`，后端 `docs/design/explorer-subagent.md` 契约）——SSE `explore.*` 实时区块 / 历史回看 / 选图自动定位与分子框摘要。

## 1. 技术栈与形态

- **框架**：Vue 3.5（`<script setup>` + Composition API）+ TypeScript 5.6（strict）。
- **状态管理**：Pinia 2（单一 store：`src/stores/app.ts`）。
- **路由**：Vue Router 4（`createWebHistory`）。
- **构建**：Vite 6 + `vue-tsc -b`（构建前类型检查）。
- **HTTP**：原生 `fetch`，无 axios；SSE 亦用 `fetch` + `ReadableStream` 手工解析（`EventSource` 不支持 POST 与自定义头）。
- **PDF 渲染**：`pdfjs-dist` 4.10（worker 经 Vite `?url` 标准模式，配置集中在 `src/lib/pdf.ts`）。
- **文本渲染**：`markdown-it`（Agent 回答与弹窗 OCR 文本，`html:false, linkify:false` 防注入）。
- **样式**：单一全局 `src/style.css`（CSS 变量主题），无 UI 组件库、无 CSS 预处理器。
- **无浏览器测试框架、有 Node 纯函数契约检查、无 ESLint/Prettier 配置**（见 §8）。

```bash
npm run dev        # 开发服务器，端口 5173，/api 代理到 BACKEND_URL
npm run build      # vue-tsc -b && vite build → dist/
npm run preview    # 预览构建产物，端口 4173，同样走代理
npm run dev:lan    # --host 0.0.0.0，局域网访问
```

## 2. 目录结构

```text
web/
├── index.html              # 唯一 HTML 入口（挂载 #app）
├── package.json            # 依赖与脚本
├── vite.config.ts          # @ 别名、dev/preview 代理
├── tsconfig.json           # 项目引用容器（app + node 两个 project）
├── tsconfig.app.json       # src/ 的编译配置
├── tsconfig.node.json      # vite.config.ts 的编译配置
├── dist/                   # 构建产物（生成物，勿手改）
└── src/
    ├── main.ts             # 应用入口：createApp + Pinia + Router
    ├── App.vue             # 布局壳（双栏；查看器打开时三栏），挂载时加载侧边栏
    ├── style.css           # 全局样式与主题变量
    ├── env.d.ts            # Vite 类型声明
    ├── api/
    │   ├── client.ts       # REST 封装（/api/v1）
    │   └── sse.ts          # SSE 流式消费
    ├── lib/
    │   ├── pdf.ts          # pdfjs worker 配置 + 文档实例 LRU + duck 类型
    │   ├── layout.ts       # layout.json 容错解析 + 块分类 + 图片路径解析
    │   ├── textContext.ts  # 文本附件去重身份与独立数量/字符预算
    │   ├── mergedText.ts   # 空文本热区与完整合并段落的文字匹配
    │   ├── figureClassification.ts # 分类中文名及区域/图像/layout/job匹配
    │   ├── molSummary.ts   # 选图定位/分子框摘要、路径与版本匹配、聊天唯一 blob 匹配
    │   ├── exploration.ts  # 两层叙事形状：ExplorationState（子 agent）+ AgentFlowStep（主流程条目，explore_document 配对探索区块）+ children 回看转换
    │   └── markdown.ts     # markdown-it 单例（html:false）
    ├── router/
    │   └── index.ts        # 路由表（仅 2 条）
    ├── stores/
    │   └── app.ts          # 唯一 Pinia store（全部业务状态与动作）
    ├── types/
    │   └── index.ts        # 与后端 Pydantic 一一对应的 TS 类型
    ├── components/
    │   ├── Sidebar.vue         # 侧边栏：会话列表 + 任务树
    │   ├── ChatMessages.vue    # 消息列表 + 流式气泡（含探索区块挂载 + 探索轨迹回看入口）
    │   ├── ChatFigure.vue      # 聊天图表 bbox/编号、放大与分子详情
    │   ├── ReferenceLink.vue   # 人类可读位置与右侧区域定位
    │   ├── ExplorationBlock.vue # 探索子 agent 过程折叠区块（实时 + 回看共用渲染）
    │   ├── Composer.vue        # 输入框 + 图片附件 + 文档上下文 chips（含 N 分子徽标）
    │   ├── DocumentCard.vue    # 任务文档状态卡 + 查看器入口 + 分子徽标/重跑按钮
    │   ├── PdfViewerPanel.vue  # 右栏 PDF 面板外壳（工具栏/状态条/滚动容器）
    │   ├── PdfPage.vue         # 单页：canvas 懒渲染 + 版面热区层
    │   ├── BlockPopup.vue      # 块详情浮层（文本/图像/分类/分子层/上下文）
    │   ├── FigureClassification.vue # 只读类型、需复核标记、依据、刷新与状态提示
    │   ├── BlockContextMenu.vue# 图表块右键菜单
    │   ├── MoleculeOverlay.vue # 分子 bbox 叠加层（弹窗图上：红/橙/灰框 + 编号角标）
    │   ├── MoleculeDetail.vue  # 单分子识别结果卡（smi/esmi/markush/状态/失败原因）
    │   └── PanelResizer.vue    # 聊天区/PDF 面板可拖拽分栏条
    └── views/
        └── ConversationView.vue  # 唯一页面视图
```

## 3. 模块详解

### 3.1 入口与布局

- **`src/main.ts`** — `createApp(App).use(createPinia()).use(router).mount("#app")`，全文件 9 行，无其他逻辑。
- **`src/App.vue`** — `<div class="layout">`：基础双栏（左 `Sidebar`，右 `ConversationView`）；查看器打开时（`store.viewerOpen`）切 `viewer-open` 四列网格（`286px / 1fr / 7px 分栏条 / var(--viewer-w)`），`--viewer-w` 由 store 的 `viewerWidth`（用户拖拽结果，localStorage 持久化）注入，null 时 CSS 默认 `clamp(360px,38vw,640px)`。≤760px 侧栏收窄，≤560px 面板 fixed 全屏覆盖（分栏条隐藏）。`onMounted` 触发 `store.loadSidebar()`。
- **`src/router/index.ts`** — 仅两条路由：
  - `/c/:conversationId` → `ConversationView`（`new` 为特殊值，表示未选中会话）；
  - `/` → 重定向到 `/c/new`。
- **`src/lib/pdf.ts`** — pdf.js 唯一初始化点（worker `?url`）+ 文档实例 LRU 缓存（`Map<docId#variant, PDFDocumentProxy>`，上限 4 = 双文档 × 双 variant；`releasePdf(docId)` 关闭查看器时销毁）。导出结构化 duck 类型 `PdfDocLike`/`PdfPageLike`/`RenderTaskLike`——pdfjs 类带 `#private` nominal 字段，跨 vue-tsc props 推断边界报结构不兼容，组件统一用这些接口（与官方类型结构兼容）。
- **`src/lib/layout.ts`** — `fetchLayout(url)`（模块级缓存，blob 内容寻址永不失效）+ `parseLayout`（容错：顶层非数组报错，坏页/坏块跳过）+ 块分类（`isFigureBlock`/`isTextBlock`）+ `figureImagePath`（`merged_img_path` 优先、无则回退 `img_path`）+ `blocksByPage`（页号→块索引）。
- **`src/lib/markdown.ts`** — markdown-it 单例（`html:false, linkify:false`：Agent 回答和 OCR 文本均按不可信输入处理）。

### 3.2 API 层（`src/api/`）

- **`client.ts`** — 所有 REST 调用的唯一出口，前缀 `/api/v1`（开发期由 vite proxy 转发）。
  - `ApiError`：统一错误类型，携带 `status` 与后端 `error.code`。
  - 私有 `request<T>()`：处理 204、解析统一错误体 `{ error: { code, message } }`。
  - 按资源分四组导出函数（均为裸函数，非 class）：
    - **Workspaces**：`createWorkspace(documentId, conversationId)`（返回 `created` 标志）、`listWorkspaces`、`getWorkspace`、`renameWorkspace`、`deleteWorkspace`。
    - **Conversations**：`createConversation`、`listConversations(limit=200)`、`getConversation`、`renameConversation`、`deleteConversation`、`listMessages`、`sendMessage`（非流式版）、`cancelConversation`。
    - **Documents**：`uploadDocument(file)`（FormData）、`getDocument`、`parseDocument`、`getDocumentViewer(id)`（查看器清单：渲染 PDF + layout.json + assets 图片映射；409 `NOT_PARSED`/`VIEWER_SOURCE_MISSING` 转 `ApiError`）。
    - **Runs**：`getRunChildren(runId)`（探索子运行回看树：explorations[] 含步骤摘要与 findings 原文；无探索空列表、跨用户/不存在 404）。
    - **Blobs**：`uploadImage(file)`（raw body + Content-Type，因非 JSON 单独实现）、`blobUrl(ref)`（图片展示 URL，`/api/v1/blobs/{ref}`）。
- **`sse.ts`** — `streamMessages(conversationId, content, imageBlobRefs, handlers)`：
  - `POST /conversations/{id}/messages` + `Accept: text/event-stream`，支持 `AbortSignal`。
  - 流开始前的 409/404/422 以普通 JSON 错误体返回，此处转抛 `ApiError`。
  - 流中按空行（`\n\n`）分帧，`parseFrame` 解析 `event:` / `data:` 两行，`JSON.parse` 后回调 `handlers.onEvent`。
  - 依赖方向：`sse.ts` → `client.ts`（复用 `ApiError`）。

### 3.3 类型层（`src/types/index.ts`）

与后端 Pydantic 模型一一对应（文件头注释标明来源：`conversations/service.py`、`documents/service.py`、`api/blobs.py`）。改后端模型时必须同步改这里，当前**无代码生成机制**，靠人工维护。

- 状态枚举：`DocumentStatus`、`IndexStatus`、`MessageStatus`、`StopReason`。
- 实体：`Message`、`Conversation`、`Workspace`（含可选 `document` 摘要和 `conversations`）、`Document`、`UploadedBlob`、`Citation`、`Usage`。
- 查看器：`ViewerFile`、`DocumentViewer`（对应后端 `viewer_manifest` 响应）；`LayoutBlock`/`LayoutPage`（layout.json 前端类型，字段宽松、未知块类型容错）。
- SSE：`SseMessageStart` / `SseToken` / `SseToolStart` / `SseToolEnd` / `SseMessageEnd` / `SseError`，加上探索组 `SseExploreStart/Token/ToolStart/ToolEnd/End`（`explore.end.error` 为条件键、失败时 `conclusion` 为空串），收束为判别联合 `SseEvent`（按 `event` 字段区分）。
- 探索回看：`RunChildToolStep`/`RunChildModelStep` 判别联合（children 端点两种 `run_type` 键集不同）、`ExploreFindingItem`/`ExploreFindings`/`RunExploration`/`RunChildren`（`status` 为 stop_reason 原文、放宽 string）。

### 3.4 状态层（`src/stores/app.ts`，核心文件）

唯一 store `useAppStore`，setup 风格，负责会话与查看器编排。主要区块：

1. **侧边栏数据**：`workspaces`、`plainConversations`（无 workspace 的会话）、`workspaceConversations`（`Map<wsId, Conversation[]>`）、`expandedWorkspaces`（展开状态，`Set`）。`loadSidebar()` 并行拉取两个列表后按 `workspace_id` 分桶，并以真实数据重算 `conversation_count`。本地维护函数：`addPlainConversation`、`moveConversationToWorkspace`、`removeConversation`、`updateConversationTitle`、`toggleWorkspace`。
2. **当前会话与消息**：`currentConversationId`、`messages`、`messagesLoading`。`openConversation(id)` 用模块级 `openSeq` 自增序号丢弃过期响应（用户快速切换会话时防串台）；`refreshMessages()` 同样校验会话未切换。
3. **发送（SSE）**：`StreamingState`（`active` / `assistantMessageId` / `text` / `toolCalls` / `explorations`），模块级 `abortController`。
   - `send(content, imageBlobRefs)`：先乐观 push 一条临时 `Message`（`id: optimistic-<ts>`）→ `streamMessages` → `handleSse` 逐事件更新：
     - `message.start`：记录真实 `assistant_message_id`，并把乐观消息 id 改写为真实 `user_message_id`；
     - `token`：追加 `streaming.text`；
     - `tool.start` / `tool.end`：维护 `toolCalls` 数组（`ok: null` → `true/false`）；
     - `explore.start/token/tool.start/tool.end/end`：维护 `explorations` 数组（`lib/exploration.ts` 的 `ExplorationState`，按 `explore_id` 区分多轮探索；`end` 写终态并归一 `error` 条件键与 `conclusion` 空串）；
     - `message.end` / `error`：调用 `refreshMessages()` 用**权威落库消息替换流式内容**；
     - AbortError（用户停止）：等 500ms 让后端 cancel 生成器 `finally` 落库，再 `refreshMessages`；
     - 其他错误：回滚乐观消息并 rethrow（Composer 侧恢复输入）；
     - finally：重置 streaming、`getConversation` 刷新标题（后端以首条消息前 30 字命名）。
   - `stop()`：先 `api.cancelConversation`（失败也继续），再 `abortController.abort()` 断流。
   - **探索轨迹回看**：`explorationTrails`（`Map<run_id, ExplorationState[]>`，会话内缓存）+ `loadRunChildren(runId)`（懒加载 children 端点一次，经 `lib/exploration.ts` 转换；失败抛 `ApiError` 由 ChatMessages alert）；`watch(currentConversationId)` 切会话即清空（权威在后端，重进重拉）。`send()` 内分子摘要改传全量 `contextPicks`（含 page），`molSummary` 自动附加页码、区域、图像身份和已有分子框号/状态。
4. **升级（PDF → 任务）**：`uploadAndUpgrade(file)`：`uploadDocument` → `createWorkspace(doc.id, convId)` 把当前会话绑进任务 → `moveConversationToWorkspace` 本地迁移 → 若新任务不在列表则 `getWorkspace` 补全 → 触发 `parseDocument`（**不等待**，`ALREADY_PARSING` 409 也继续）→ `pollDocument`：每 5s 轮询 `getDocument`，最多 120 次（10 分钟），到 `parsed`/`failed` 后 `loadSidebar()` 重建；轮询中检测到查看器文档进入 `parsing` → `markStale()`（面板显示过期横幅）。
5. **文档查看器（右栏 PDF 面板）**：`viewer*` 状态族（open/loading/error/stale/docId/manifest/layout/variant/pageNum/numPages/zoom/selectedBlock）+ `contextPicks`（图表块待发送附件，`composerAttachmentCount` 由 Composer 同步本地附件数，两者合计校验 16 上限）。
   - `openViewer()`：幂等（同文档重入直接返回）；并行拉清单 + `fetchLayout`；带过期响应丢弃（切换文档比对 `viewerDocId`）。
   - `closeViewer()`：重置全部状态 + `releasePdf(docId)` 销毁 pdf 实例（layout 缓存保留，重开秒开）。
   - `send()` 联动：流式正常结束且无 `error` 事件 → `clearContextPicks()`（失败/取消保留，与 Composer 附件恢复语义一致）。
   - `watch(currentWorkspace)`：切换到不同任务（或普通会话）→ `closeViewer()` + 清空 chips（不串到别的会话）；同任务会话间切换保持。
   - `addContextPick(block, page)`：经 `manifest.assets[figureImagePath(block)]` 解析 `blob_ref`；查不到返回错误消息（调用方 alert，不静默）；按 `blob_ref` 去重；chips 记录 `imgPath`（分子反查 key）。
   - `copySelectedBlock()`：复制原始 `text`（含 LaTeX 原文）；图表块复制 caption+footnote 拼接。
   - pdf.js 命令式 API（getDocument/render/destroy）不在 store——收敛在 `lib/pdf.ts` 与 `PdfViewerPanel`/`PdfPage`。
6. **分子流水线（查看器分子层）**：`moleculesStatus/Error/Data` 状态族（idle/loading/none/running/done/failed/error）+ `moleculesByImgPath`（computed：`img_path → figure` 反查）+ `pickMoleculeCount`（chip 徽标实时派生）。
   - `openViewer()` 内 `loadMolecules(docId)` 与清单/layout 并行拉取（`Promise.allSettled` 语义：分子层失败不阻断 PDF，独立降级为状态条）；请求序号 `moleculesSeq` 使切文档/关闭时过期响应与轮询作废。
   - `running` 时 5s 轮询 `GET /molecules`（局部树 + `progress` → 弹窗状态条 x/y）；`done/failed` 自然停。
   - `send()` 内注入：待发送 chips 经 `buildMoleculeContextNote`（传全量 picks 含 page，函数内跳过 `imgPath` 为 null 者）生成含自动定位及分子框映射的 `context_note` 传给 `streamMessages`（无成功识别时仍保留选图位置与已有检测框状态）；发送成功清 chips（既有逻辑），失败/取消保留（note 实时派生自然保留）。
   - `rerunMolecules(docId)`：调 API（202）→ 查看器开着则分子层立即进轮询；文档级轮询 `GET /documents`（`to_dict` 含 `molecular_status`）5s×120 至终态 → `loadSidebar()` 刷新 DocumentCard 徽标；409 抛 `ApiError` 由调用方 alert。
   - `closeViewer()`：停轮询 + 状态清空（不缓存分子数据，权威在后端，重开重拉）。

### 3.5 视图与组件

- **`views/ConversationView.vue`** — 唯一页面。watch 路由参数（`immediate`）触发 `store.openConversation`（跳过 `new`）。header 显示当前会话标题；当前会话属于任务时显示 `DocumentCard`，否则显示「上传 PDF 升级为任务」按钮（隐藏 `<input type="file" accept="application/pdf">`），选中后调 `store.uploadAndUpgrade`。
- **`components/Sidebar.vue`** — 三个区块：品牌区（硬编码 "Drugpaper" 文案）、「会话」（plain 会话列表）、「任务」（workspace 树，可展开/收起）。动作：新建会话（`createConversation(null)` 后 `router.push`）、任务内新建会话、删除会话（confirm 后 `deleteConversation` + 本地移除，若是当前会话则回首页）、删除任务（先记录当前会话是否属该任务，删除后 `loadSidebar` 重建，属则回首页）。任务行的 ⋮ 菜单用 `document` 级 `pointerdown` 监听实现点击外部关闭。
- **`components/ChatMessages.vue`** — 三态：无会话（空态）/ 加载中 / 消息列表。渲染历史消息（用户消息纯文本 + `ChatFigure` 图表缩略及分子框；assistant 正文通过 `MarkdownContent.vue` 渲染 Markdown，并含错误态 `⚠ error`、取消态、`citations` 引用列表；`run_id` 非空时尾部「🔍 过程轨迹」按钮 → 懒加载 children 端点展开**主 agent 流程时间线**：模型轮（→ 发起 X）小行 + 工具徽标卡（**参数键值行** `parseToolArgs` + 结果摘要 + 失败原因；参数中 blob 引用渲染缩略）——`submit_answer` 轮显示「提交最终答案」卡（正文摘录 400 字 + 引用列表）+ **`validation` 校验步骤**（✓/✗）；`explore_document` 徽标下**缩进嵌套** `ExplorationBlock`（子 agent 全过程）；缓存命中显示提示；本地 `openTrails`/`trailsLoading` Set、加载失败 alert 显式）。流式气泡：主 agent 工具徽标按时间线渲染（`explore_document` 徽标标注「派生子 agent 探索」，其下按 `hostCallId` 嵌套探索区块；未关联宿主的探索尾部平铺防御）+ 逐 token Markdown / "正在整理思路…"。watch `[messages.length, streaming.text, explorations.length]` 自动滚到底。
- **`components/ExplorationBlock.vue`** — 探索子 agent 过程折叠区块（实时与回看共用渲染，props 为 `lib/exploration.ts` 的 `ExplorationState`）：头部摘要**完整显示不截断**（进行中「🔍 正在探索：query」/ 成功「已探索 N 步 · conclusion」/ 失败红色「🔍 探索失败 · error」；可换行、无省略号）点击切换折叠；展开态 = **任务行**（子 agent 收到的信息需求）+ 思考流（pre-wrap 纯文本、max-height 240px 区内自动滚底）+ **轮次卡列表**（回看时模型轮与其发起的工具调用**合并为「第 N 轮 · 工具」单卡**：工具名+状态 dot + 参数详情键值行持久显示 + 执行结果区（`outputs.output` 200 字摘要、JSON 可解析则美化缩进、截断标注 + 引用数 + 失败原因）+ 参数及结果中的裸64位/旧 `sha256:` 图像引用渲染可放大缩略；`submit_answer` 合并为「提交最终答案」强调卡）+ 失败原因 + **「返回给主 agent」区**（回看 findings 完整版：conclusion + `[kind] ref · 第 N 页` 摘录/相关性列表 + 信息缺口 + 置信度；实时态仅 conclusion）。全部文本容器强制换行（`overflow-wrap: anywhere`）。折叠本地 ref（回看初始即终态 → 折叠；实时 `ok` 从 null → 非 null 时自动折叠）。
- **`components/Composer.vue`** — textarea + 附件逻辑。图片先经 `uploadImage` 上传为 blob，本地 `attachments` 数组暂存 `blob_ref`，发送时传引用（**不是**随消息上传文件）。文档上下文 chips（`store.contextPicks`）渲染在附件预览区（「▣ 文档 P{n} · 类型」样式区分，点击移除）；`watch(attachments)` 同步数量到 `store.composerAttachmentCount`（16 上限合计）；`submit()` 合并发送 `[...contextPicks refs, ...attachments refs]`，成功由 store 清 chips、失败恢复本地输入与附件（chips 由 store 保留）。Enter 发送、Shift+Enter 换行。`store.busy` 时按钮切换为「停止」（调 `store.stop()`）。
- **`components/DocumentCard.vue`** — 任务文档状态卡 + 「打开文档」按钮（`status==='parsed'` 才可用，查看器加载中显示「打开中…」），点击调 `store.openViewer()`。分子层：`molecular_status` 徽标（done/running/failed；none 不显示徽标但 parsed 时显示「重跑分子识别」入口，failed 时徽标+重跑并存）→ `store.rerunMolecules`（running 中按钮隐藏防误触，后端 409 兜底）。
- **`components/PdfViewerPanel.vue`** — 右栏外壳：工具栏（关闭 / 版面|原稿 toggle（origin 缺失禁用+tooltip）/ 页码输入+上下页 / 缩放 −+/适宽百分比）+ 状态条（loading / error+重试+返回版面 / stale 过期横幅）+ 滚动容器 + `BlockPopup` 挂载。watch `[manifest, variant]` 调 `loadPdf`（两种视图均使用干净 origin.pdf，版面模式额外叠加热区）；第 1 页 viewport 取基准页尺寸 + 初始适宽；页码双向同步（`watch(viewerPageNum)` 程序滚动带 suppress 标志，scroll 事件反推当前页）；Esc 分发（先关弹窗、再关面板）。
- **`components/PdfPage.vue`** — 单页：`IntersectionObserver`（root=滚动容器，rootMargin ±120%）懒渲染 canvas（渲染前 `cancel()` 旧 RenderTask 防同 canvas 并发；`devicePixelRatio` 物理尺寸；`renderSeq` 序号丢弃过期渲染）；占位尺寸按各页实际尺寸 × zoom，校验 layout 与原稿宽高比，异常显式提示；热区层每块一个 div（`bbox × zoom` 纯 CSS 定位；块内 `pointer-events:auto`、层容器 `none` 透传滚动；仅版面视图渲染 `showZones`）；hover 高亮（图表块红色系区分）；图表块 `@contextmenu.prevent` 打开 `BlockContextMenu`（文本块右键保留浏览器默认菜单）。
- **`components/BlockPopup.vue`** — 块详情浮层（遮罩居中 modal）：类型徽标 + 页码；文本块 `md.render(text)`（v-html，html:false）；图表块 `<img :src=assets[path].url>`（路径解析失败显示「图片缺失」占位）+ caption/footnote/sub_blocks 文本；「复制文本」按钮（`copySelectedBlock`，成功 2s「已复制」反馈；图表块无 caption/footnote 时禁用）；图表块「添加到会话上下文」按钮（与右键同一动作的可见入口，达 16 上限禁用）；点击遮罩关闭。分子层：弹窗头状态条（`moleculesStatus` 非 done 时显示"识别中 x/y"/"未配置"/失败原因）；图表图片外包 `mol-figure-wrap` 挂 `MoleculeOverlay`（有分子数据时）与 `MoleculeDetail`（点击某分子框后）。
- **`components/MoleculeOverlay.vue`** — 分子 bbox 叠加层：`bbox / figure.width|height` **百分比定位**（与弹窗图同源零换算，不依赖 img 加载时序/resize）；样式按状态区分——`recognized` 红实线 + 黑底白字编号角标、`detect_only` 橙虚线、`failed` 灰虚线；层容器 `pointer-events:none`、仅框上 `auto`（不遮挡图片交互）；点击框 emit 选中分子。`figure.width/height` 为 null（检测失败图）或无分子时不渲染。
- **`components/MoleculeDetail.vue`** — 单分子识别结果卡片：图片容器**底部中央绝对定位**（不跟随框，防小图/边缘溢出）；recognized 显示 SMILES（等宽、可复制，`smi ?? esmi` 兜底）+ esmi（markush 时必显示）+ groups 标注 + markush/SRU 徽标 + 置信度；`detect_only`/`failed` 如实显示 `error` 失败原因与状态说明；Esc 关闭（`stopPropagation` 先于弹窗的 Esc 分发）。
- **`components/BlockContextMenu.vue`** — 图表块右键菜单（单项「添加到会话上下文」，达上限禁用并提示）；定位相对所在 `PdfPage`（右缘 clamp 防裁剪）；外部关闭由 `PdfPage` 的 document `pointerdown` 监听处理（`$el.contains` 判断）。
- **`components/PanelResizer.vue`** — 聊天区与 PDF 面板之间的拖拽分栏条：`pointerdown` 捕获指针（`setPointerCapture`，移出元素仍可跟踪）→ `pointermove` 按指针 x 调 `store.setViewerWidth`（`innerWidth - clientX`，clamp：面板 ≥300px、聊天区保底 ≥320px）→ up/cancel 释放并移除 `<html>` 的 `panel-resizing` 锁定类（全局 `col-resize` 光标 + 禁选文本）。双击重置默认（38vw，清记忆）。拖拽只改容器宽度，不触碰 pdf.js zoom。

### 3.6 聊天图表与统一编号的代码入口

- **`components/ChatFigure.vue`**：复用 `MoleculeOverlay` 和 `MoleculeDetail`，缩略图与 Teleport 放大弹层使用相同 bbox/编号。点击图片放大、点击框查看结构，支持关闭按钮、遮罩和 Esc。
- **`components/ChatMessages.vue`**：按当前任务文档独立读取 `GET /documents/{id}/molecules`，列表共用一次读取；running 每5秒轮询，错误可见。切文档/卸载通过序号和定时器清理防串扰，不依赖右侧 viewer 是否打开。
- **`lib/molSummary.ts`**：`chatFigureFor` 仅接受唯一精确 blob 匹配，无匹配或多图同 blob 时不猜配；选图上下文及右侧弹窗按完整路径与 blob 版本确认归属。普通附件仍显示原图。
- **`lib/layout.ts`**：只画有效合并块，排除显式 `confirmed_index=null` 或 `belong_to` 非空的条目；不展开内部 sub_blocks。区域使用 confirmed_index，旧格式回退原始 para_blocks 索引，不因过滤压缩编号；图注/脚注通过 `blockSubTexts` 去重。
- **`MoleculeOverlay.vue` / `MoleculeDetail.vue`**：分子标签直接使用已存 `molecules[].index`（0、1、2），不拼区域前缀。页码1起始，区域0起始。
- **`ReferenceLink.vue` → `store.revealReference`**：打开当前任务文档，按真实区域编号定位而非过滤后数组位置；缺失或过期显式报错。`PdfViewerPanel` 使用页面真实 `$el` 并等待异步页面就绪后滚动。
- **`lib/exploration.ts`**：两种过程视图共用友好工具名与位置转换；解析裸64位引用、历史参数对象及截断 repr 中完整引用，从选块结果提取自动附图预览。原始工具输出仍保留供检查。

### 3.7 构建配置（`vite.config.ts`）

- 路径别名 `@` → `./src`。
- dev（5173）与 preview（4173）均代理 `/api` → `process.env.BACKEND_URL ?? http://127.0.0.1:8000`；`VITE_HOST=0.0.0.0` 时监听全部网卡。生产部署需反向代理实现同源 `/api`。

## 4. 关键数据流

### 4.1 发送消息（流式）

```text
Composer.submit
  → store.send（乐观 push 临时消息）
  → api/sse.streamMessages（POST + Accept: text/event-stream）
  → store.handleSse 逐事件：
      message.start → 绑定真实消息 id
      token         → streaming.text 增量渲染
      tool.start/end → 工具 badge 状态机
      message.end / error → refreshMessages() 权威替换
  → finally：重置 streaming、刷新会话标题
```

### 4.2 停止

```text
Composer(停止按钮) → store.stop
  → api.cancelConversation（后端标记 cancelled）
  → abortController.abort() → streamMessages 抛 AbortError
  → send 的 catch：等 500ms（后端 SSE 生成器 finally 异步落库）→ refreshMessages
```

### 4.3 PDF 升级为任务

```text
ConversationView 选文件 → store.uploadAndUpgrade(file)
  → api.uploadDocument（FormData）
  → api.createWorkspace(doc.id, 当前会话)   # 会话迁入任务
  → 本地 moveConversationToWorkspace + 补全侧边栏
  → api.parseDocument（异步触发，不等待，409 也继续）
  → store.pollDocument：5s × ≤120 次轮询 getDocument
  → parsed / failed → loadSidebar() 重建
```

### 4.4 会话切换

```text
URL /c/:id → router → ConversationView watch route.params
  → store.openConversation(id)（openSeq 防过期响应）
  → api.listMessages → messages
  → store 内 watch(currentWorkspace)：换任务 → closeViewer + 清 contextPicks
```

### 4.5 文档查看器（渲染 + 点击提取 + 右键上下文）

```text
DocumentCard「打开文档」(parsed 可用) → store.openViewer()
  → api.getDocumentViewer + fetchLayout（并行；layout 缓存命中秒开）
  → PdfViewerPanel watch(manifest/variant) → lib/pdf.loadPdf（LRU 实例缓存）
     → numPages/基准页尺寸 → 初始适宽 → PdfPage 懒渲染（IntersectionObserver）
文本块点击 → 热区层 → store.selectBlock → BlockPopup
  （md.render(text) / 复制原始 text / Esc 或点遮罩关闭）
图表块右键/弹窗按钮 → store.addContextPick
  （assets[figureImagePath(block)] → blob_ref；去重；16 上限）
  → Composer chips「▣ 文档 P{n} · 类型」→ submit 合并进 image_blob_refs
  → 发送成功清 chips；失败/取消保留
```

### 4.6 选图追问与聊天框的重建

```text
右侧合并区域 → 选图 chip（页码 + 区域0起始 + 原图引用）
  → context_note 自动补齐位置、来源及分子框号/状态；用户只问“分子框1”
  → 主 Agent 综合追问与历史，按需创建带任务背景/问题/完成标准的探索子 Agent
  → 子 Agent inspect_layout_block(page_number=2, block_number=3)
  → 后端复用已存 bbox/index/结构，生成带框标注图并自动注入模型
  → findings/gaps 返回主 Agent → 回答、来源定位及可回看过程
消息 image_blob_refs → ChatMessages 独立 GET /molecules
  → chatFigureFor 唯一精确匹配 → ChatFigure → MoleculeOverlay / MoleculeDetail
```

权威分子 JSON 保存在后端 `documents.molecular_result`。`figures[].index` 是图表处理序号，不能当作区域号；`figures[].molecules[].index` 才是分子框号，bbox 是原图像素坐标。聊天叠加读取当前权威结果，刷新/重跑后按最新匹配结果重建，不是历史标注快照；消息原图引用、模型输入和数据库 Schema 不变。内部 `blk` 可保留在调试原始数据中，用户无需输入它。

## 5. 后端 API 契约速查

前端实际调用的端点（全部经 `/api/v1`）：

| 端点 | 方法 | 前端函数 | 用途 |
|---|---|---|---|
| `/workspaces` | POST | `createWorkspace` | 上传文档后创建任务并绑定会话 |
| `/workspaces` | GET | `listWorkspaces` | 侧边栏任务列表 |
| `/workspaces/{id}` | GET/PATCH/DELETE | `getWorkspace` / `renameWorkspace` / `deleteWorkspace` | 任务详情（含会话）/重命名（当前未用）/删除 |
| `/conversations` | POST/GET | `createConversation` / `listConversations` | 新建（可带 workspace_id）/列表 |
| `/conversations/{id}` | GET/PATCH/DELETE | `getConversation` / `renameConversation` / `deleteConversation` | 单个/重命名（当前未用）/删除 |
| `/conversations/{id}/messages` | GET | `listMessages` | 拉取历史消息 |
| `/conversations/{id}/messages` | POST | `sendMessage`（非流式）/ `streamMessages`（流式） | 发送消息；`Accept: text/event-stream` 时走 SSE |
| `/conversations/{id}/cancel` | POST | `cancelConversation` | 停止当前运行 |
| `/documents` | POST | `uploadDocument` | 上传 PDF（multipart） |
| `/documents/{id}` | GET/POST | `getDocument` / `parseDocument` | 轮询解析状态（含 `molecular_status`）/ 触发解析 |
| `/documents/{id}/viewer` | GET | `getDocumentViewer` | 查看器清单（渲染 PDF + layout + assets） |
| `/documents/{id}/molecules` | GET | `getDocumentMolecules` | 分子流水线结果（状态+树+progress；轮询用） |
| `/documents/{id}/molecules/rerun` | POST | `rerunMolecules` | 手动重跑（202；409 ALREADY_RUNNING/NOT_PARSED/未配置） |
| `/documents/{id}/figure-classifications?block_ref=...&limit=1` | GET | `getFigureClassification` | 读取当前区域最新分类项，含独立单图作业 |
| `/documents/{id}/figure-classifications/results/{classification_id}?job_id=...&block_ref=...` | GET | `inspectFigureClassification` | 核对区域当前性并读取分类依据/current_sources |
| `/blobs` | POST | `uploadImage` | 上传图片（raw body） |
| `/blobs/{ref}` | GET | `blobUrl`（img src） | 展示图片 / 下载 PDF 与 layout.json |
| `/runs/{run_id}/children` | GET | `getRunChildren` | 过程回看树：`agent_steps`（主 agent 模型轮/工具调用序列）+ `explorations`（探索子树，步骤摘要 + findings 原文）；历史消息「过程轨迹」懒加载 |

SSE 事件序列：`message.start` → (`token` | `tool.start` | `tool.end` | `explore.start` → `explore.token`\* → `explore.tool.start/end`\* → `explore.end` 按轮可多组)* → `message.end` | `error` → `done`。字段定义见 `src/types/index.ts` §SSE（含 explore.* 组）。

`POST /conversations/{id}/messages` 支持可选 `context_note`（≤8000 字符，`sendMessage`/`streamMessages` 的可选参数）：后端拼接进送模型的 user_input（进多轮历史），`messages` 表与气泡展示保持用户原文。前端由 `lib/molSummary.ts` 在 `send()` 内按待发送 chips 的图表生成分子摘要（包含页码、0起始区域、内部图像身份及已有分子框号/状态）。

错误体统一为 `{ error: { code, message } }`，前端统一转 `ApiError`。

## 6. 依赖关系图（前端内部）

```text
main.ts ─→ App.vue ─→ Sidebar.vue ──┐
              │      ConversationView.vue ─→ ChatMessages / Composer / DocumentCard
              │      PanelResizer.vue ─→ stores/app.ts（viewerWidth）
              │      PdfViewerPanel.vue ─→ PdfPage ─→ BlockContextMenu
              │                          └─→ BlockPopup
              │                          └─→ stores/app.ts（唯一 store）
              └─→ router/index.ts ─→ views/ConversationView.vue
所有组件 ─→ stores/app.ts ─→ api/client.ts + api/sse.ts ─→ types/index.ts
ChatMessages ─→ ExplorationBlock ─→ lib/exploration.ts ─→ types/index.ts
PdfViewerPanel/PdfPage ─→ lib/pdf.ts（pdfjs） / lib/layout.ts / lib/markdown.ts（BlockPopup）
api/sse.ts ─→ api/client.ts（ApiError）
```

约定：组件不直接 import `api/*` 的例外是 `Sidebar.vue`（创建/删除会话、删除任务直接调 api）与 `Composer.vue`（`uploadImage`）、`ChatMessages.vue`（独立读取当前文档分子结果）与 `ChatFigure.vue`（`blobUrl`）、`FigureClassification.vue`（独立读取所选区域分类）——均为简单只读或独立动作，复杂编排一律在 store。`lib/*` 为纯函数库，不依赖 store / api。

## 7. 编码约定（本目录现状）

- 单文件组件一律 `<script setup lang="ts">`，无其他写法。
- 模板中错误提示用 `alert()`、确认用 `confirm()`（原生对话框，未引入 toast/模态组件）。
- 竞态防护靠 `openSeq` 序号和会话 id 比对，不用取消请求之外的手段。
- 乐观更新后必须有权威数据替换（`message.end` → `refreshMessages`）或回滚（发送失败恢复输入）。
- 模块级可变状态包括 `abortController` 与 `openSeq`（store 是 setup 闭包，这两者未暴露为 ref）。
- 类型改动遵循后端优先：`src/types/index.ts` 与后端 Pydantic 手工同步。

## 8. 已知边界与未实现项

以下能力**当前不存在**，后续智能体不得在文档中描述为已实现：

- 有 `npm run test:layout` Node 纯函数契约脚本（跨语言共享编号样例、图像版本匹配、上下文定位）；无仓库内 vitest / playwright 等浏览器测试框架；本轮已用真实 Chromium/CDP 做界面检查，尚未接入持续浏览器回归；PDF 查看器仍需构建 + 真实样例冒烟 + 人工清单，见 `web/docs/PDF-VIEWER-PLAN.md` §8。
- 无 ESLint / Prettier 配置；格式约束仅靠人工。
- `renameWorkspace` / `renameConversation` 已封装但无 UI 入口（侧边栏无重命名交互）。
- `IndexStatus` 类型已定义但 UI 未消费（后端 `IndexService` 本身未实现）。
- Agent 历史回答与流式回答通过 `MarkdownContent.vue` 渲染 Markdown（标题、列表、表格、引用、代码块等），用户消息保持纯文本；代码块尚无语法高亮，LaTeX 尚无公式排版。
- 引用（citations）显示 `formatRef` 格式化后的定位文本（`blk:1:1` → 「第 2 页 · 区域 1」，合并区域编号0起始，与查看器角标一致；`seg_N` → 「检索段落 N+1」——切段在 merged.md 文本层，**结构上无页码**，不虚构定位；悬停保留原始 ref）；blk 区域引用支持点击定位右侧文档；seg 段落无页码，不虚构跳转。
- 图片附件无大小/数量前端校验（依赖后端校验）。
- 无鉴权 UI（无登录页、无 token 处理；后端亦无公网鉴权）。
- UI 中硬编码业务品牌 "Drugpaper"（`Sidebar.vue`、`ChatMessages.vue`）。
- 查看器边界：表格块**无结构化文本**（MinerU 输出即如此，弹窗只显示图片+caption/footnote）；块文本 LaTeX 片段无 `$` 定界符，弹窗按纯文本/markdown 显示不排版（KaTeX 为阶段 2 增强）；块文本是 OCR 结果，可能有识别错误，如实展示不修正；blob 端点无 Range（PDF 首次整段下载，论文 8–10 MB 可接受）；无 PDF 文字层选择/搜索（v1 为 canvas 位图）；v1 主 JS chunk 约 600 KB（pdfjs-dist 所致，worker 独立 1.4 MB 按需加载，未做代码分割）。
- 分子层边界：依赖后端流水线结果——`molecular_status=none`（服务未配置）/`failed` 时叠加层不可用（弹窗状态条如实显示原因），查看器本身不受影响（`Promise.allSettled` 语义独立降级）；摘要包含全部已有检测框号/状态，只有 `recognized` 条目附结构文本（`detect_only`/`failed` 不编造结构），`smiles` 取 `smi ?? esmi` 兜底（后端只保证 esmi 链非空）；`images/` 中间产物图表不在后端送检集合 → 查不到分子数据，摘要如实不含（无需特判）；markush 分子附 esmi 原文不展开（Markush 替换是后续能力）；`running` 期间为 5s 轮询非 SSE 推送（后端 P2）；分子数据不缓存（权威在后端，重开查看器重拉）；`crop_blob_ref` 子图展示、完整重跑管理界面及 SSE 推送未实现（DocumentCard 已有重跑按钮）。
- 探索（explorer）边界：实时区块仅在流式期间存在（`message.end` 权威替换后由回看入口接管，刷新页面不自动恢复展开）；回看按步骤渲染（工具调用+模型轮文本穿插，非逐 token 动画——后端 runs 表粒度），model_call 文本是 200 字摘要如实展示（dim 虚线卡视觉区分）；实时思考流（`explore.token`）取决于模型中间轮是否输出文本（vision 模型常直接发 tool call），过程完整性兜底是步骤卡参数+缩略；工具参数实时态为后端 500 字截断的 `args_summary`（blob_ref 完整可解析渲染缩略）、回看态保留有界参数对象，并兼容旧 runs 的 repr/截断摘要；回看失败探索的 `query` 是追踪层摘要（可能为 user_input 截断形态），展示截断容错；探索触发无显式 UI（主 agent 模型自主）、无手动重跑入口；回看 7 天窗口（超期后端清理，前端灰字提示，无法区分「无探索」与「已清理」）；非流式请求路径后端不发射 `explore.*`（回看数据两路径一致）。

## 9. 变更本目录时的检查项

1. 改 `src/types/index.ts` 前先核对后端 Pydantic 模型（见文件头注释的来源文件）。
2. 改 SSE 事件处理时同步核对后端事件序列与 `MessageStatus` 语义。
3. 构建/CI 验证最低要求：`npm run build`（含 `vue-tsc -b` 类型检查）。
4. 涉及用户可见行为变更时，更新根仓库 `CHANGELOG.md` 的 Unreleased 部分。
5. 本文档自身随结构变更同步更新，保持与真实代码一致。


## 10. 本轮实际验证记录（2026-12-09）

- `npm --prefix web run build`、`npm --prefix web run test:layout` 已通过；纯函数检查覆盖共享编号样例、版本匹配、上下文定位及聊天 blob 唯一匹配。
- 真实 Chromium 检查17页区域与合并 layout 一致；第2页区域0～7，图表分子0、1，点击框1详情一致，无浏览器运行异常。
- 真实会话 `conv_01M9B6T5ACZSMXC2PXSY35RG7R` 以用户框号输入和追问验证自动定位及子 Agent 查看已有标注图，过程图像可见、来源可点击。
- 聊天实检在右侧查看器关闭时仍显示0、1，点击框1放大并显示详情，刷新后仍保留；不代表模型自然语言转写化学结构必然正确。
- 以上为实现阶段实际执行结果；本次文档整理不重复运行全量测试。仓库级后端结果见根 CHANGELOG。


### 已有识别复用与按需重做（2026-12-09）

主 Agent 与 explorer 默认直接使用同图同版本的已有分子识别结果，简要标明机器识别来源；不因本轮未重做而拒绝提供结构。缺失结果或用户明确要求重做时，explorer 可通过 `detect_molecules → crop_image_regions → recognize_molecules` 补充；有可用 bbox/裁剪图时仅补缺失环节。检测使用原图 `source_blob_ref`，不使用带标注框图；新检测编号必须按 bbox 与原框对应，不能直接覆盖旧编号。按需结果不会自动写回文档分子 JSON，界面仍读取已持久化结果。工具未开放或调用失败须明确报告；用户明确要求不重做时继续遵守。已有选图位置时可直接选块核对，无须重复 grid/single 概览。


## 11. 空文本区域的合并段落展示（2026-12-10）

- `lib/mergedText.ts::regionText`：使用PDF文字项及viewport坐标转换，从被点击bbox提取文字，校验原稿和layout比例。
- `findMergedTextSource`：仅处理自身text为空的正文块，候选为同页前序及前一页非空正文；规范化Unicode、LaTeX命令、空白和标点后，至少两个不重叠24字符锚点、覆盖率≥40%，最高候选领先次候选至少24字符才接受。无文本层、短片段或歧义均不猜配。
- `PdfViewerPanel` 将当前原稿实例传入 `BlockPopup`，后者按需读取 `getTextContent()`；保留点击位置，展示来源块完整Markdown文本，并注明起始页/区域。复制使用同一完整原文；空text即使被normalize转为undefined仍进入正文分支。
- 异步watch清理防止切块/文档或关闭后旧结果串入；未匹配、未就绪及读取失败均明确提示。源layout.json和编号不变，不写回数据，也不改变后端Agent检索结果。
- `tests/fixtures/merged_text_regions.json` 为真实论文跨页/同页样例；Node契约检查覆盖匹配与拒绝条件。真实Chromium验证第2/12/14页空块及第1页同页空块、完整文本一致、复制和快速切换，无运行异常。

验收补充：真实Chromium逐一验证示例全部16个空正文热区，均能展示并复制对应完整文本（含第13页含LaTeX的续接片段）；快速切换无串扰，无浏览器运行异常。


## 12. 文本块上下文附件（2026-12-10）

`BlockPopup` 的文本按钮使用 `displayText`（包括空块关联出的完整段落）和 `textSource`。`store.addTextContextPick` 保存独立 `textContextPicks`，不混入图像引用；`lib/textContext.ts` 按 document_id/layout_blob_ref/source位置去重，16段及32000字符硬预算，不截断。图像16张预算保持独立。`Composer` 展示可移除文本chip；发送成功清空，失败/取消保留，切任务清空。

`api/sse.ts` / `api/client.ts` 支持 `text_contexts`；`types.TextContext` 与后端契约同步。`ChatMessages` 显示可展开的完整文本快照、点击页/区域及合并文本起始页/区域；服务器持久化后刷新恢复，用户消息正文不混入机器上下文。主Agent按需核对来源并委派现有explorer补证。

真实前端会话 `conv_01M9DVYDF69PHK9CGTQ9ME079Q` 验证：第12页空块的3556字完整段落、与第11页来源块重复添加去重、发送后清空、刷新全文保留、主Agent解释及追问派发子Agent，无浏览器异常。Node检查覆盖去重身份、版本变化、空白/数量/字符预算。存储依赖后端0005迁移；现有服务已迁移并加载。


## 13. JSON版本工具的前端边界（2026-12-10）

后端第一阶段已实现，操作说明见 [JSON工作文件指南](../../docs/json-files-guide.md)。当前代码对应关系：

| 能力 | 当前状态 |
|---|---|
| 初始化、局部读取、Patch、版本历史、reset | 已由后端API及json_editor提供；无前端JSON面板 |
| `src/api/client.ts` / `src/types/index.ts` | 尚未新增JSON工作文件的专用请求函数和类型；现有text_contexts指聊天文本附件，与工作JSON版本不是同一对象 |
| `stores/app.ts` / Composer / BlockPopup | 图表和文本“加入上下文”保持现有行为，不会自动创建可写JSON文件、writer任务或提交Patch |
| 主/子Agent工作流 | 本阶段未把普通聊天或explorer自动切换为json_editor；运行入口是后端Agent API及显式session/task |
| 版本展示、差异、回退管理 | 尚无对应UI；宿主可经API查看历史或将初始快照恢复为新版本，旧版本保留 |

后续若建设JSON界面，应复用后端file_id与version/hash，基于已读版本提交；不能直接修改MinIO对象。历史分页固定版本，不把重复请求的旧回执误当最新结果；可编辑范围/写入任务以宿主策略为准。

本阶段前端仅更新代码地图说明，没有新增前端功能，不能把后端的MinIO/API验证写成浏览器JSON编辑验收。既有图像和文本上下文的浏览器验证记录仍见前文。


## 合并图表分类展示（2026-12-11）


图表弹窗的解析区由当前区域的图表分类决定。单路线、多路线合成图显示“流程解析”。已确认且无需分类复核的 `SAR_Table` 显示“解析结果”，展开后读取已保存的 Markdown。切换图表或关闭预览会取消进行中的读取。`lib/sarTableMarkdown.ts` 渲染 Markdown 表格并安全重建 OXR 内嵌表格。见 [导入方式](../../docs/figure-classification-guide.md#sar-表解析预览)。


点击右侧查看器中的图像或表格，`BlockPopup.vue` 在图片上方挂载 `FigureClassification.vue`。显示中文类型、后端1～10编码、需复核标记；展开“查看分类依据”可读模型自评置信度、视觉/图注依据及歧义。Other显示“其他类型”，uncertain显示“暂无法确定类型”，不混淆。

- `types/index.ts`：与后端同步Category、目录项与详情的前端消费字段。
- `api/client.ts`：getFigureClassification按block_ref读取最新区域作业，inspectFigureClassification带job_id/block_ref读取详情；均为GET，不发起识别或重跑。
- `lib/figureClassification.ts`：中文名称、layout/blob/区域唯一匹配，以及详情当前作业关联核对；跨layout复用时使用current_sources。
- `FigureClassification.vue`：局部只读状态，不依赖分子层；watch与AbortController在切图/关弹窗/切文档时取消并丢弃旧请求。未分类、失败、取消、过期与网络错误明确显示；pending/running每5秒重读，离开即停止；刷新按钮只刷新读取结果。
- 后端目录接口支持block_ref：无job_id时选该区域最新作业（包括单块作业），普通无block_ref目录仍是最新全量作业。详情GET可带成对job_id/block_ref核对该区域当前性，避免新单块结果被旧全量目录遮盖。

这是组件独立读取的例外：复杂聊天与查看器编排仍在store。原有选图、分子叠加和文本附件行为保持。

验证：build和test:layout通过；真实Chromium逐一点击测试论文17个合并区域，类别与持久化结果一致，复核标记与展开依据正确，刷新恢复。浏览器响应桩覆盖未分类/失败/uncertain/过期/网络错误，以及延迟请求下快速切图和关闭，未发生串扰或运行异常。记录见[弹窗验收](../../docs/validation/figure-classification-popup-2026-12-11.md)。

尚无前端分类启动/重跑/人工修改或批量管理界面，详见[后端使用指南](../../docs/figure-classification-guide.md)。

### 单路线概览纠错后的界面记录（2026-12-11）

后端已将“详细反应图或连续结构优化路线概览”纳入Single，不再因缺少试剂/温度、空心箭头或Figure图题判Other；独立平行路线仍为Multi。前端不按页码、图像ID或化合物名称修补类别，只显示当前持久化结果及服务端编码。

```text
点击合并图表 → BlockPopup传入文档/layout/区域/原图引用
  → FigureClassification → getFigureClassification(block_ref)
  → inspectFigureClassification(classification_id, job_id, block_ref)
  → 校验current_sources和图像版本 → 中文类别/数字编号/复核状态/依据
```

当前测试论文第3页区域0显示“单路线合成图（1）”，真实Chromium在既有5174前端验证通过，无运行异常。当前整批17张只有图形摘要1项需复核；前文弹窗首次验收的“2项复核”属于旧提示词阶段记录。源图、layout、分子JSON及既有聊天未改动。

提示词变化自动进入新的策略版本；后端重分类已持久化后，可点击“刷新分类”或关闭重开弹窗读取。刷新只GET，不提交识别、不覆盖旧历史。过期/失败/未分类等状态仍如实显示，不能将历史结果静默当作当前结果。

检查入口：`npm run build`（含vue-tsc）、`npm run test:layout`（覆盖分类身份/错配拒绝与Other/uncertain标签）；这些检查已在前端实现阶段执行通过。本次仅同步文档，未重新构建或运行浏览器/模型。

详细记录：[当前提示词纠错及结果](../../docs/validation/figure-classification-route-correction-2026-12-11.md)、[弹窗实现验收](../../docs/validation/figure-classification-popup-2026-12-11.md)。分类启动/重跑/人工修改管理、类别提取Skill与自动路由仍未实现。

## 最终解析结果节点图（2026-12-13）

- `components/BlockPopup.vue` 通过 `FigureClassification.vue` 按当前区域的合成图分类挂载 `RouteVisualization.vue`，独立读取 `GET /documents/{id}/route-result?block_ref=...`。该 GET 只读取已有结果。
- `types/index.ts` / `api/client.ts`：最终inline_smiles节点、成员、步骤与只读结果状态契约；请求携带AbortSignal。
- `lib/routeGraph.ts`：只从最终route.nodes/steps构造图；每步一个连接点，保留多输入/输出、分支、循环/孤立节点、可逆及未知方向。校验缺失端点/非法字段与500节点/步骤、2000连接上限；布局不修改输入JSON。
- `components/RouteGraph.vue`：原生SVG可拖拽节点、平移、缩放、展开及键盘方向键移动；悬浮/聚焦展示分子SMILES/eSMILES，成员选择展示取代基、位置、完整SMILES及诊断；步骤显示条件原文和方向。文字经Vue转义，不使用v-html。
- `RouteVisualization.vue`：文档/layout/区域/原图匹配时展示最终结果或结构预览；活动工作每10秒重读，切图/关闭清理请求及定时器、丢弃迟到响应。待复核/过期/旧格式/网络失败明确显示。提供最终JSON下载，未增加解析启动按钮。
- 拖拽坐标以artifact_id及文件hash为key存localStorage，重置仅修改本地布局；不提交JSON Patch，不改后台工作文件/Artifact，不从现有分子检测目录推断流程。布局保存失败有提示。
- `scripts/check-route-graph.mjs` / `npm run test:route`：实际Figure 2五节点四步骤及25成员、超边语义、条件/方向、循环/孤立节点、无效端点、来源匹配与输入不变契约。`npm run test:layout`继续覆盖既有查看器行为。

实际浏览器与后台验证见[节点图初版验收](../../docs/validation/route-visualization-2026-12-13.md)。后续已重载8000后台修复旧路由404，并在实际5174验证；仍无前端解析启动、事实编辑或跨设备布局同步。

### Agent按产物ID展示（2026-12-13）

- show_route_graph返回`/graphs/routes/{artifact_id}`；路由`route-graph`挂载`views/RouteGraphView.vue`，通过App的RouterView独立展示，返回会话时恢复侧边栏加载。
- `getRouteArtifact`调用`GET /route-graphs/{artifact_id}`；RouteVisualization复用相同图组件，校验返回artifact_id，历史版本明确标注，按ID访问不轮询为另一个产物。图表详情增加“单独打开节点图”。
- `routeGraphUrl`统一生成并校验产物链接；展示事实只读已保存JSON，独立链接固定最终Artifact。toolLabel增加“展示流程节点图”，Agent可在回答中返回工具URL的Markdown链接。
- 契约脚本增加独立三节点分支/不同ID和非法产物链接验证；浏览器实测工具URL、实际图表点击、缺失ID明确报错和独立三节点响应渲染，见[本轮记录](../../docs/validation/show-route-graph-2026-12-13.md)。

### 流程图最后兜底备注（Schema2.1 已实现）

- `src/types/index.ts`增加可选RouteAssemblyNote（issue/reason/evidence_refs），旧无备注结果继续兼容。
- `src/lib/routeGraph.ts`校验严格三字段备注并保留在所属节点/成员，布局不修改事实。
- `AssemblyNoteView.vue`显示问题、拼接决定/理由、保存证据ID和“VLM知识推理·待复核”；无直接证据单独提示。只显示引用，不生成证据URL或进行化学推理。
- `RouteGraph.vue`在节点或所选成员详情显示备注，切换成员不串备注。
- `RouteVisualization.vue`支持后端验证的2.1 needs_review结果只读绘图，明确区别结构预览/最终交付；指定Artifact不替换为其他产物。`RouteGraphView.vue`使用同一组件。
- 现有show_route_graph工具仍只提供ready最终产物链接，待复核结果不会被工具标为最终完成。没有新增人工复核操作或解析启动按钮。
- `web/scripts/check-route-graph.mjs`增加三字段契约、节点/成员隔离和布局不变性检查；隔离前端浏览器验证见[实施记录](../../docs/validation/route-vlm-fallback-2026-12-14.md)。

正常规则与补证仍优先，前端不决定何时进入知识兜底。后端新包默认不自动激活，旧冻结版本和历史JSON保留。详见[全流程](../../docs/design/route-extraction-workflow-and-vlm-fallback.md)。

### 探索过程中的已有流程读取

`src/lib/exploration.ts`为lookup_route_result、inspect_route_result提供中文步骤名称；沿用现有explore.*过程展示。`ExploreFindingItem`增加可选source_object_id/source_pointer/source_payload_sha256，并支持route类别，历史回看保留出处。完整最终JSON不自动加入前端发送上下文，仍由探索Agent按需读取；无新解析启动按钮。


`RouteVisualization.vue`支持ready最终结果与working indexed结构预览，并显示结构批准、阶段、中断及工作版本；`buildIndexedRouteGraph`复用通用节点/步骤绘制，仅以检测index表示分子。预览不生成SMILES、Artifact或独立最终链接，下载原始结构JSON；终止状态停止轮询，人工刷新可读取新版本。
