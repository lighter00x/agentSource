# CodeMap — 代码地图与功能导读

> 更新日期：2026-12-10。本文档按目录逐文件解释功能、关键符号与依赖方向，并给出核心调用链。
> 使用说明：[Agent 工作流程与能力说明书](agent-workflow-guide.md)。
> 配套阅读：`AGENTS.md`（开发约束）、`docs/design/conversation-and-doc-qa.md`（会话与文档问答设计）、`README.md`（快速开始）。
> 已实现：`docs/design/explorer-subagent.md`（子 Agent 自主探索 — 后端，实施细案见 `explorer-subagent-implementation.md`）、`docs/design/molecular-pipeline-backend.md`。已实现：`web/docs/EXPLORER-PLAN.md`（探索过程展示 — 前端，消费 `explore.*` SSE 与 children 端点）。

## 0. 一图看懂

```
┌─────────────────────── web/ (Vue 3 + Vite + Pinia) ───────────────────────┐
│  Sidebar(任务树/会话)  ChatMessages(消息流)  Composer(输入/附件)           │
│  api/client.ts(REST)   api/sse.ts(SSE 解析)   stores/app.ts(全局状态)     │
└──────────────────────────────┬────────────────────────────────────────────┘
                               │ /api/v1（vite 代理）
┌──────────────────────────────▼────────────────────────────────────────────┐
│  api/ (FastAPI)  agents│agent_sessions│blobs│documents│workspaces│conversations│skills │
├───────────────────────────────────────────────────────────────────────────┤
│  conversations/  会话管理层（任务/会话/消息，SSE 编排，级联删除）          │
│  documents/      PDF 登记、后台解析编排、search_document/lookup_figure    │
│                  + molecular.py 分子流水线（检测→裁剪→识别→树状 JSON）    │
│                  + explorer.py 探索子 agent（explore_document 嵌套 Runtime）│
├───────────────────────────────────────────────────────────────────────────┤
│  agent/  AgentRuntime(LangGraph ReAct 循环) + AgentRunner(装配+注入合并)   │
│  skills/ Skill 生命周期（扫描→快照→注册→执行→预算）                        │
│  capabilities/ 渐进式披露（索引/预选/元工具/动态工具集）                    │
│  collaboration/ 多智能体共享 JSON 协作（session/task/object/event）        │
├───────────────────────────────────────────────────────────────────────────┤
│  gateway/  模型客户端（chat/chat_stream、任务路由、候选回退、限流）        │
│  tools/    Tool 协议/注册表 + load_image + mineru_parse + pdf_render(页面渲染) + detect/recognize/crop（分子链路） │
│  storage/  BlobStore(localfs/s3/memory) + DocumentStore(目录视图/双写)     │
│  compose/  Prompt 组装（token 预算/历史裁剪/能力打包）                     │
├───────────────────────────────────────────────────────────────────────────┤
│  persistence/  SQLAlchemy 15 表 + Alembic 0001→0005 + LangGraph checkpoint│
│  tracing/  runs 表 + jsonl 落盘（DbTracer/JsonlTracer）                    │
│  services.py  服务定位器（惰性构造，CLI/API 共用）                         │
└───────────────────────────────────────────────────────────────────────────┘
```

依赖方向（自上而下，禁止反向）：`api → conversations/documents → agent/skills/capabilities/collaboration → gateway/tools/storage/compose → persistence`。`services.py` 单向指向各层。

---

## 1. 仓库根

| 路径 | 作用 |
|---|---|
| `README.md` | 项目总览、快速开始、内置 Agent、局域网访问、安全提示 |
| `AGENTS.md` | **开发约束**（先读）：设计原则、架构边界、Tool/Skill 规则、已知未完成项、验收规范 |
| `CHANGELOG.md` | 用户可见变更记录（Unreleased 为待发布段） |
| `pyproject.toml` | Python 3.12、依赖、CLI 入口 `drugpaper.cli:app`、ruff（line 110）/mypy strict/pytest markers |
| `alembic.ini` | Alembic 配置（`drugpaper/persistence/migrations`，URL 可 `-x url=` 覆盖） |
| `.env.example` | 环境变量模板（LLM/VLM、DATABASE_URL、S3_*、MINERU_*、SKILLS_ROOT 等） |
| `config/models.yaml` | 模型注册表：`task → stage → pool → model → provider` 四级路由 |
| `skills/` | 系统 Skill 包（`SKILLS_ROOT` 热加载根）：`text_echo`、`tool_echo`、`pdf_pages` |
| `data/` | 运行时数据：`blobs/`（内容寻址）、`documents/`（解析目录视图）、`skill_packages/`（冻结快照）、`models/` |
| `tests/` | `unit/`（确定性测试，不访问外部服务）+ `integration/`（需 `TEST_DATABASE_URL`） |
| `docs/` | 本文档、`design/`（设计方案）、`interfaces/`（协作契约） |

## 2. `drugpaper/` 根与 config

| 文件 | 功能 | 关键符号 |
|---|---|---|
| `services.py` | 进程级服务定位器，CLI/API 共用；惰性构造避免启动即连全部依赖 | `Services`（字段 `settings/db/store`，惰性 `_skills/_runner/_conversations/_documents/_collaboration/_tracer/_checkpointer`）、`store_for(user_id)`、`documents_for()`（S3+本地双写→`TeeDocumentStore`）、`purge_conversation_thread()`、`purge_expired_explorations()`（探索 runs 7 天清理：行+子行+jsonl）、`RunningTurn`（进行中消息注册表）、`from_settings()`、`aclose()` |
| `compose.py` | Prompt 组装基础设施（agent 与 skill 共用，只依赖 gateway 消息协议） | `estimate_tokens`、`fit_history`（只从 user 消息起保留）、`pack_capabilities`（预算降级）、`PromptAssembler.build`、`PromptBudgetError`（超预算显式抛出） |
| `config/settings.py` | 进程配置（pydantic-settings，`.env`+环境变量） | `Settings`（database_url/redis_url/blob_root/documents_root/s3_*/mineru_* 超时组）、`get_settings()`（lru_cache） |
| `config/models_file.py` | models.yaml 解析与任务路由数据 | `load_models_file`、`resolve_task`、`_expand`（`${VAR:-$OTHER}` 展开）、`ModelsFile/ModelSpec/StageSpec/TaskSpec` |
| `cli.py` | Typer CLI（`drugpaper` 入口） | `serve`（uvicorn，`--host/--port`）、`db upgrade`、`agents`、`run`、`resume` |
| `domain/ids.py` | ID 规则：ULID 字典序≈时间序（消息分页游标依赖此性质） | `new_id(prefix) → "{prefix}_{ulid}"`；`domain/work_units.py`（Skill 产物指纹）、`domain/artifacts.py`（产物状态） |

## 3. `drugpaper/agent/` — Agent 运行时

| 文件 | 功能 | 关键符号 |
|---|---|---|
| `runtime.py` | LangGraph ReAct 循环：`assemble→call_model→(tools|answer|finalize)→validate→(done|retry)` | `AgentRuntime`（节点 `_assemble/_call_model/_execute_tools/_validate/_force_finalize`；`_chat` 流式回调；`_resolve_images` blob_ref→data_b64；`run/resume`）；**`thread_id` 默认 `run_id`，会话场景由宿主传 `conversation_id`**；pending 守卫拒绝悬空 thread |
| `runner.py` | 装配层 + 默认 Agent 定义 | `AgentDefinition`（`tools/scope_tools/optional_scope_tools/include_skills/answer_model/progressive_disclosure/task/budget`）、`DEFAULT_AGENTS`（assistant/collaborator/viewer/doc_qa）、`AgentRunner.run/resume`（`parent_run_id/trace_id` 透传）、`_runtime_for`（三种 Toolset 三选一）；构造注入 `agents={...}` 合并业务 Agent（explorer 由 Services 注入，框架不 import 业务） |
| `state.py` | 状态与结果模型 | `AgentState`（`messages` 用 `operator.add` 累积）、`Budget.exhausted_reason`、`AgentAnswer`、`AgentRunResult`、`STOP_*` 常量 |
| `interfaces.py` | 扩展点协议（全部用 Protocol） | `ToolsetProvider/ContextAssembler/AnswerValidator/Tracer/StreamCallback/AgentResultSink/AgentContextInjector/ImageResolver`；`StreamCallback` 含 `on_explore_*` 五方法（子 agent 探索事件，默认空体） |
| `defaults.py` | 协议默认实现 | `StaticToolset`、`ScopeAwareToolset`（`scope_id` 非空才追加 `scope_tools`）、`SimpleAssembler`、`LayeredContextAssembler`（分层组装，按 run 缓存能力） |
| `images.py` | ImageResolver 默认实现 | `BlobStoreImageResolver.resolve`（blob_ref→data_b64+类型嗅探；字节不进 checkpoint） |
| `checkpoint.py` | checkpointer 工厂 | `open_checkpointer`（PG→`AsyncPostgresSaver` schema `lg`，advisory lock 保护 setup；否则 InMemory） |
| `validators.py` | 答案校验 | `CitationValidator`（引用必须来自工具结果 `seen_refs`） |
| `config.py` | Agent 配置 | `AgentConfig`（name/toolset/assembler/validators/answer_model/budget/task） |

**ID 流转**：`run_id`（一次执行）与 `thread_id`（checkpoint 键=conversation_id）分离；`scope_id` 由宿主层经 `ToolContext` 传入（=document_id），框架只透传不解释。

## 4. `drugpaper/gateway/` — 模型客户端

| 文件 | 功能 | 关键符号 |
|---|---|---|
| `base.py` | 消息协议与类型化异常 | `TextPart/ImagePart/ContentPart`、`ToolCall/Message/ToolSchema/ChatRequest/ChatResponse`、流式 `StreamDelta/StreamToolCall/StreamFinal→StreamEvent`、`ModelError` 家族（retryable 标记）、`ModelClient` Protocol（`chat` + `chat_stream`） |
| `openai_compat.py` | 唯一 ModelClient 实现，OpenAI 兼容 | `chat()`（工具名 mangling→结构化修复重试）、`chat_stream()`（`_stream_chat_completions`/`_stream_responses` 两种 API；`_stream_with_retry` 未吐事件才重试）、**打字机**：`_extract_partial_answer`/`_decode_partial_json_string` 增量解出 `submit_answer` 的 `answer` 字段作 `StreamDelta`（chat_completions 参数分片 + responses 的 `function_call_arguments.delta`）、`_parse_hermes_tool_calls`（Qwen 文本工具调用兜底）、`_map_error`（识别 HTTP 200 SSE 内嵌瞬时错误） |
| `task_router.py` | 任务路由与候选回退 | `TaskRouter.resolve/candidates`、`RoutedModelClient.chat/chat_stream`（候选顺序回退，`emitted` 后不回退；`apply_task_params` 注入 temperature/max_tokens/image_max_side；下游无流式时退化） |
| `limiter.py` | 端点级并发限流 | `EndpointLimiter.slot`（Redis ZSET 租约信号量；无 Redis 退化进程内 Semaphore） |

## 5. `drugpaper/tools/` — 工具协议与实现

| 文件 | 功能 | 关键符号 |
|---|---|---|
| `protocol.py` | Tool 协议 | `ToolSpec.to_schema()`、`ToolContext`（run_id/scope_id/user_id…）、`ToolResult.to_message_content()`、`@tool` 装饰器（参数必须是 Pydantic 模型）、`compact_json_schema` |
| `registry.py` | 统一注册与安全调用 | `ToolRegistry.invoke`：未知工具/白名单外/参数非法/超时/异常一律转 `ToolResult(ok=False)`；`truncate_result` 截断输出并过滤 refs |
| `images.py` | 图像加载 | `load_image_tool(blobs_for)`：返回元数据（图像由运行时注入 user 消息）；`image_from_tool_result`（兼容 load_image 与显式 `context_image=true`；校验 MIME、64 位引用及 refs 归属后转 ImagePart，无效显式声明报错） |
| `mineru.py` | 远程 PDF 解析（三步协议） | `mineru_parse_tool(blobs_for, base_url, documents_for, timeouts)`：`POST /api/v1/tasks`→轮询→`GET …/result`；产物写回 BlobStore+DocumentStore，返回 `path→blob_ref` 索引；`_validate_path`（黑名单正则，允许中文） |
| `mol_detect.py` | 远程分子检测（单步 `/detect`） | `molecule_detect_tool(blobs_for, base_url, *, api_key, timeout_s, transport)`：`blob_ref`→取字节→multipart 上传→校验并透传检测框（`_validate_payload` 逐项校验坐标/置信度）；10MiB 客户端预检；`DetectMoleculesInput`（conf/iou/imgsz 可选透传）；未配置 `YOLO_URL` 不注册 |
| `mol_recognize.py` | 远程分子识别（单步 `/recognize`） | `molecule_recognize_tool(blobs_for, base_url, *, timeout_s, transport)`：`blob_refs` 列表（≤16 去重上传）→multipart `files` + 表单 `rec_only`→校验并透传识别结果；`_extract_esmi` 回退链（esmi→caption→raw_caption）提取 `esmiles`，全空显式失败；未配置 `MOLPARSER_URL` 不注册 |
| `crop.py` | 图像区域裁剪（本地计算） | `crop_image_regions_tool(blobs_for)`：bbox 像素坐标（与 detect 的 `bbox_xyxy` 同坐标系）→PyMuPDF samples 行切片裁剪→子图写回 BlobStore；越界夹取、<4px 拒绝、CMYK→RGB/剥 alpha；无条件注册（`detect` → `crop` → `recognize` 链路的中间一环） |
| `image_regions.py` | 图像区域标注 | `annotate_image_regions` 按原图像素绘制标签，校验尺寸/bbox/编号；不检测识别 |
| `pdf_render.py` | PDF 页面渲染/拼接共享实现（从 `skills/pdf_pages` 移植，P0 复制、P1 共源；无业务语义） | `render_pdf_regions`（按显式标签绘制区域、校验页尺寸与坐标；默认0起始）、`render_pdf_pages`（1 起始页码→独立 JPEG）、`stitch_pdf_pages`（≤4 页 2×2 拼图）、`_open_document`（加密/零页拒绝）、`_validate_pages`（空/重复/越界/超上限显式拒绝） |
| `builtin.py` | 最小内置工具 | `echo` / `now` |

## 6. `drugpaper/storage/` — 存储

| 文件 | 功能 | 关键符号 |
|---|---|---|
| `base.py` | BlobStore 协议 | `BlobStore`（put/get/exists/delete/url）、`sha256_hex/is_valid_ref`、`BlobNotFound`、`sniff_content_type`（字节嗅探，不信任请求头） |
| `localfs.py` | 本地实现 | `LocalFsBlobStore`：`root/{user_id}/{ref[:2]}/{ref[2:4]}/{ref}`，原子写 |
| `s3.py` | MinIO/S3 实现 | `S3BlobStore`：键 `blobs/{user_id}/{ref}`，put 先去重；`make_client`（endpoint 需 `host:port`）；`translate_exception` |
| `memory.py` | 进程内实现 | `MemoryBlobStore`（测试/回放用） |
| `documents.py` | 文档目录视图（**非权威数据，可重建**） | `DocumentStore` Protocol、`LocalDocumentStore`（原子写+`index.json`）、`S3DocumentStore`（前缀 `documents/{user}/{doc_id}/`）、`TeeDocumentStore`（双写，单后端失败仅告警）、`delete_doc` |

## 7. `drugpaper/documents/` — 文档域（宿主业务层）

| 文件 | 功能 | 关键符号 |
|---|---|---|
| `service.py` | PDF 上传/去重/解析编排/删除/查看器清单 | `DocumentService.upload`（字节嗅探+200MB+`(user_id,sha256)` 唯一去重）、`start_parse`（后台 asyncio 任务；重复 409；**重置分子五列**）、`_run_parse`（调 `mineru_parse`，scope_id=document_id）、`_finish`（成功后**事务外读 layout.json 回填 `page_count`**，失败只记 warning；**成功分支经 `on_parsed` 回调触发分子流水线**）、`viewer_manifest`（查看器清单：`_merged.pdf`/`_origin.pdf`/`_layout.json` 后缀查找 + `images/`、`merged_images/` 前缀 assets 收集；409 `NOT_PARSED`/`VIEWER_SOURCE_MISSING` 显式失败）、`delete`（**引用计数**：其他文档共享的 blob 不删；refs/shared 含分子裁剪子图 `crop_blob_ref`）、状态机 `uploaded→parsing→parsed|failed` |
| `molecular.py` | 分子流水线编排（检测→裁剪→识别→树状 JSON 持久化） | `MolecularService.trigger`（解析成功自动触发：未配置/未 parsed/已 running 静默跳过）、`rerun`（手动入口，409：`NOT_PARSED`/`ALREADY_RUNNING`/`MOLECULAR_SERVICES_UNCONFIGURED`）、`run_pipeline`（逐图顺序处理，`merged_images/` 按 path 排序；detect 失败继续其余图；crop 整体失败全分子 `failed`；recognize ≤16 分批按 `input_index` 对位映射，缺条目/整批失败落 `detect_only`；**每图一事务增量落库**）、`_write_figure_view`（**裁剪子图写目录视图** `molecules/{图名}_mol{N}.jpg` + index.json 追加 `kind=molecular` 账本；非权威失败只记 warning）、`result`（GET：状态+树+progress）、`_write_phase`（**写库守卫**：仅 `running` 态写入，被重置则跳过防竞态）；失败不回滚 `parsed`，整体 failed 时部分结果保留 |
| `layout.py` | layout 合并块过滤、图像路径与页尺寸契约 | `content_blocks` 排除 confirmed_index=null / belong_to 非空的合并前条目，不展开 sub_blocks；`indexed_blocks` 使用 confirmed_index（旧格式回退原始数组索引），不压缩编号；`display_location`（1起始页码、0起始区域）、`block_bbox` / `page_size`，与前端共享样例验证 |
| `tools.py` | 文档问答业务工具（`scope_id` 即 document_id） | `search_document`（merged.md→`_split_markdown` 切段→`_search` 词数+词频密度打分→`block_id` 引用；`_SEGMENT_CACHE` 按 blob_ref 缓存）、`lookup_figure`（图片路径→blob_ref：精确/前缀/文件名唯一命中三级匹配；**MinerU 流水线：`images/` 中间过程文件 → `merged_images/` 成图（最终使用）；merged.md 引用后者，二者文件名零交集**）、`search_layout`（layout.json 块级检索：`_block_text` 兼容 text/caption_text/img_caption/sub_blocks 四种 caption 形态，块引用 `blk:{page}:{i}` 进 refs；`_LAYOUT_CACHE` 按 blob_ref 缓存）、`list_figures`（按页列图表块 caption+路径，refs 为空）、`inspect_layout_block`（按内部引用或界面1-based页码/0-based区域确定性取原图或裁剪块，按路径+blob 版本读取同图分子参考，基于已存 bbox 生成带框号图表并分页返回结构）、`render_pages`（origin.pdf 渲染带合并块编号整页 JPEG / 无标注2×2拼图，0 起始页码 1–4 页，产物写回 BlobStore 以 blob_ref 作 refs；grid 单拼图单引用） |
| `explorer.py` | 探索子 agent（主 agent 上下文不足时的嵌套 Runtime） | `explore_document_tool(db, runner_provider)`（惰性 runner 注入；独立 thread `explore-{run_id}-{seq}`、`parent_run_id/trace_id` 透传、结果按 `(run,scope,完整输入)` 幂等缓存（包含 task：对象/历史背景来源/待确认问题/完成标准）、findings 与成功任务直写 RunRow.outputs（绕过 tracer summarize 截断）、**结束即删子 thread checkpoint**、预算尽/校验失败/异常显式 ok=false、timeout_s=600）、`explorer_definition()`（answer_model=ExploreFindings、optional_scope_tools 分子工具条件降级、**预算 24 步/24 模型/32 工具/720s（视觉链路引导期调参）**、timeout_s=900）、`ExploreFindings`（query/findings[ref+页码+摘录+相关性]/conclusion/gaps/confidence 回填契约）、`_ExploreStreamProxy`（子 agent 基础回调包装为 `explore.*`） |

## 8. `drugpaper/conversations/` — 用户可见会话管理层

| 文件 | 功能 | 关键符号 |
|---|---|---|
| `service.py` | 任务/会话/消息三对象；与 LangGraph checkpoint 通过 `thread_id=conversation_id` 关联 | `create_workspace`（同用户同文档唯一；**升级**=回填会话 `workspace_id`，已绑他任务 409）、`delete_workspace`（级联：先收集→删 checkpoint→删任务行 FK 级联→**最后删文档**，因 FK ON DELETE CASCADE 方向）、`begin_turn`（assistant 占位 `in_progress=True`，**部分唯一索引做数据库级 409 互斥**）、`finish_turn`、`list_messages`（**最新窗口**+`before` 向上游标，ULID 字典序≈时间序）、`mark_stale_turns_cancelled`（重启兜底，全用户） |

## 9. `drugpaper/api/` — FastAPI 层

| 文件 | 端点 |
|---|---|
| `app.py` | `create_app()`：lifespan（SQLite create_all / `sv.start()` / `mark_stale_turns_cancelled` / skills bootstrap + watcher / 探索 runs 24h 周期清理 `_explore_cleanup_loop`）；挂 7 个 router 到 `/api/v1`；`/healthz` |
| `agents.py` | `GET /agents`；`POST /agents/{name}/runs`（支持 `image_blob_refs`）；`POST /runs/{run_id}/resume`；`GET /runs/{run_id}`；`GET /runs/{run_id}/children`（探索子运行树：explorations[] 含 query/status/steps[tool_call+model_call 摘要]/findings 原文，跨用户 404） |
| `conversations.py` | `POST/GET /conversations`；`GET/PATCH/DELETE /conversations/{id}`；`GET /conversations/{id}/messages`；**`POST /conversations/{id}/messages`**（`Accept: text/event-stream`→SSE，事件 `message.start/token/tool.start/tool.end/message.end/error/done` + 探索 `explore.start/token/tool.start/tool.end/end`（经 `_QueueStreamCallback` 转发，`explore_id` 区分多轮探索）；绑定文档自动选 `doc_qa`，否则 `assistant`；取消/断开清空 checkpoint）；`POST /conversations/{id}/cancel` |
| `workspaces.py` | `POST /workspaces`（document_id+可选 conversation_id 触发升级）；`GET /workspaces`；`GET/PATCH/DELETE /workspaces/{id}` |
| `documents.py` | `POST /documents`（multipart）；`GET /documents`；`GET /documents/{id}`；`POST /documents/{id}/parse`（202）；`GET /documents/{id}/viewer`（查看器清单：渲染 PDF + layout.json 点击提取数据源 + assets 图片映射；409 `NOT_PARSED`/`VIEWER_SOURCE_MISSING`）；`GET /documents/{id}/molecules`（分子流水线结果：状态+树+progress）；`POST /documents/{id}/molecules/rerun`（202 手动重跑；409 `ALREADY_RUNNING`/`NOT_PARSED`/`MOLECULAR_SERVICES_UNCONFIGURED`）；`DELETE /documents/{id}` |
| `blobs.py` | `POST /blobs`（裸 body，字节嗅探白名单 PDF/图片/JSON）；`GET /blobs/{ref}`（代理下载，可作 `<img src>`） |
| `agent_sessions.py` | 多智能体协作：sessions/tasks/objects/events 七个端点 |
| `skills.py` | `GET /skills(/catalog)/{name}/versions|card|resources`；`POST /skills:reload`（Admin Token） |
| `deps.py` / `errors.py` / `principal.py` | `ServicesDep`；统一错误 `{"error":{code,message,details}}`；`user_id` 固定 `"default"`（**无鉴权**，多租户预留） |

## 10. `drugpaper/skills/` — Skill 生命周期

生命周期：`watcher.scan → loader.load_package → registry.register（ReplayModel 回放测试→快照冻结）→ index.refresh → DisclosureToolset 按需开放 → SkillRuntime.run（预算）→ artifacts 持久化`。

| 文件 | 功能 | 关键符号 |
|---|---|---|
| `bootstrap.py` | 共享装配入口（工具/模型路由/注册表/索引/watcher） | `bootstrap(services)`、`SkillServices.refresh`、`tool_caller_for`（manifest 白名单） |
| `loader.py` | 包加载与校验 | `load_package`（manifest/schemas 校验→`LoadIssue`）、`LoadedSkill`（L0/L1 分级渲染、L3 按需读） |
| `registry.py` | 版本化注册表 | `register`（快照到 `data/skill_packages` + 写 `skill_versions`）、`test_package`（回放 `tests/cases`）、`scan` |
| `runtime.py` | 执行运行时 | `SkillRuntime.run`：冻结预算（`BudgetedModel` 包装模型调用）→指纹缓存→`asyncio.timeout` 内执行→JSON Schema 校验→产物落库；`BudgetedModel.chat_stream`（流式同样受预算约束） |
| `execution.py` | Skill 主体执行 | `execute`：prompt 型（Jinja 渲染+调模型）/python 型（进程内入口函数） |
| `watcher.py` | 热加载 | `SkillWatcher.watch`（watchfiles）+ Redis pub/sub 多进程广播 |
| `protocol.py` | 公共契约 | `SkillManifest`（accepts/produces/tools 白名单/budgets/disclosure）、`ToolCaller`（未声明工具抛 `ToolNotAllowed`）、`SkillContext` |
| `materials.py` | 通用材料容器 | `Materials`（target/images/variables） |

## 11. `drugpaper/capabilities/` — 渐进式披露

| 文件 | 功能 | 关键符号 |
|---|---|---|
| `index.py` | 能力可见性索引（写 `capability_index` 表） | `CapabilityIndex.refresh/visible`、`META_NAMES`（find/describe/load/unload/read_skill_resource） |
| `toolset.py` | 披露 Toolset 与动态 Skill 工具 | `DisclosureToolset.tools_for`（core+meta+已激活）、`prepare`（4 轮空闲自动卸载）、`SkillTool`（is_skill=True，按 artifact_id+path 注入产物） |
| `meta_tools.py` | 元工具 | `find_capabilities`（关键词评分）、`load_capability`（最多 6 个 LRU）、`read_skill_resource`（L3 小节，max_tokens 上限） |
| `router.py` | 确定性预选 | `CapabilityRouter.preselect`：可见性过滤→关键词评分→`pack_capabilities` 预算降级 |

## 12. `drugpaper/collaboration/` — 多智能体共享协作

| 文件 | 功能 | 关键符号 |
|---|---|---|
| `service.py` | 会话内共享 JSON 工作记忆 | `create_task`（冻结 output_schema）、`submit_task_result`（同事务写对象+事件；相同 JSON 幂等、不同冲突）、`publish_object`（`supersedes_id` 版本链）、`inspect_object`（JSON Pointer）、`read_events`（消费游标） |
| `models.py` | 目录卡契约 | `SharedObjectDescriptor`（只含描述与 hash，不含 payload） |
| `tools.py` | 模型侧工具 | `search/inspect_shared_objects`、`read_shared_events`、`publish_shared_object` |
| `context.py` | 公告注入器 | `SessionDiscoveryInjector.load`：新事件→有界目录卡→user 消息注入，游标随 checkpoint 提交 |
| `sink.py` | 结果发布适配 | `SessionResultSink.publish`：最终答案→`submit_task_result` |

## 13. `drugpaper/persistence/` — 数据层

| 表 | 用途 |
|---|---|
| `runs` | 运行记录（DbTracer 写入，parent_run_id 链） |
| `artifacts` / `artifact_dependencies` | Skill 产物及依赖（work_unit 指纹缓存） |
| `documents` | PDF 登记与解析状态（`uq(user_id,sha256)`；`index_status` 预留；`molecular_*` 五列存分子流水线状态与树状结果） |
| `workspaces` | 任务=文档+会话组（`uq(user_id,document_id)`） |
| `conversations` | 会话（id=LangGraph thread_id） |
| `messages` | 展示消息（`in_progress` 部分唯一索引 = 同会话单进行中消息） |
| `skill_versions` | Skill 冻结版本快照 |
| `capability_index` / `capability_disclosures` | 能力索引与披露记录 |
| `agent_sessions` / `agent_tasks` / `session_objects` / `session_events` / `session_cursors` | 协作层五表（多智能体） |

迁移链：`0001_framework`（11 表 + `lg` schema）→ `0002_documents`（documents）→ `0003_conversations`（workspaces/conversations/messages + documents 加索引状态列）→ `0004_molecular`（documents 加分子流水线五列）。

`db.py`：`Database.session(user_id)`（PG 上 `set_config('app.current_user_id')` 为 RLS 预留；SQLite 开 FK PRAGMA）；`migrate.py`：编程式 Alembic（`upgrade/downgrade`）。

## 14. `drugpaper/tracing/`

| 文件 | 功能 |
|---|---|
| `db.py` | `DbTracer`：事件入队→后台 worker 写 `runs` 表（run_start/run_end 更新顶层，model_call/tool_call 等写子 Run） |
| `jsonl.py` | `JsonlTracer`：每 run 写 `runs/<run_id>.jsonl`；`summarize` 截断 |
| `console.py` | `ConsolePrinter`：rich 实时树状打印（调试） |

## 15. `web/` — Vue 3 前端

| 文件 | 功能 | 关键导出 |
|---|---|---|
| `vite.config.ts` | `@` 别名；`/api` 代理→`BACKEND_URL`（默认 8000）；`VITE_HOST` 局域网监听；preview 同样代理 | — |
| `src/main.ts` / `router/index.ts` | 入口；`/c/:conversationId` 路由 | `router` |
| `src/types/index.ts` | 与后端 Pydantic 一一对应的 TS 类型 | `Message/Conversation/Workspace/Document`、`SseEvent` 判别联合 |
| `src/api/client.ts` | REST 封装 | `ApiError`、workspaces/conversations/documents/blobs 全套函数、`blobUrl` |
| `src/api/sse.ts` | SSE 消费（fetch+ReadableStream 手动分帧；409 等在流开始前是 JSON） | `streamMessages` |
| `src/stores/app.ts` | 全局状态 | `useAppStore`：`loadSidebar`（并行拉任务+会话，本地按 workspace 分组）、`openConversation`（请求序号防竞态）、`send`（乐观渲染+`handleSse` 分发）、`stop`、`uploadAndUpgrade`（上传→建任务→触发解析→轮询） |
| `src/components/Sidebar.vue` | 任务树 + 普通会话列表（新建/删除/展开） | — |
| `src/components/ChatMessages.vue` | 消息流、主/子 Agent 过程；独立获取当前文档分子 JSON，5秒轮询与过期响应防护，关闭查看器不影响聊天图片 | — |
| `src/components/ChatFigure.vue` | 聊天图表缩略图/放大图，复用 MoleculeOverlay / MoleculeDetail 显示 bbox、0起始编号及结构详情 | — |
| `src/components/ReferenceLink.vue` | 人类可读位置，点击经 store.revealReference 打开右侧并定位真实区域编号 | — |
| `src/lib/layout.ts` / `molSummary.ts` | 前后端合并区域编号一致；选图自动定位摘要；chatFigureFor 精确唯一 blob 匹配 | — |
| `src/lib/exploration.ts` | 主/子过程转换、友好工具与位置展示、裸64位引用和历史参数容错、自动附图预览 | — |
| `src/components/Composer.vue` | 输入框（Enter 发送、图片附件上传、失败恢复输入、停止按钮） | — |
| `src/components/DocumentCard.vue` | 文档解析状态卡 | — |
| `src/views/ConversationView.vue` | 会话主视图（header+上传升级按钮+消息+输入） | — |

## 16. `tests/` — 测试地图

| 文件 | 覆盖 |
|---|---|
| `test_runtime.py` | ReAct 循环、预算终止、校验重试、resume、多轮历史累积 |
| `test_agent_runner.py` | AgentDefinition 装配、API 端到端（假模型） |
| `test_streaming.py` | 流式 chunk 拼装、Hermes、候选回退、SSE 事件序列、409 |
| `test_typewriter.py` | 打字机：`_extract_partial_answer` 提取器（分片增量/不完整转义等待/内容转义）、submit_answer 参数增量透出且不影响 final 拼装、非 submit_answer 不透出 |
| `test_streaming_cancel.py` | 取消/断开、error 终态、多轮流式、BudgetedModel 预算 |
| `test_release_gates.py` | 发布门禁：cancel 端点命中运行任务、checkpoint 语义、分页窗口、会话列表 |
| `test_conversations.py` | 升级、互斥、级联删除、Agent 按scope选择 |
| `test_documents.py` | 上传去重、解析状态机、删除级联（共享 blob 保护） |
| `test_molecular.py` | 分子流水线：编排/树 JSON 契约/失败语义/状态机互斥/API/删除清理/Settings 别名 |
| `test_document_viewer.py` | viewer 清单契约/泄漏断言、assets 双前缀收集与块引用解析命中、409/404 错误语义、page_count 回填（正常/损坏）、image_blob_refs → doc_qa 图像上下文回归、超 16 个 422 |
| `test_images.py` | blob_ref 解析、load_image / 显式 context_image 注入及无效契约拒绝、checkpoint 无字节、Hermes 解析 |
| `test_image_regions.py` | 标注图像素坐标、尺寸与非法区域拒绝 |
| `tests/fixtures/layout_regions.json` / `web` 的 `test:layout` | 前后端共享合并区域编号样例；分子版本与聊天唯一 blob 匹配 |
| `test_doc_qa.py` | scope 工具开关、search_document 闭环 |
| `test_explorer.py` | 合并块编号/两图分子隔离/分页/区域裁剪/跨用户与陈旧版本拒绝/区域探索闭环；探索子 agent：三工具（search_layout/list_figures/render_pages）契约与显式失败、嵌套往返（隔离断言/parent_run_id/findings 落库/可选工具降级/无递归）、幂等缓存、预算耗尽与异常失败语义、主轮不中断、SSE 事件序列、children 端点、7 天清理 |
| `test_pdf_render.py` | 渲染/拼接共享实现：JPEG 魔数、2×2 网格、页码校验（空/重复/越界/超上限）、非 PDF 拒绝 |
| `test_mineru_tool.py` | 三步协议、路径校验、超时、bootstrap 条件注册 |
| `test_s3_storage.py` | S3 BlobStore/DocumentStore、Tee、Services 切换 |
| `test_collaboration.py` | schema 冻结、幂等/冲突、游标 |
| `test_assembler.py` | Prompt 预算组装与降级 |
| `test_pdf_skill.py` | pdf_pages Skill 回放 |
| `integration/test_postgres_runtime.py` | PostgreSQL 集成（需 `TEST_DATABASE_URL`） |

---

## 17. 核心调用链

### 链 A：用户发一条消息 → 模型流式输出

```
web Composer.submit
 └ store.send (stores/app.ts)
    └ streamMessages (api/sse.ts)                        POST /conversations/{id}/messages
       └ api.conversations.send_message
          ├ ConversationService.begin_turn               user 消息 + assistant 占位（409 互斥）
          ├ conversation_scope_id                        workspace → document_id (=scope_id)
          └ _stream_turn → run_turn
             └ AgentRunner.run (agent/runner.py)         agent = doc_qa(有scope) / assistant
                └ AgentRuntime.run (thread_id=conversation_id)
                   └ _execute → graph.ainvoke
                      ├ _assemble → LayeredContextAssembler → PromptAssembler (compose.py)
                      ├ _call_model → _chat → _resolve_images
                      │    └ RoutedModelClient.chat_stream (gateway/task_router.py)
                      │       ├ TaskRouter.candidates → resolve_task (config/models_file.py)
                      │       ├ EndpointLimiter.slot (gateway/limiter.py)
                      │       └ OpenAICompatClient.chat_stream (gateway/openai_compat.py)
                      │          └ _stream_chat_completions / _stream_responses
                      │             └ StreamDelta → StreamToolCall → StreamFinal
                      │    ├ StreamDelta ← 模型文本 / submit_answer.answer 增量（打字机）
                      │    └ stream.on_token → _QueueStreamCallback → SSE "token"
                      ├ _execute_tools → ToolRegistry.invoke → SSE "tool.end"
                      └ _validate → CitationValidator → finish_turn → SSE "message.end" → "done"
```

### 链 B：上传 PDF → 解析 → 文档问答

```
web ConversationView.onPdfPicked → store.uploadAndUpgrade
 ├ POST /documents → DocumentService.upload
 │   └ validate_pdf → sha256 去重 → BlobStore.put → DocumentRow(uploaded)
 ├ POST /workspaces → ConversationService.create_workspace      建任务 + 会话升级
 ├ POST /documents/{id}/parse → start_parse → 后台任务
 │   └ mineru_parse (tools/mineru.py)：三步协议 → 产物写回 BlobStore + DocumentStore
 │   └ _finish：parse_result(path→blob_ref) 落库，status=parsed
 └（解析完成后）POST /conversations/{id}/messages
    └ scope_id=document_id → agent="doc_qa" → ScopeAwareToolset 开放检索工具
       ├ search_document (documents/tools.py)：merged.md → 切分 → 打分 → block_id
       ├ lookup_figure → load_image → ImagePart 注入 → 模型看图
       └ submit_answer → _validate → finish_turn（citations 落 messages 表）
```

## 18. 当前边界事实

- API **无鉴权**（`user_id` 固定 `default`）；局域网暴露即全员可读写。
- `thread_id=conversation_id` 承载多轮历史；**取消/异常会清空 checkpoint**（`purge_conversation_thread`），`stop_reason=error` 也清空（节点异常可能残留 pending 节点）。
- 检索为**实时切分扫描**（无 `document_segments` 预建索引，步 4 跳过）；仅适用单文档英文论文规模。
- 最终答案打字机已实现：网关流式消费 `submit_answer` 参数时增量解出 `answer` 字段（`_extract_partial_answer`）作为 `token` 事件透出；Qwen 回退端点（Hermes 文本调用）无此提取。
- `mineru_parse` 未配置 `MINERU_URL` 时不注册；MinIO 未配置时 BlobStore 落本地 `data/blobs/`。
- 消息分页：`GET /messages` 返回**最新** limit 条（升序），`before` 为向上游标。
- 探索子 agent：**串行**（一轮回复内多信息缺口按 ReAct 顺序逐个探索；并发多 query 属 P2 完整 Supervisor 编排，AGENTS.md §9）；探索 thread checkpoint 结束即删（回看走 runs 表，`GET /runs/{run_id}/children`，7 天自动清理，结论保留在 messages 主回答）；探索中途崩溃无交互式恢复（失败直接 `ok=false`，重试由主 agent 决定）；非流式请求不发射 `explore.*`（探索照常执行）；分子服务未配置时相关探索需求落 findings 的 `gaps`（`optional_scope_tools` 静默降级）；`pdf_pages` Skill 与 `render_pages` Tool 两份实现并存（P1 共源）；前端 `explore.*` 消费与折叠卡已实现（见 `web/docs/EXPLORER-PLAN.md`）。


### 已实现的选图追问链路

1. 解析成功后，`MolecularService` 将图表检测/识别结果写入 `documents.molecular_result`。`figures[]` 保存 `img_path/blob_ref/width/height/status/molecules`；分子保存 `index/bbox/status/crop_blob_ref/smi/esmi/markush/sru/groups/error` 等字段。`figures[].index` 是处理顺序，不是 layout 区域号；演示 JSON 与目录导出均不是权威来源。
2. 前端从干净原稿叠加合并区域，按 layout 的真实0起始编号选图；`buildMoleculeContextNote` 自动传递页码、区域、内部来源和分子框号/状态。用户正文只需提分子框号。
3. 主 Agent 结合当前追问和历史确定信息缺口，通过 `explore_document` 的结构化 task 交接对象、背景及来源、问题和完成标准。子 Agent 使用独立 thread，不自动继承全部历史原文；旧调用未提供 task 时仍兼容。
4. 子 Agent 可检索、看页面概览及带区域编号的单页，再用 `inspect_layout_block` 确定区域。该工具按完整图像路径和原图 blob 版本匹配已有分子 JSON，重建全部 bbox/编号的标注图，分页返回结构参考；没有同图结果时明确状态，不假造结构。
5. 标注图的 `data.image` 与显式 `context_image=true` 经通用 Runtime / ImageResolver 自动进入下一次模型请求；`source_blob_ref` 保留原图，分页不改变框号。工具追踪参数保持对象，`api/agents.py::_trace_args` 安全兼容旧 repr。
6. 子 Agent 返回 findings/gaps，主 Agent 汇总回答；前端展示可回看的过程和可点击位置。聊天 `ChatFigure` 独立读取当前文档分子结果，按唯一精确 blob 匹配并叠加框，刷新后重建；这不是历史标注快照，不改变模型原图输入。

详细契约见 [layout-region-exploration.md](design/layout-region-exploration.md)，前端模块见 [CODEMAP.md](../web/docs/CODEMAP.md)。通用并发 Supervisor、父子会话恢复及完整长历史压缩仍未实现；UI 和工具映射一致不代表模型自然语言转写分子结构必然准确。


### 已有识别复用与按需重做（2026-12-09）

主 Agent 与 explorer 默认直接使用同图同版本的已有分子识别结果，简要标明机器识别来源；不因本轮未重做而拒绝提供结构。缺失结果或用户明确要求重做时，explorer 可通过 `detect_molecules → crop_image_regions → recognize_molecules` 补充；有可用 bbox/裁剪图时仅补缺失环节。检测使用原图 `source_blob_ref`，不使用带标注框图；新检测编号必须按 bbox 与原框对应，不能直接覆盖旧编号。按需结果不会自动写回文档分子 JSON，界面仍读取已持久化结果。工具未开放或调用失败须明确报告；用户明确要求不重做时继续遵守。已有选图位置时可直接选块核对，无须重复 grid/single 概览。


### 空文本区域与合并段落（2026-12-10）

`web/src/lib/mergedText.ts` 在前端按需匹配空text区域与完整合并文本，`BlockPopup.vue` 通过 `PdfViewerPanel` 传入的原稿实例提取该bbox文字。候选仅限同页前序和前一页，有足够文本重叠且无歧义才展示完整来源；编号和源字段不变。此功能未改后端 layout、search_layout 或 inspect_layout_block 返回值，不能据此前端展示推断后端空块已获得文本。测试样例 `tests/fixtures/merged_text_regions.json` 与 `web/scripts/check-layout-contract.mjs`。


### 文本附件与补充探索（2026-12-10）

- `conversations/text_context.py`：`TextContext` 输入契约和不可信资料JSON组装；保存文档/layout版本、点击位置、完整文本来源位置及文本，不增加Runtime业务逻辑。
- `api/conversations.py`：`text_contexts` 可选参数（16段/32000字符），校验当前绑定文档后同图片路径进入 `begin_turn`；完整快照送主Agent，用户正文保持原样，两种消息接口均支持。
- `conversations/service.py::begin_turn/message_dict`、`persistence/models.py::MessageRow.text_contexts`：消息文本快照保存/返回；`migrations/versions/0005_text_contexts.py` 增量JSON/JSONB列，旧记录默认空数组。快照是用户提供资料，需按需读工具确认引用，不是原文权威对象。
- `agent/runner.py::doc_qa`：使用source_ref查完整来源、selected_ref标识点击位置；缺口通过现有 `explore_document` task交接与结果汇总，子Agent不默认继承整段历史。
- `tests/unit/test_text_context.py` / `test_explorer.py`：预算、来源输入、SQLite旧消息迁移、双API持久化与子Agent交接；`tests/integration/test_postgres_runtime.py` 增加JSONB快照和用户隔离回归，独立临时PG库已实跑2项通过。
