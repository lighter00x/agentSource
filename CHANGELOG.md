# Changelog

格式参考 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)。仅记录当前仓库仍然存在的实现；已经移除的历史业务模块不再保留在本文件中。

## [Unreleased] - 2026-11-30 · 用户可见会话管理层（任务 / 会话 / 消息）

### 新增

- 新增迁移 `0003_conversations`：`workspaces`（任务，绑定单文档，`(user_id, document_id)` 唯一）、`conversations`（会话，`id` 同时作为 LangGraph `thread_id`，`workspace_id` 可空即普通会话）、`messages`（展示态消息，含 `status` / `in_progress` 与「同会话单进行中消息」部分唯一索引）；`documents` 增加 `index_status` / `index_error` 两列。
- 新增 `ConversationService`（`conversations/service.py`）：任务/会话/消息 CRUD、上传文档升级（回填会话 `workspace_id`，同用户同文档幂等、跨任务绑定返回 409）、消息发送的非流式闭环（`begin_turn` / `finish_turn`）、数据库级并发互斥（部分唯一索引兜底，不依赖进程内锁）、进程重启后把停留中的 assistant 消息标为 `cancelled`（`mark_stale_turns_cancelled` 已接入应用 lifespan，启动时自动调用）。
- 新增 `/api/v1/workspaces` 与 `/api/v1/conversations`：任务列表/详情/重命名/删除、会话创建/详情/重命名/删除、消息列表与 `POST /conversations/{id}/messages`（非流式发送，SSE 后续接入）。
- 新增 `doc_qa` Agent：`tools=["load_image"]` + `scope_tools=["search_document", "lookup_figure"]`，仅在会话绑定文档（`scope_id` 非空）时开放检索工具。
- 新增文档业务工具 `search_document` / `lookup_figure`（`documents/tools.py`，宿主业务层）：按 `scope_id`（= `document_id`）从 `parse_result` 取 `*_merged.md` 实时切分检索，未绑定/未解析时显式 `ok=false`；`lookup_figure` 按图片路径返回 `blob_ref`。

### 变更

- `AgentRuntime`：LangGraph checkpoint 的 `thread_id` 从 `run_id` 分离为独立参数，默认仍回落 `run_id`（单次运行兼容）；`run()` 拒绝「同一 `thread_id` 下 `run_id` 重复」而非「有检查点」，多轮对话由宿主层传入会话级 `thread_id` 累积历史。本轮 user 输入统一作为 `messages` 首条消息进入 checkpoint，assembler 不再重复注入 `user_input`。
- `AgentDefinition` 新增 `scope_tools` 字段与 `ScopeAwareToolset`：`tools` 始终开放，`scope_tools` 仅在 `ToolContext.scope_id` 非空时追加；与 `progressive_disclosure` 互斥（消除原设计不存在的 `document_bound` 字段矛盾）。
- `AgentRunner.run` / `resume` 新增 `thread_id` 参数，透传会话级线程键。

### 验证

- `ruff format --check`、`ruff check`、`mypy` 全部通过；完整测试 139 项通过，1 项 PostgreSQL 集成测试因未设置 `TEST_DATABASE_URL` 跳过。
- `tests/unit/test_conversations.py` 9 项：升级（含跨任务绑定 409）、同文档幂等、`conversation_scope_id`、消息生命周期与 `RUN_IN_PROGRESS` 并发互斥、多轮历史累积（`thread_id` 复用）、级联删除、进程重启后 stale 消息标 cancelled、缺失 404。
- `tests/unit/test_doc_qa.py` 3 项：`doc_qa` 的 scope 动态开放（无文档只 `load_image`，绑定后追加检索工具）、`search_document` 未绑定文档显式失败、检索命中返回 `seg_0` 与内容。

## [Unreleased] - 2026-11-30 · 文档上传与解析 API

### 新增

- 新增 `documents` 表（迁移 `0002_documents`，`DocumentRow`）：记录前端上传的 PDF（`pdf_blob_ref` / `sha256` / `bytes`）、解析状态（`uploaded` → `parsing` → `parsed` | `failed`）、MinerU `parse_task_id`、产物索引 `parse_result` 和错误信息。`(user_id, sha256)` 唯一，同一用户重复上传相同内容返回已有记录。
- 新增 `DocumentService`（`documents/service.py`）：上传校验（按字节嗅探只接受 PDF，上限 200 MB）、按内容去重、触发并跟踪解析。解析在进程内 `asyncio.Task` 中调用 `mineru_parse`，状态写回 `documents` 表；后台任务抛异常也会落到 `failed` 状态，不会让文档卡在 `parsing`。`Services.aclose()` 等待后台任务结束。
- 新增 `/api/v1/documents`：`POST`（multipart `file`，201）、`GET`（列表，分页）、`GET /{id}`（详情，`parsed` 时附 `parse_result`）、`POST /{id}/parse`（202；正在解析中 409 `ALREADY_PARSING`；`parsed` / `failed` 后可重新触发）。所有查询按 `user_id` 隔离，跨用户访问返回 404。
- 新增依赖 `python-multipart`（FastAPI 文件上传需要）。
- 新增级联删除：`DELETE /documents/{id}` 删除文档及其全部派生数据（PDF blob、产物 blob、目录视图、`documents` 记录）。删工作区级联删除其会话（含消息与 LangGraph checkpoint）与文档；删会话删消息与 checkpoint。`BlobStore` 协议新增 `delete`，`DocumentStore` 协议新增 `delete_doc`（S3 / 本地 / 内存 / Tee 均实现）。blob 是内容寻址的，**只删没有其他文档引用的 blob**；`TeeDocumentStore.delete_doc` 对单个后端失败只记日志不阻断。

### 变更

- 开发数据库切换到新建的 `drugpaper_v2`（`.env` 的 `DATABASE_URL`）。旧库 `drugpaper` 的 `alembic_version` 停在旧项目的 `0007_figure_agents`，且 `documents` 表名已被旧业务表占用、结构不同，与当前迁移链（`0001_framework` → `0002_documents`）不兼容；旧库原样保留未动。

### 验证

- `ruff format --check`、`ruff check`、`mypy` 全部通过；完整测试 146 项通过，1 项 PostgreSQL 集成测试因未设置 `TEST_DATABASE_URL` 跳过。
- `tests/unit/test_documents.py` 15 项（SQLite + 本地 BlobStore + 假 `mineru_parse`）：PDF 校验（空 / 非 PDF / 二进制拒绝）；上传登记并写入 blob；重复上传幂等（同 ID，保留首次文件名）；非 PDF 415；列表与详情按 `user_id` 隔离；不存在 404；后台解析完成并记录 `parse_task_id` / `parse_result` / `parsed_at`；解析中重复触发 409 且工具只调一次；完成后可重新触发；工具返回失败与工具抛异常都转为 `failed`；跨用户触发 404。
- Alembic 在新建空库 `drugpaper_v2` 上从零执行 `upgrade head`：`alembic_version = 0002_documents`，`documents` 表 15 列与 `uq_documents_user_sha256` / `ix_documents_user_status` 索引实库确认，`lg` schema 就绪。
- 真实端到端（`drugpaper serve --port 18081`，`10_1021_acs_jmedchem_2c00949.pdf` 8.2 MB）：`POST /documents` 201 `status=uploaded` → 重复上传 `created=false` 同 ID → `POST /parse` 202 `status=parsing` → 立即再触发 409 → 轮询 90 s 后 `status=parsed`，`parse_task_id=fe45a795…`，`parse_result.files` 69 个（`images/` 19、`merged_images/` 17、`debug_*/` 23），无 warning → `GET /documents` 列表正确 → 上传 `README.md` 返回 415 → `documents` 表落库 `files=69`。

## [Unreleased] - 2026-11-30 · 图像输入链路

### 新增

- `AgentRuntime.run()` 与 `AgentRunner.run()` 的 `user_input` 放宽为 `str | list[ContentPart]`：首轮可直接带 `ImagePart(blob_ref=…)`，图像是任务输入时只需一次模型调用。`AgentState.user_input` 以 `model_dump()` 形式进 checkpoint，`SimpleAssembler` / `LayeredContextAssembler` 均支持多模态首轮输入；`CapabilityRouter` 的 intents 取首轮输入的纯文本视图。
- 新增 `ImageResolver` 协议（`agent/interfaces.py`）与默认实现 `BlobStoreImageResolver`（`agent/images.py`）：运行时在 `_chat()` 发请求前把 `ImagePart.blob_ref` 解析为 `data_b64`，只替换发给模型的请求副本，`state` / checkpoint 里的 `blob_ref` 原样保留，图像字节不进 checkpoint。`BlobStoreImageResolver` 按 `ctx.user_id` 取 BlobStore，并以实际字节嗅探修正 `mime`。解析失败抛 `ModelError`，转为显式的模型调用失败，不带未解析图像发请求。
- 新增 `load_image` Tool（`tools/images.py`）：按 `blob_ref` 从 BlobStore 加载图像到下一轮上下文。OpenAI 协议下 `role=tool` 内容只能是字符串，因此工具只返回元数据，`AgentRuntime._execute_tools` 看到成功结果后追加一条带 `ImagePart(blob_ref)` 的 user 消息。`image_from_tool_result` 对工具名、结果状态、`blob_ref` 格式和图像 MIME 做校验，防止篡改后的工具结果注入任意内容。
- 新增 `viewer` Agent：路由到 `vision` 任务，固定开放 `load_image`，预算 4 步 / 6 次模型调用 / 180 s。
- `POST /api/v1/agents/{name}/runs` 新增可选 `image_blob_refs`（最多 16 个）：随 `input` 一起作为首轮 `ImagePart` 送入模型；纯文本请求行为不变。
- 网关兜底解析 Hermes 风格文本工具调用（`<function=…><parameter=…>`）：Qwen 系模型在端点未配工具解析器时把调用当文本输出，`_to_response` 现在把它解析为结构化 `ToolCall`，不再被当成最终答案。

### 变更

- 网关不再把 `ImagePart.blob_ref` 当本地文件路径读取（`openai_compat.py` / `task_router.py` 删除 `Path(blob_ref).read_bytes()`）；未解析的 `blob_ref` 到达网关时显式报错。`ImagePart.blob_ref` 的语义统一为 BlobStore 内容引用。
- `models.yaml`：`text_llm` / `text_llm_fallback` 的 `modalities` 改为 `[text, image]`；`vision` 任务优先 GPT（`llm` 同一端点），重试耗尽后回退 Qwen，并要求 `tool_calling`。
- 网关把"Upstream request timed out"归为 `ModelUnavailable`（可重试），此前被当成不可重试的 `ModelBadResponse`，导致上游超时后不回退候选模型。

### 验证

- `ruff format --check`、`ruff check`、`mypy` 全部通过；完整测试 112 项通过，1 项 PostgreSQL 集成测试因未设置 `TEST_DATABASE_URL` 跳过。
- `tests/unit/test_images.py` 15 项：网关拒绝未解析 `blob_ref`、接受 `data_b64`；`load_image` 只返回元数据、拒绝缺失 / 非图像、拒绝篡改或外来结果；首轮图像在发请求前解析且 checkpoint 不含字节；无 resolver 时 `blob_ref` 保持未解析；解析失败转为显式 `error` 且不发请求；`load_image` 成功后追加带图像的 user 消息且 tool 消息不含字节；`load_image` 失败不注入图像；Hermes 解析（基础、JSON 参数与多调用、忽略普通文本）；上游超时可重试、任意 `APIError` 不可重试。
- 真实端到端（Figure 1 of `10_1021_acs_jmedchem_2c00949.pdf`，`blob_ref 51b43331…`，MinIO 中读取，GPT `gpt-6-luna`）：首轮直接带图 1 次模型调用 11.3 s，`image_count=1`，准确识别两个化合物 `LY3154207` / `ASP4345`，与 `layout.json` caption 一致；`load_image` 路径 2 次模型调用 `tool_calls=1` `images=1`，回答一致；HTTP `image_blob_refs` 入口 1 次调用 13.0 s，`image_count=1`。
- 真实验证发现并修正：Qwen 端点（`10.154.24.54:3000`）未配工具解析器，`load_image` 调用以 Hermes 文本返回、`tool_calls=[]`，运行时误走纯文本转换路径并让模型在无图情况下编造答案（"中国行政区划"、"红苹果"）；补 Hermes 解析后此路径可用。GPT 端点两次"Upstream request timed out"（约 59 s），归为可重试后正常回退。

## [Unreleased] - 2026-11-29 · 远程文档解析 Tool、MinIO 对象存储与 Blob 上传入口

### 新增

- 新增 `mineru_parse` Tool（`drugpaper/tools/mineru.py`）：把 BlobStore 中的 PDF 提交给 MinerU 兼容的远程文档解析服务（`POST /api/v1/tasks` → 轮询 → `GET /result`），把返回的全部产物按 `path → blob_ref` 写回 BlobStore 并返回索引。Tool 只做协议适配，不解释产物内容，供 Skill 通过 `manifest.tools` 白名单调用。产物 `path` 原样保留；`content`（文本/JSON）、`content_base64`（二进制）和 `/download` 兜底三种格式均支持。
- 新增 `POST /api/v1/blobs` 上传入口：按字节嗅探类型（PDF、图片、JSON），返回 `blob_ref`；同内容幂等，空体 / 超限 / 不支持类型分别返回 400 / 413 / 415。
- 新增 `Settings.mineru_base_url` 及 `MINERU_*` 超时配置（地址读取环境变量 `MINERU_URL`）。未配置地址时不注册 `mineru_parse`，引用它的 Skill 会在注册时因工具不存在而显式失败。
- 新增 S3 兼容对象存储（MinIO）支持：`S3BlobStore`（`storage/s3.py`）实现 `BlobStore` 协议，键布局 `blobs/{user_id}/{ref}`；配置 `S3_ENDPOINT_URL` 即启用，未配置回落到 `LocalFsBlobStore`。`Services.store` 类型放宽为 `BlobStore` 协议，`store_for()` 与 `from_settings()` 按配置选择实现，上层调用方不变。新增依赖 `minio>=7.2.20`。
- 新增文档目录视图抽象 `DocumentStore`（`storage/documents.py`），两个实现共用同一协议：`S3DocumentStore` 写 `documents/{user_id}/{pdf_sha256[:16]}/{path}`，`LocalDocumentStore` 落本地 `documents_root/`。配置 S3 且配置了 `documents_root` 时通过 `TeeDocumentStore` 双写（MinIO 是后端存储，本地留一份可直接打开的层级视图）；只配其一时单写。任一后端失败只记 warning，不影响其他后端和 Tool 成功。`mineru_parse` 只依赖协议，输出 `local_dir` / `files[].local_path` 为定位标识（MinIO 为 `s3://bucket/key`），并追加 `index.json`（每次解析一条：`task_id`、`doc_out`、`path → blob_ref → 定位`）。

### 变更

- `mineru_parse` 的轮询超时抛 `MineruError` 而非 `TimeoutError`，避免被 `ToolRegistry` 的外层 `wait_for` 混同为通用 `timeout` 而丢失任务 ID 与当前状态。
- `mineru_parse` 各阶段超时通过 `MineruTimeouts` 从配置注入（`MINERU_TIMEOUT_S` / `MINERU_POLL_INTERVAL_S` / `MINERU_SUBMIT_TIMEOUT_S` / `MINERU_STATUS_TIMEOUT_S` / `MINERU_RESULT_TIMEOUT_S`），环境变量名沿用已有 `.env`，服务地址读取 `MINERU_URL`。Tool 外层超时覆盖轮询上限与各阶段超时之和。
- 二进制产物（`content_base64` 与 `/download`）解码后按服务端 `size_bytes` 精确校验，不符即失败；`content` 路径（文本/JSON 对象）不做长度校验，因为服务端给的是解析后对象而非原始字节，重序列化长度必然不同。

### 安全

- `mineru_parse` 对服务端返回的产物 `path` 做校验：拒绝绝对路径、空段、`.`/`..` 段、控制字符、反斜杠、冒号和 Windows 保留字符，防止拼入 `/download/{path}` URL 或落盘时穿越；其余 Unicode（中文、空格、括号等）放行，`/download` 路径按段百分号编码。
- `S3BlobStore` / `LocalDocumentStore` / `S3DocumentStore` 对 `user_id` 与相对路径做同等校验。

### 文档

- README 补充内置 Tool 表、`mineru_parse` 输入输出结构与显式失败条件、Blob 上传用法、存储布局（MinIO 与本地两种模式）；`.env.example` 增加 `S3_*`、`MINERU_*` 与 `DOCUMENTS_ROOT` 配置项。

### 验证

- `ruff format --check drugpaper tests skills`、`ruff check drugpaper tests skills`、`mypy` 全部通过。
- 完整测试：97 项通过，11 s 正常退出（`tests/unit/test_s3_storage.py` 23 项：读写回环、幂等、缺失、非法 ref、用户隔离、非法 user_id、S3 错误包装、响应流释放、URL 代理、目录视图层级与 `index.json`、路径校验、写入错误包装、客户端 URL 解析、`Services` 按配置切换（含 S3 + 本地双写）、`TeeDocumentStore` 全后端写入 / 单后端失败隔离 / 全部失败抛错 / 至少一个后端；`tests/unit/test_mineru_tool.py` 31 项）；1 项 PostgreSQL 集成测试因未设置 `TEST_DATABASE_URL` 跳过。
- 修复测试基础设施：`FakeMineru` 的状态序列迭代器原在 `transport()` 内只创建一次，同一 transport 第二次解析时永远返回 `running`，导致 Tool 按配置轮询 20 分钟、pytest 进程不退出。现改为每次 `POST` 重置。
- 真实 MinIO 端到端（`10_1021_acs_jmedchem_2c00949.pdf`，8.2 MB / 17 页，MinerU `0.1.0`，MinIO 容器 `127.0.0.1:19000`）：`S3BlobStore` 生效，77 个产物全部写入 `blobs/default/{ref}` 并逐一回读长度一致；目录视图 78 个对象写入 `documents/default/add53facc553df30/`，`images/`、`merged_images/`、`debug_*/` 层级完整，`index.json` 记录完整；Tool 总耗时约 91 s，无 warning。审计确认零测试残留。
- 真实验证发现并修正：minio-py 只接受 `host:port` 不接受带 scheme 的 URL（`S3_ENDPOINT_URL` 沿用 boto3 风格，`make_client` 解析 scheme 决定 `secure`）；minio-py 构造参数名为 `access_key` / `secret_key`。

## [Unreleased] - 2026-11-29 · 业务残留清理与渐进式披露接线

### 新增

- 默认 `assistant` Agent 接入渐进式 Skill 披露：每轮 prompt 注入有界能力目录（`CapabilityRouter` 按 manifest 触发词预选，L1→L0 预算降级），Skill 需通过 `load_capability` 激活后才能调用（最多 6 个、LRU 卸载、空闲 4 轮自动卸载）；未激活的 Skill 直接调用显式返回 `capability not loaded`。
- `AgentDefinition.progressive_disclosure` 开关：开启时 Skill 不再静态开放；`collaborator` 保持固定工具集且不开放披露元工具。
- `Settings.prompts_root`：宿主公共 prompt 片段目录可配置（默认 `./prompts`，支持 `PROMPTS_ROOT` 环境变量）；`SkillRegistry`/`SkillWatcher` 注入使用，热加载仅在该目录存在时监听。

### 变更

- 新增 `drugpaper/compose.py` 承接 prompt 组装基础设施（token 估算、`PromptAssembler`、能力目录打包），只依赖 gateway 消息协议；`skills` 引擎与 `capabilities` 披露层共同依赖它，消除 `skills ↔ capabilities` 循环依赖。
- `LayeredContextAssembler` 迁至 `agent/defaults.py`（ContextAssembler 扩展点实现），带精确类型标注。
- 能力披露元工具（`find/describe/load/unload_capability`、`read_skill_resource`）不再绑定共享 Toolset 实例，改按受众与容量上限构建；agent 侧只开放 `skill`/`toolkit` 两类能力，不能经披露加载绕过 `AgentDefinition` 的工具边界。
- `DisclosureToolset` 受众默认值改为 `agent`；`DisclosureContext` 支持 `kinds` 过滤。
- `SkillServices` 移除未接线的 `default_toolset` 字段。

### 修复

- 删除业务残留：`prompts/common/` 下含剂量、靶点、论文文本等旧业务语义的片段（无任何 Skill 引用），同步删除死代码 `load_fragment` 与 `PROMPTS_ROOT` 模块路径推导（pip 安装后指向错误位置），Dockerfile 移除对应 COPY。
- 删除根目录空的 `scripts/` 残留目录。

### 验证

- `ruff format --check drugpaper tests skills`、`ruff check drugpaper tests skills`、`mypy` 全部通过。
- 完整测试：43 项通过（新增渐进式披露端到端、未激活拒绝后恢复、collaborator 固定工具集 3 项用例）；1 项 PostgreSQL 集成测试因未设置 `TEST_DATABASE_URL` 跳过。

## [Unreleased] - 2026-11-29 · Agent Loop 审计修复

### 新增

- `AgentRunner.resume()` 与 `POST /api/v1/runs/{run_id}/resume`、CLI `drugpaper resume RUN_ID`：从 checkpointer 恢复中断的运行；已结束的运行直接返回结果。提供与原运行一致的 `session_id`/`task_id` 才能重新接上结果发布链路。
- `CollaborationService.fail_task()`：把未完成任务显式标记为 `failed` 并广播 `task_failed` 事件；同一错误幂等去重，已完成任务保持原状；失败后 `start_task` 会递增 `attempt` 并生成新的生命周期幂等键，支持重启后完成。
- `AgentRunResult.published` 与 `run_end` 追踪字段：标记最终答案是否已通过 `result_sink` 成功发布，作为任务失败传播的依据。
- 运行时测试补充：预算步数耗尽强制作答、工具调用超限跳过、纯文本结构化转换、取消后恢复、`submit_answer` 消息成对、校验耗尽不发布等 14 项新用例。

### 变更

- `submit_answer` 的每个 tool_call 现在在运行结束（成功、校验失败或持久化失败）时都有成对的 `role=tool` 消息，符合 OpenAI 协议要求，历史消息不再包含孤立工具调用。
- 运行绑定会话任务但未成功发布结果时，`AgentRunner` 自动调用 `fail_task` 显式标记任务失败；任务不再停留在 `queued`。取消（`CancelledError`）视为可恢复，不标记失败。
- LangGraph 把节点内取消包装为 `NodeCancelledError`；运行时将其恢复为 `CancelledError` 语义向上传播，不再误判为运行错误。
- 带 `topics` 过滤的 `read_events` 是临时查询，不再推进持久化游标；被过滤跳过的公告不会永久漏读，恢复至少一次投递语义。
- `AgentDefinition.tools` 引用未注册工具时 `AgentRunner` 显式抛错，不再静默丢弃。
- `SkillRegistry.resolve` 从快照重载时复核 `content_hash` 与注册时冻结的版本一致；被篡改的快照显式失败并要求重新注册。
- `DbTracer` 按 `run_start` 事件中的 `user_id` 归属运行记录，非默认用户也能通过 `GET /runs/{run_id}` 读到自己的记录；`run_end` 后清理进程内 `_meta`。

### 修复

- `SkillRuntime` 进程内去重锁字典在超过 256 个 key 时清理空闲锁，避免长期运行进程无界增长。

### 验证

- `ruff format --check drugpaper tests skills`、`ruff check drugpaper tests skills`、`mypy` 全部通过。
- 完整测试：40 项通过；1 项 PostgreSQL 集成测试因未设置 `TEST_DATABASE_URL` 跳过。

## [Unreleased] - 2026-11-27 · Skill/Tool 执行链加固

### 新增

- 新增 `pdf_pages` Skill：从 BlobStore 读取 PDF，将指定页渲染为 JPEG，或将 1–4 页按最多 2×2 网格拼成缩略图；输出图片写回 BlobStore 并返回 `pdf_page_images` Artifact。输入 Schema 限制页码数量、DPI、JPEG 质量、最长边与格间距，越界页码、加密/损坏 PDF 和缺失 blob 均显式失败。
- Skill 回放用例支持在 `tests/fixtures/` 放置二进制 fixture，并在输入中用 `"$fixture:<相对路径>"` 引用；回放时 fixture 按 SHA-256 写入内存 BlobStore，`pdf_pages` 的渲染与拼接回放不依赖磁盘路径或外部服务。
- 新增 `tool_echo` 示例 Skill，覆盖 `manifest.tools` 声明、Skill 内调用框架 Tool、回放桩、Artifact 持久化与引用返回的完整链路。
- Skill 回放用例支持通过 `tool_results` 为声明的 Tool 提供确定性结果，避免注册测试依赖真实外部服务。

### 变更

- 回放执行上下文现在提供 `MemoryBlobStore`，使 Python Skill 可以在注册测试中走与生产一致的 `ctx.blobs` 读写路径。

### 修复

- Skill 运行上下文现在接入框架 `ToolRegistry`；Skill 可调用 `manifest.tools` 白名单内的非 Skill Tool，并继续复用参数校验、超时、错误转换和输出约束。
- 修正 Skill Tool 的 `refs`：返回实际 Artifact ID，不再错误地返回输入 `target_ref`，从而与引用校验语义一致。
- Skill 禁用或删除后，刷新能力注册表会同步卸载对应动态 Tool，避免旧版本继续被调用；同时阻止 Skill 名称覆盖框架内置 Tool。
- 没有 `tests/cases/*.json` 的 Skill 不再因空集合判断而误通过注册，现以 `E_CASE_MISSING` 标记为无效。
- Tool 引用协议注释统一为稳定对象 ID，避免将引用误限定为旧的节点模型。

### 文档

- README 与 `skills/README.md` 补充 `pdf_pages`、BlobStore PDF 输入、`$fixture:` 回放 fixture 以及内存 BlobStore 的说明。
- README 明确 Skill 至少需要一个回放用例，并补充 Tool 白名单、运行时失败行为、热卸载及 `tool_results` 写法。
- 新增根目录 `AGENTS.md`，固化项目最终目标、架构边界、Tool/Skill 契约、单会话 JSON 协作原则、上下文与多智能体演进要求，以及后续智能体的测试和交付标准。

### 验证

- `ruff format --check drugpaper tests skills`、`ruff check drugpaper tests skills`、`mypy` 全部通过。
- 完整测试：26 项通过；1 项 PostgreSQL 集成测试因未设置 `TEST_DATABASE_URL` 跳过。
- `pdf_pages` 注册时两个回放用例（`render_pages`、`stitch_pages`）通过；单元测试验证真实渲染尺寸、JPEG 输出、2×2 拼接、越界页码、超量页码和缺失 blob 的失败路径。

## [0.6.0] - 2026-11-26 · 框架收口与可运行 Agent 闭环

### 变更

- 删除残留的文档、化学、视觉、检测、OPSIN、YOLO、MinerU、MolParser、Figure/Reader/Lookup 等业务模块、配置、prompt、脚本和服务定义；核心包只保留通用 Agent 能力。
- 删除旧业务前端 `web/`、旧部署件 `deploy/`、`services/moldet/`、`services/opsin/` 及全部阶段脚本；这些内容仍可从历史提交恢复。
- `SkillManifest` / `SkillResult` 去掉 `vision_structuring`、节点/事实/关系提议和化学字段，只保留通用的输入/输出 Schema、产物、质量、预算、工具白名单与披露。
- `ToolContext`、`RunRow`、`ArtifactRow`、`AgentSessionRow`、`SkillContext` 的 `document_id` 统一改为可选的 `scope_id`，框架不解释其业务语义。
- Alembic 迁移收敛为单一 `0001_framework` 基线，只创建运行、Artifact、Skill/能力和会话协作表；PostgreSQL 仍准备 `lg` schema 给 LangGraph checkpointer。
- `pyproject.toml` 移除 yolo extras 与不再使用的 rdkit/opencv/pillow/pint/pgvector/celery/jsonpatch/regex/wordninja 等依赖；`uv.lock` 同步收敛。

### 新增

- 新增 `AgentRunner`：装配 `AgentConfig`、工具集、模型、Tracer、Checkpointer、`SessionResultSink` 与 `SessionDiscoveryInjector`，API/CLI 不再手拼运行时。
- 新增内置 `echo` / `now` 工具；`bootstrap` 同时注册内置工具、协作工具和元工具。
- 新增示例 Skill `skills/text_echo/`，覆盖 manifest、SKILL.md、Schema、脚本、回放用例、注册测试、执行与 Artifact 落库。
- 新增 `POST /api/v1/agents/{name}/runs`、`GET /api/v1/agents`、`GET /api/v1/runs/{run_id}`。
- 新增 CLI `drugpaper agents` 与 `drugpaper run`，可直接跑通一次 ReAct + 工具调用 + 结构化答案。
- `Services` 统一管理数据库、Skill、Tracer、Checkpointer 生命周期；API lifespan 与 CLI 共用。
- 新增 `CitationValidator`：引用必须出现在本轮工具结果中，失败时先重答再清理无效引用。
- API 通过 `api.principal.UserIdDep` 预留多租户入口；当前固定 `default`，不实现鉴权/RLS。

### 修复

- `PromptAssembler` 现在按预算裁剪历史，并以 `user` 消息为切点避免孤立的 tool 结果；`LayeredContextAssembler` 的 per-run 缓存改为有界 LRU，`last` 按 run 读取，避免并发串扰。
- 能力披露写库失败不再打断已完成的模型调用。
- 节点异常统一转为 `AgentRunResult(stop_reason=error)`，不再向调用方泄漏未处理异常。
- `AgentRuntime.run` 检测已存在的 `run_id` 检查点并显式报错；恢复必须走 `resume()`。
- `AgentRunner` 在返回前 flush Tracer，保证 `GET /runs/{run_id}` 立刻可见。

### 验证

- `make test`：20 个单元测试通过；PostgreSQL 集成测试在未设置 `TEST_DATABASE_URL` 时跳过。
- 设置 `TEST_DATABASE_URL` 后，嵌入式 PostgreSQL 集成测试通过：迁移、checkpointer、Agent 运行与 `runs` 落库均为实库验证。
- `make lint`：ruff check、ruff format --check、mypy strict 全部通过。
- 空 SQLite 执行 `drugpaper db upgrade` 只创建 12 张通用表；PostgreSQL 同样创建 12 张表并准备 `lg` schema。
- 假模型端到端验证：直接调用与 HTTP API 均完成 `echo` / `text_echo` 工具调用、`submit_answer`、Schema 校验、引用校验与 `runs` 落库。

## [0.4.0] - 2026-11-26 · 单会话多 Agent JSON 协作与持久化记忆

### 新增

- 新增单会话协作边界，使用独立的 `session_id`、`task_id` 与 `run_id` 区分大任务、子任务和单次执行，不形成跨会话长期记忆。
- 新增 `agent_sessions`、`agent_tasks`、`session_objects`、`session_events`、`session_cursors` 五张持久化表；迁移已并入 `0001_framework` 基线。
- 子任务创建时冻结 JSON Schema 与 Schema hash；最终产物经 Draft 2020-12 Schema 校验后，将不可变原始 JSON、payload hash、任务完成状态和 `task_completed` 公告在同一事务提交。
- 相同最终结果支持幂等重放；不同结果或幂等键内容冲突会显式失败；修正通过 `supersedes_id` 发布新版本。
- 实现“发现与取数分离”：共享公告只携带生产 Agent、责任范围、Schema、topic、字段目录、统计量、对象 ID 和 hash 等描述卡。描述卡属于不可信发现数据，不能作为事实或证据。
- 新增 `search_shared_objects`、`inspect_shared_object`、`read_shared_events`、`publish_shared_object` 四个模型工具，并注册到默认工具表；具体 Agent 仍通过 toolset/disclosure 决定是否开放。
- `AgentRuntime` 新增可选 `SessionDiscoveryInjector` 与 `SessionResultSink`。目录卡注入默认限制为每轮 20 条、8,000 字符，未装入的公告留待后续轮次；公告游标随 LangGraph checkpoint 推进。
- 只有通过运行时结构与业务校验的最终 JSON 才会持久化；持久化失败转换为显式运行失败，不产生虚假成功状态。
- 新增 `/api/v1/agent-sessions` 下的会话创建、任务创建/启动、结果提交、对象搜索/读取和公告读取接口。
- 新增 `docs/interfaces/session-collaboration.md`，说明装配方式、数据边界、JSON 引用规则与一致性保证。

### 验证

- 协作层 10 项单元测试通过。
- Ruff 与定向 mypy 检查通过。
- Alembic 从空 SQLite 数据库升级至 head；五张协作表及 JSON 对象复合唯一约束实库确认。
- 7 个新增 OpenAPI 路径正常生成。

## [0.3.0] - 2026-10-01 · Skill 运行时与渐进式披露

- 保留严格的 Skill 包加载、Manifest/Schema 校验、版本注册、快照、执行、文件监听与运行时协议。
- 保留能力索引、触发路由、分层披露、Prompt 预算组装、元工具和动态 Toolset。
- 保留模型任务路由、Skill 执行上下文、材料装配和 Artifact/Run 持久化基础。

## [0.2.0] - 2026-09-30 · 持久化与存储基础

- 保留 SQLAlchemy 异步数据库、Alembic 迁移链和 SQLite/PostgreSQL 兼容基础。
- 保留 Artifact、运行记录与依赖等通用持久化模型及 artifacts 仓储。
- 保留本地内容寻址 BlobStore、数据库 Tracer 和 LangGraph checkpoint 支持。
- 保留 Work Unit 与 Artifact 等通用领域模型。

## [0.1.0] - 2026-09-30 · 最小 Agent Runtime

- 保留模型消息、请求、响应与结构化输出协议，以及 OpenAI 兼容模型客户端和任务路由。
- 保留 Tool 协议、Tool 注册表、参数校验、超时、异常转换与有界输出。
- 保留 `AgentState`、预算、扩展接口、默认 Toolset/ContextAssembler 和 `AgentConfig`。
- 保留基于 LangGraph 的 `AgentRuntime`：模型调用、并行工具执行、最终答案提交、校验反馈、预算终止、恢复与 tracing。
- 保留 JSONL、控制台和数据库 tracing 实现。
