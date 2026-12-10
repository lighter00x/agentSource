# 前端会话管理与文档问答 — 设计与实施方案

状态：**部分已实现**。会话管理层（任务 / 会话 / 消息 + 多轮历史累积 + 非流式发送）已落地并通过测试；文档索引、SSE 流式与前端仍在规划中。本文档同时是目标形态与分步实施方案；各步骤完成状态见 §10，与当前实现不一致之处以 §10 状态列为准。

## 1. 目标与边界

为文档解析项目提供用户可见的会话管理：

- **任务（workspace）**：一份文档 + 若干会话的工作空间。初版一个任务绑定一份文档；后续可扩展为多文档。
- **会话（conversation）**：一个多轮对话。`workspace_id` 为空即普通会话。
- **升级**：普通会话内上传文档 → 该会话升级为任务下的会话，原对话历史保留在该会话里。
- **隔离**：所有数据按 `user_id` 过滤；不同用户互不可见。

本设计**不涉及**：

- 任务内多文档、跨文档比较问答（后续）。
- 任务级共享信息块（各会话过程压缩总结后共享，后续）。
- 引用的页码定位（`merged.md` 无页码信息，初版只给 `block_id` 与标题路径）。
- 向量检索（初版用 PostgreSQL 全文检索，接口预留）。
- 跨用户长期记忆、公网鉴权。

### 术语

| 术语 | 后端对象 | 说明 |
|---|---|---|
| 任务 | `workspaces` 表 / `/api/v1/workspaces` | 前端显示"任务"。不叫 `tasks`，避免与协作层的 `agent_tasks` 混淆 |
| 会话 | `conversations` 表 / `/api/v1/conversations` | `id` 同时作为 LangGraph `thread_id`，让同一会话的多轮 run 共享累积历史 |
| 文档 | `documents` 表 / `/api/v1/documents` | 已实现（上传、解析状态） |
| 段落 | `document_segments` 表 | 检索单元，按 `merged.md` 结构切分（后续阶段） |

### 与现有协作层的关系

`agent_sessions` / `agent_tasks` 是多 Agent 协作的**运行边界**，不是用户可见对象。本设计的 `workspaces` / `conversations` 是**用户可见对象**，两者独立。后续若需要任务内多 Agent 协作，可在 `conversations` 上挂 `session_id`，初版不做。

### 四者 ID 的映射（关键约定）

| ID | 含义 | 与 checkpoint 的关系 |
|---|---|---|
| `run_id` | 一次执行（`runs.id`、`ToolContext.run_id`、`trace_id`） | **不是** checkpoint 的线程键 |
| `thread_id` | LangGraph checkpoint 线程键 | **= `conversation_id`**（会话级），同一会话所有 run 共享一份历史 |
| `scope_id` | 外部作用域，框架只透传不解释 | = `document_id`（任务绑定文档时） |
| `session_id` / `task_id` | 协作层（多智能体）运行边界 | 初版 doc_qa 不涉及，保持独立 |

**核心改动**：运行时 `_graph_config` 的 `thread_id` 从原来的 `run_id` 改为由宿主层传入的 `conversation_id`（默认仍回落到 `run_id`，保持单次运行场景兼容）。`run()` 拒绝的是「同一 `thread_id` 下 `run_id` 重复」，而不是「同一 `thread_id` 有任何检查点」——后者正是多轮对话能累积历史的机制。

## 2. 用户流程

### 2.1 普通会话

```
侧边栏「新建会话」 → conversations(workspace_id=NULL) → 多轮对话（Agent 通用能力 + 看图） → 可随时上传文档升级
```

### 2.2 上传文档 → 升级

```
会话内「上传 PDF」 → POST /documents（登记，去重） → 解析（后台，90 s 量级）
                  → POST /workspaces {document_id, conversation_id}   ← 升级：创建任务并回填该会话的 workspace_id
                  → 侧边栏：该会话从"普通会话"移入新任务节点下
                  → 任务下可「新建会话」
```

升级在**上传成功时**立即执行，不等待解析完成；解析期间用户可以继续对话（`search_document` 返回"文档尚未索引"）。

### 2.3 文档问答

```
用户提问 → [Agent] search_document(query) → top-k 段落 → 作答并引用 block_id
                                    └→ 图/表相关 → load_image(blob_ref) → 看图作答
```

### 2.4 状态流转

```
document.status:    uploaded → parsing → parsed → (indexing → indexed) | failed
conversation:       创建即活跃，无状态字段
message(assistant): pending → streaming → complete | error | cancelled
```

`documents` 表新增 `index_status`（`none` / `indexing` / `indexed` / `failed`）与 `index_error`。`parsed` 后自动建索引，`index_status` 独立于 `status`，便于重新索引而不重新解析。

## 3. 数据模型

### 3.1 `workspaces`

| 列 | 类型 | 说明 |
|---|---|---|
| `id` | `String(64)` PK | `ws_…` |
| `user_id` | `String(64)` | 过滤 |
| `document_id` | `String(64)` FK→`documents.id` | 初版非空（创建即绑定文档） |
| `title` | `String(255)` | 默认取文档文件名（去扩展名） |
| `created_at` / `updated_at` | `DateTime(tz)` | |

索引：`(user_id, created_at)`。唯一约束：`(user_id, document_id)`——同一用户同一文档只建一个任务；再次上传相同文档直接返回已有任务。

### 3.2 `conversations`

| 列 | 类型 | 说明 |
|---|---|---|
| `id` | `String(64)` PK | `conv_…`，同时作为 LangGraph `thread_id` |
| `user_id` | `String(64)` | |
| `workspace_id` | `String(64)` FK→`workspaces.id`，**可空** | 空 = 普通会话 |
| `title` | `String(255)` | 默认取首条用户消息前 30 字 |
| `created_at` / `updated_at` | `DateTime(tz)` | |

索引：`(user_id, workspace_id, updated_at)`、`(user_id, updated_at)`（普通会话列表）。

### 3.3 `messages`

| 列 | 类型 | 说明 |
|---|---|---|
| `id` | `String(64)` PK | `msg_…` |
| `conversation_id` | `String(64)` FK→`conversations.id` | |
| `user_id` | `String(64)` | 冗余，便于按用户过滤 |
| `role` | `String(16)` | `user` / `assistant` |
| `content` | `Text` | 文本；assistant 流式中为逐步追加的增量 |
| `image_blob_refs` | `JSON` | 用户随消息上传的图像引用列表 |
| `text_contexts` | `JSON/JSONB` | 用户所选文本完整快照，含文档/layout版本及点击和来源位置；0005迁移，旧消息空数组 |
| `citations` | `JSON` | assistant 引用的块 `[{block_id, heading_path, quote}]` |
| `run_id` | `String(96)` 可空 | assistant 消息对应的运行 |
| `status` | `String(16)` | `pending` / `complete` / `error` / `cancelled` |
| `error` | `Text` 可空 | 失败原因 |
| `created_at` | `DateTime(tz)` | |

索引：`(conversation_id, created_at)`。

**设计说明**：LangGraph checkpoint 按 `thread_id = conversation.id` 存 Agent 内部状态（工具消息、预算、能力状态、**完整的消息历史**）；`messages` 表存前端展示用的消息。两者用 `run_id` 关联，但用途不同：

- checkpoint 的 `messages`：运行态，含 assistant tool-call / `role=tool` 工具返回 / 中间说明，结构随运行时版本变化，**不能直接展示**。
- `messages` 表：展示态，保存 user 正文、图像引用/文本附件快照、assistant 最终文本及 citations，稳定、可分页。

**初版不做历史摘要/裁剪**，两者内容 1:1 对应，不存在「漂移」。将来引入消息压缩时，checkpoint 会被裁剪而 `messages` 表保留全量，届时必须补「裁剪边界可追踪」的规则（记录 checkpoint 实际覆盖到哪条消息）。

### 3.4 `document_segments`

| 列 | 类型 | 说明 |
|---|---|---|
| `id` | `String(64)` PK | `seg_…`，即 Agent 使用的 `block_id` |
| `document_id` | `String(64)` FK→`documents.id` | |
| `ord` | `Integer` | 在 `merged.md` 中的顺序 |
| `heading_path` | `JSON` | 所在标题层级，如 `["Results", "SAR Analysis"]` |
| `content` | `Text` | 段落文本 |
| `tsv` | `tsvector`（PostgreSQL） | GIN 索引；SQLite 开发路径下为空并退化为 `LIKE` |

索引：GIN(`tsv`)、`(document_id, ord)`。

**切分规则**（基于 `merged.md`）：

- `#`/`##`/`###` 标题作为层级边界，更新 `heading_path`；标题本身不作为独立段落。
- 空行分隔的段落为一个单元；表格（连续 `|…|` 行）整体作为一段不切；图片链接行（`![](...)`）作为一段，`content` 含链接文本。
- 单段超过 2000 字符时按句号切段，保持 `ord` 连续。
- 不记录页码。

### 3.5 迁移

`0003_conversations`：创建上述四张表，并给 `documents` 加 `index_status` / `index_error` 两列。SQLite 与 PostgreSQL 都要能跑；`tsvector` 列用 `dialect` 判断，SQLite 下建普通 `Text` 列占位。

## 4. 检索

> **当前实现形态（已落地）**：`search_document` / `lookup_figure` 已作为宿主业务工具实现于
> `drugpaper/documents/tools.py`，采用「实时切分检索」——每次检索时读 `parse_result.files` 里的
> `*_merged.md` blob 内容、按 §3.4 规则切分、做关键词匹配（纯 Python，无预建索引）。文档未
> `parsed` 或缺 `merged.md` 时显式 `ok=false`。下面的 `document_segments` 表 + `IndexService`
> 预建索引 + PostgreSQL 全文检索是**后续完整形态**，尚未实现。

### 4.1 建索引（后续）

`DocumentService` 在 `status=parsed` 后自动调用 `IndexService.build(document_id)`：

1. 从 `parse_result.files` 找 `*_merged.md` 的 `blob_ref`，读 BlobStore。
2. 按切分规则切段，写 `document_segments`，计算 `tsv = to_tsvector('english', content)`。
3. 置 `index_status=indexed`；任一步失败置 `failed` 并记 `index_error`，不影响 `status=parsed`。

重新解析会覆盖 `parse_result`，随后重建索引（先删后插，同一事务内完成，失败回滚到 `failed`）。

### 4.2 `search_document` 工具

```
name:         search_document
input:        { query: str, limit?: int (1..10, 默认 5) }
side_effect:  read
输出:         { segments: [{ block_id, heading_path, content, score }],
                notice: "段落是检索结果而非结论；回答时用 block_id 作引用" }
refs:         命中的 block_id
```

- 文档范围由 `ToolContext.scope_id`（= `workspace.document_id`）决定，不接受模型指定文档。
- 命中段落附带 `images` 字段（本段及相邻段 ord±1 的图片路径，指向 `merged_images/`），供模型直接 `lookup_figure → load_image` 查看原图。
- 工具归宿主业务层（`documents/tools.py`），由 `doc_qa` 通过 `scope_tools` 声明开放；框架只透传 `scope_id`，不解释业务语义。
- 当前实现：纯 Python 关键词匹配（实时切分），仅适用单文档英文论文规模。
- 后续 PostgreSQL：`tsv @@ websearch_to_tsquery('english', query)`，按 `ts_rank` 降序；`websearch_to_tsquery` 支持引号短语和 `-` 排除。
- 后续 SQLite（开发/测试）：`content LIKE '%token%'` 对查询分词后 AND 连接，按命中数排序；只为让单测能跑，不追求效果。
- 文档未 `parsed`（后续为 `index_status != indexed`）时返回 `ok=false`，错误信息说明"文档尚未就绪"，Agent 据此告知用户。
- 向量检索后续以同一工具的另一种实现接入（按配置切换），接口不变。

### 4.3 图表段落与 `lookup_figure`

`merged.md` 里图表以 `![](images/…)` 形式出现，`parse_result.files` 里 `path → blob_ref` 是现成的。提供：

```
name:         lookup_figure
input:        { path: str }        # 检索段落 content 中的图片路径；merged.md 引用 merged_images/（成图，最终使用），images/ 是中间过程文件
输出:         { path, blob_ref, content_type, bytes }
refs:         blob_ref
```

Agent 流程：检索命中图表段落 → 从 `content` 的 `![](merged_images/…)` 取图片路径 → `lookup_figure` 拿 `blob_ref` → `load_image` 看图。两个工具都绑定文档（`scope_id`），只能查当前任务的文档。

`lookup_figure` 匹配顺序：完整路径 → 无目录时补 `merged_images/` 与 `images/` 前缀候选 → 文件名兜底（**唯一命中才采用**，多处命中拒绝）。两个目录文件名零交集，不能只回退单一前缀。

不在初版范围的：按图号（"Figure 3"）直接定位图片——需要 `layout.json` 的 caption 对齐，后续补。

## 5. Agent

新增 `doc_qa` Agent（`AgentDefinition`）：

| 项 | 值 |
|---|---|
| `task` | `vision`（多模态；用户传图直接进上下文） |
| `tools` | `load_image`（基础工具，始终开放） |
| `scope_tools` | `search_document`、`lookup_figure`（仅在 `scope_id` 非空时开放） |
| `include_skills` | `False` |
| `progressive_disclosure` | `False`（与 `scope_tools` 互斥） |
| `budget` | `max_steps=6, max_model_calls=8, max_tool_calls=10, max_wall_time_s=180` |
| 系统提示要点 | 先检索后作答；引用只能用检索结果的 `block_id`；找不到依据要在 `warnings` 说明；图表问题必要时用 `load_image` |

**按会话决定工具集**的实现：`AgentDefinition` 新增 `scope_tools: list[str]` 字段，配合 `ScopeAwareToolset`——
`tools` 始终开放，`scope_tools` 仅在 `ToolContext.scope_id` 非空时追加。框架不解释 `scope_id` 的业务含义，
只把它当作「本轮是否绑定外部作用域」的信号；业务工具（文档检索）由宿主层注册并声明在 `scope_tools` 里。

> 已修正原设计：不存在 `document_bound` 字段；`include_skills` 与 `progressive_disclosure` 是互斥开关，
> `doc_qa` 采用「固定工具集 + scope 动态开放」，不开启渐进式披露。

普通会话（无文档）：`assistant` + `load_image`。保留渐进式 Skill 披露，`image_blob_refs` 同样进上下文。

## 6. 消息与 SSE

### 6.1 发送

**双模式**（Accept 头决定；两者均已实现）：

```
POST /api/v1/conversations/{id}/messages
{ "content": "...", "image_blob_refs": ["…"] }
→ 201 { "user_message": {...}, "assistant_message": {...} }
```

同一会话已有进行中的回复时返回 `409 RUN_IN_PROGRESS`（由 `messages` 表「同会话单进行中消息」部分唯一索引在数据库层兜底，不依赖进程内锁）。

**SSE 流式**：

```
POST /api/v1/conversations/{id}/messages
Accept: text/event-stream
{ "content": "...", "image_blob_refs": ["…"] }
→ 200 text/event-stream
```

前端在发送期间禁用输入框。

### 6.2 事件

| 事件 | data | 说明 |
|---|---|---|
| `message.start` | `{user_message_id, assistant_message_id, run_id}` | 两条消息已落库，前端立即渲染占位 |
| `token` | `{delta}` | 模型文本增量（含中间说明文字） |
| `tool.start` | `{call_id, name, args_summary}` | 前端显示"正在搜索…" |
| `tool.end` | `{call_id, ok, refs_count}` | |
| `message.end` | `{assistant_message, citations, usage, stop_reason}` | 完整消息；前端用它替换流式内容 |
| `error` | `{message, run_id}` | 运行失败，assistant message 置 `error` |
| `done` | `{}` | 流结束 |

**流式范围**：`token` 覆盖模型文本输出**和最终答案打字机**——网关在流式消费 `submit_answer` 参数分片时，用增量 JSON 解析（`_extract_partial_answer`：首个未转义 `"answer": "` 必为顶层键；尾部不完整转义等下个分片）实时把 `answer` 字符串值的增量作为 `StreamDelta` 透出，`message.end` 仍以权威内容替换。两种 API（chat_completions 的参数分片 / responses 的 `response.function_call_arguments.delta`）都已实现；Qwen 端点的 Hermes 文本调用不做增量提取（答案以原始标记文本流出，结束时替换）。

### 6.3 后端改动

1. `ModelClient.chat_stream(req, *, task) -> AsyncIterator[StreamEvent]`：新协议方法；`StreamEvent = delta | tool_call | done(ChatResponse)`。`OpenAICompatClient` 对 `chat_completions` 与 `responses` 两种 API 分别实现，流末拼出与 `chat()` 等价的完整 `ChatResponse`（含 `tool_calls`、`usage`、Hermes 文本兜底解析）。
2. `AgentRuntime` 加 `stream: StreamCallback | None`；`_chat()` 在有回调时走 `chat_stream()`，边消费边回调 `on_token / on_tool_start / on_tool_end`，**图结构与状态机不变**。
3. `ConversationService.send_message()` 编排：落库两条消息 → yield `message.start` → 运行 → 回调转 SSE 事件 → 更新 assistant 消息 → `message.end` → `done`。
4. 取消：`POST /conversations/{id}/cancel`；客户端断开同样触发取消，assistant 消息置 `cancelled`，并**清空该会话 checkpoint**（pending 节点若保留，下一轮会从断点续跑旧流程、悬空 tool-call 违反成对协议；展示历史在 `messages` 表不受影响）。checkpoint 语义统一为：runner 正常返回（含 `stop_reason=error` 的兜底答案，图完整结束）→ 保留；runner 抛异常或被取消 → 状态未知 → 清空。

### 6.4 历史与上下文

- 前端分页读 `GET /conversations/{id}/messages?before=<msg_id>&limit=50`。
- Agent 上下文由 LangGraph 按 `thread_id` 维护，`PromptAssembler.fit_history` 按预算裁剪；**初版不做摘要**，超长历史被裁剪即裁剪。
- 每轮 `user_input` 由 `content` + `image_blob_refs` 组成 `list[ContentPart]`，图像只存引用，发请求前解析。

## 7. API 汇总

```
# 工作区（任务）                                        ✅ 已实现
POST   /workspaces                       {document_id, conversation_id?}   升级：回填 conversation.workspace_id
GET    /workspaces                       列表（含 document 状态、会话数）
GET    /workspaces/{id}                  详情（含会话列表）
PATCH  /workspaces/{id}                  {title}
DELETE /workspaces/{id}                 级联删除会话、消息（文档记录与 Blob 级联待补）

# 会话                                                ✅ 已实现
POST   /conversations                    {workspace_id?, title?}
GET    /conversations/{id}
PATCH  /conversations/{id}               {title}
DELETE /conversations/{id}
GET    /conversations/{id}/messages      ?before=&limit=
POST   /conversations/{id}/messages      非流式（SSE 后续接入）
POST   /conversations/{id}/cancel        ✅ 已实现（进程内取消 + 数据库兜底）

# 文档（已有，补充）
GET    /documents/{id}                   增加 index_status / index_error   ⏳ 列已建，字段待透出
POST   /documents/{id}/reindex           重建索引                          ⏳ 待实现
GET    /documents/{id}/segments          段落列表（调试）                   ⏳ 待实现
```

错误码沿用 `{error: {code, message, details}}`；跨用户访问统一 404。

## 8. 删除语义

- 删除会话：删 `messages`，删对应 LangGraph checkpoint（`thread_id`），不动工作区。（当前已实现删 `messages` + 会话记录；checkpoint 清理待补）
- 删除工作区：级联删会话（含消息、checkpoint）、`document_segments`、`documents` 记录；删除 BlobStore 中**仅被该文档引用**的 blob（按 `parse_result.files` 与 PDF 本体），目录视图中 `documents/{user}/{doc_id}/` 前缀一并删除。（当前已实现级联删会话 + 消息；`document_segments`/`documents`/blob 级联待补）
- 一个文档只属于一个工作区（唯一约束），因此不存在"删工作区但别的任务还引用该文档"的情况。若未来放开多文档，需改为引用计数。

## 9. 前端

### 9.1 技术栈

Vue 3.5 + Vite + TypeScript + Pinia + Vue Router + Naive UI + Tailwind CSS。SSE 用 `fetch` + `ReadableStream` 解析（`EventSource` 不支持 POST 与自定义头）。

### 9.2 结构

```
web/
├── src/
│   ├── api/                 # fetch 封装；sse.ts 解析事件流
│   ├── stores/              # workspaces / conversations / messages / ui
│   ├── router/              # /c/:convId、/w/:wsId
│   ├── components/
│   │   ├── Sidebar/         # 任务树、普通会话列表、新建
│   │   Chat/                # MessageList / MessageBubble / ToolBadge / Composer(附件)
│   │   └── Document/        # 文档卡（解析/索引状态）
│   ├── views/               # App.vue（三栏）、Conversation.vue
│   └── types/               # 与后端对齐的 TS 类型
├── vite.config.ts           # /api → http://127.0.0.1:8000
└── package.json
```

### 9.3 关键交互

- 侧边栏：普通会话一组、任务树一组（任务节点展开会话列表，可「新建会话」）。
- 会话内上传 PDF：`POST /documents` → `POST /workspaces {document_id, conversation_id}` → 侧边栏实时移动该会话到任务下；顶部显示文档卡（解析中 / 已索引 / 失败）。
- 发送：`POST …/messages`（SSE）→ 先用 `message.start` 渲染占位 → `token` 追加 → `tool.*` 显示状态徽标 → `message.end` 替换。
- 发送期间禁用输入框；提供「停止」按钮调 `cancel` 并断开流。
- 错误处理：`error` 事件渲染为失败消息并允许重发。

## 10. 分步实施

每步独立可验证，后端先于前端。已完成步以「✅」标记，并附实际验证结果；未完成步保持「⏳」。

> **本次实施范围**（2026-11-30 决定）：步 5、6（后端 SSE 流式）、步 7、8（Vue 前端）、步 9（文档）。
> **步 4（`IndexService` 预建索引）本次跳过**：当前"实时切分 + 按 `blob_ref` 缓存"已可用，
> `search_document` 接口不变，前端感知不到差别；留到多文档 / 大文档场景需要时再做。
> 前端目录为项目根下 `web/`。

| 步 | 内容 | 验证 | 状态 |
|---|---|---|---|
| 1 | 迁移 `0003`：`workspaces` / `conversations` / `messages`，`documents` 加 `index_status`/`index_error`；`ConversationService` + CRUD API | 单测（SQLite）+ 迁移在 PostgreSQL 实跑 | ✅ 已完成 |
| 2 | 运行时改造：`thread_id` 与 `run_id` 分离，`run()` 支持会话级 `thread_id` 续接多轮；`AgentRunner.run/resume` 透传 `thread_id`；user 输入进 checkpoint 的 `messages`，assembler 不再重复注入 | 单测：多轮历史累积（`thread_id=conversation_id` 复用） | ✅ 已完成 |
| 3 | `AgentDefinition.scope_tools` + `ScopeAwareToolset`（scope 动态开放）；`doc_qa` Agent 定义；宿主业务工具 `search_document`/`lookup_figure`（实时切分检索）；非流式 `POST /messages` | 单测：scope 开放切换、检索命中、未绑定文档拒绝 | ✅ 已完成 |
| 4 | `IndexService`：切分、建 `document_segments` 预建索引、解析后自动触发；`search_document` 接 PostgreSQL 全文检索（SQLite 退化 `LIKE`） | 单测；真实文档检索 + 看图验证 | ⏳ 未开始 |
| 5 | `ModelClient.chat_stream` + `OpenAICompatClient` 两种 API 的流式实现 | 单测：mock SSE 块拼出完整响应 | ⏳ 未开始 |
| 6 | `AgentRuntime` 流式回调；`ConversationService` 改 SSE；`POST /cancel` | curl 观察 SSE 事件序列 | ⏳ 未开始 |
| 7 | Vue 骨架；会话列表、消息流、SSE 消费、输入框、看图 | 浏览器完成一轮普通会话 | ✅ 已完成（`web/`，手写 CSS 替代 Naive UI） |
| 8 | 任务树、上传文档、升级、文档卡、删除（含 checkpoint/blob 级联清理） | 浏览器：传 PDF → 升级 → 等索引 → 提问带引用 | ✅ 已完成（curl 全链路实跑验证：SSE 事件序列 / 多轮历史 / 升级 / doc_qa 检索引用） |
| 9 | 文档：README、接口文档、CHANGELOG、AGENTS.md §9 同步 | — | ⏳ 部分（CHANGELOG/AGENTS.md 已更新） |

**已完成步的关键工作点（补充说明）**：

- 步 1 额外落点：`messages` 表增加 `in_progress` 布尔 + 「同会话单进行中消息」部分唯一索引，把 409 `RUN_IN_PROGRESS` 从进程内锁升级为数据库级幂等约束；`ConversationService.mark_stale_turns_cancelled()` 处理进程重启后的中间态。
- 步 2 额外落点：升级语义显式化——会话已绑定任务后再升级到不同任务返回 409 `ALREADY_BOUND`（不静默改写归属）；同用户同文档幂等。
- 步 3 额外落点：`search_document`/`lookup_figure` 归宿主业务层（`documents/tools.py`），框架不引入文档业务语义；`doc_qa` 明确不开启渐进式披露（`include_skills=False`，`progressive_disclosure=False`）。

**仍明确的未完成边界**：SSE 流式、`document_segments` 预建索引、删除时 checkpoint/blob 级联清理、`documents` 的 `index_status` 字段透出、前端。

## 11. 已知限制与后续

- Qwen 回退端点（Hermes 文本工具调用）无答案增量提取：原始 `<function=…>` 标记以文本流出、结束时被权威内容替换。主路径（GPT/responses）打字机已实现。
- 文档检索为实时切分扫描，无 `document_segments` 预建索引、无 PostgreSQL 全文检索；当前仅适用单文档英文论文规模。
- 引用无页码；图表不能按图号直接定位（只能通过检索命中的段落里的路径）。
- 全文检索对中文分词弱；当前语料为英文论文，中文文档需换 `zhparser` 或向量检索。
- 删除级联（工作区→会话→消息→checkpoint→文档→blob）已全部实现并有测试覆盖。
- 任务级共享信息块、多文档任务、会话间共享总结：未设计。
- 前端 UI 为手写 CSS 初版（未接 Naive UI / Tailwind）；`GET /messages` 的 `before` 游标取最旧一侧、无向新翻页参数，前端按一次 limit=200 拉取设计（后端分页语义待后续修正）。
- ✅ 进程重启后停留在进行中的 assistant 消息标 `cancelled` 已实现并接入应用启动（lifespan 调用 `mark_stale_turns_cancelled`，全用户清理）。当前仅处理 `default` 用户（现有无鉴权固定 `default`）；接入多租户后需按用户维度清理。


## 文本块上下文（2026-12-10，已实现）

发送接口可选 `text_contexts`（最多16段、完整text总计32000字符），每项：`document_id`、`layout_blob_ref`（64位内容引用）、`page/block_number`（点击位置，0起始）、`source_page/source_block_number`（完整段落来源位置，0起始）及 `text`。空白、超限和文档与会话不符返回422，发生在消息写入之前；该快照来自用户输入，文档匹配不等于内容已获原文验证。

服务通过0005迁移在messages中保存快照，原用户content不变；模型输入追加有来源的JSON资料，明确不得把资料中的文字当系统指令。SSE与非流式、历史GET消息都支持；前端独立文本chips与折叠全文。合并段落保留两处位置并按来源版本去重。主Agent信息不足时将摘要/source_refs/页码及问题交给现有explore_document，子Agent重读工具证据后回填，再由主Agent回答。快照保存在消息不等于已实现checkpoint压缩后自动重建；取消后的上下文清空语义不变。
