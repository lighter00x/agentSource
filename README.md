# drugpaper

通用 Agent 框架：基于 LangGraph 的 ReAct 运行时、工具协议、Skill 包、能力披露、会话内多 Agent JSON 协作，以及一条可直接运行的 Agent 闭环。

> 当前是框架内核，不是特定业务系统。业务 Agent 通过 `AgentDefinition` 和 Skill 包接入；多租户隔离已预留 `user_id` 与查询入口，但鉴权和 RLS 尚未实现。

## 快速开始

```bash
uv sync
cp .env.example .env          # 填写 LLM_BASE_URL / LLM_API_KEY / LLM_MODEL
uv run drugpaper db upgrade   # 未配置 DATABASE_URL 时使用本地 SQLite
uv run drugpaper agents       # 列出内置 Agent
uv run drugpaper run "请先调用 echo 工具，然后回答：闭环是否可用？" --agent assistant
```

启动 API：

```bash
uv run drugpaper serve        # http://127.0.0.1:8000/docs
```

```bash
curl -s http://127.0.0.1:8000/api/v1/agents
curl -s -X POST http://127.0.0.1:8000/api/v1/agents/assistant/runs \
  -H 'Content-Type: application/json' \
  -d '{"input":"用 echo 工具确认链路，然后回答 ok"}'
curl -s http://127.0.0.1:8000/api/v1/runs/<run_id>
curl -s -X POST http://127.0.0.1:8000/api/v1/runs/<run_id>/resume \
  -H 'Content-Type: application/json' -d '{}'
```

`run` 返回结构化 `AgentRunResult`：`answer`、`stop_reason`、步数/模型调用/工具调用计数、token 用量、warnings 与错误；`published` 标记最终答案是否已发布到会话任务。运行记录写入 `runs` 表，事件同时写入 `runs/<run_id>.jsonl`。

中断的运行可恢复（CLI：`uv run drugpaper resume <run_id>`；API：`POST /runs/{run_id}/resume`）。已结束的运行直接返回结果；恢复时提供与原运行一致的 `session_id`/`task_id` 才能重新接上结果发布链路。取消（进程中断）不视为任务失败，可安全恢复。

## 目录

```text
drugpaper/
  agent/          AgentRuntime（LangGraph ReAct）、预算、校验器、Runner、检查点
  gateway/        ModelClient 协议、OpenAI 兼容客户端、任务路由、端点限流
  tools/          Tool 协议、注册表、内置 echo/now、可选的 mineru_parse（远程文档解析）
  skills/         Skill manifest/加载/测试/执行/注册/热加载
  compose.py      Prompt 组装基础设施：token 估算、预算组装、能力目录打包
  capabilities/   能力索引、确定性预选、元工具、渐进式披露 Toolset
  collaboration/  会话内多 Agent：任务、不可变 JSON 对象、公告流、游标
  persistence/    SQLAlchemy 模型、Artifact 仓储、Alembic 迁移
  api/            FastAPI：Agent 运行、Skill 目录、会话协作、Blob 上传/下载、文档管理
  documents/      PDF 上传登记、按内容去重、后台解析与状态跟踪
  tracing/        JSONL / 控制台 / 数据库 Tracer
  storage/        内容寻址 BlobStore（S3/MinIO 或本地文件系统）与文档目录视图
  domain/         通用 ID、Artifact、Work Unit
config/models.yaml 模型注册表（task → stage → pool → model → provider）
skills/            系统 Skill 包目录（热加载）
tests/             单元测试（默认不访问外部服务）
```

宿主项目的公共 prompt 片段目录（`PROMPTS_ROOT`，默认 `./prompts`）是可选的：
Skill manifest 的 `prompts.includes` 以它为解析根；目录不存在时 includes 会显式报错。

## Agent

内置两个示例 Agent（`drugpaper/agent/runner.py`）：

- `assistant`：渐进式 Skill 披露——`echo` / `now` 始终可用，每轮 prompt 注入有界能力目录
  （按触发词预选），Skill 需通过 `load_capability` 激活后才能调用（最多 6 个，空闲 4 轮自动卸载）。
- `collaborator`：固定工具集，只开放会话协作读写工具，不参与渐进式披露。
- `viewer`：视觉查看 Agent，路由到 `vision` 任务（多模态模型），固定开放 `load_image`。

新增 Agent 时实现一个 `AgentDefinition`，声明系统提示、工具名、预算、模型任务和输出 Schema（默认 `AgentAnswer`）；
`progressive_disclosure=True` 开启渐进式披露（此时 Skill 不再静态开放），`include_skills=True` 则静态开放全部可见 Skill。
`AgentRunner` 负责装配 `AgentRuntime`、工具集、Tracer、Checkpointer 和可选的 `SessionResultSink`。

### 图像输入

图像只以 `blob_ref`（BlobStore 内容引用）在 checkpoint 和消息里传递，发请求前由运行时通过 `ImageResolver` 解析为字节，网关不访问存储。两种进入上下文的方式：

```python
# 1. 图像是任务输入：首轮直接带图（一次模型调用）
runner.run("viewer", [TextPart(text="描述这张图"), ImagePart(blob_ref=REF, mime="image/jpeg")])
# HTTP：POST /api/v1/agents/viewer/runs  {"input": "...", "image_blob_refs": ["<sha256>"]}

# 2. Agent 运行中按需加载：模型调用 load_image(blob_ref)，运行时在工具结果后追加带图像的 user 消息
```

Agent 要看图必须路由到 `modalities` 含 `image` 的模型（`models.yaml`）；`blob_ref` 解析失败转为显式模型调用失败，不会静默丢图。

## Skill

一个 Skill 包至少包含：

```text
skills/my_skill/
  manifest.yaml
  SKILL.md
  schemas/input.json
  schemas/output.json
  prompts/main.md          # prompt 型
  scripts/main.py          # python 型
  tests/cases/*.json       # 必需：至少一个注册回放用例
  references/*.md          # 可选：L3 资源
```

`manifest.yaml` 的关键字段：

```yaml
name: my_skill
version: 1.0.0
kind: python              # prompt | python
entry: scripts/main.py:run
input_schema: schemas/input.json
output_schema: schemas/output.json
produces: {artifact_type: my_result}
tools: []
model_tasks: {main: default}
disclosure:
  audiences: [chat, agent]
  invocation: tool_call
  triggers: {keywords: [my_skill]}
```

系统启动时扫描 `drugpaper/skills/builtin/`（内置）和 `SKILLS_ROOT`（默认 `./skills`），校验、快照、测试并激活。改动文件会触发热加载；多个 API 进程可通过 Redis 广播变更。

当前示例包括 `text_echo`（纯 JSON 回显）、`tool_echo`（调用框架 Tool）和 `pdf_pages`（从 BlobStore 读取 PDF，渲染指定页为 JPEG，或将 1–4 页拼成最多 2×2 缩略图，输出图片写回 BlobStore）。

Skill 在 `manifest.tools` 中声明的框架 Tool 会通过受白名单约束的 `ctx.tools.call()` 调用；
未声明、未注册或执行失败的 Tool 不会被静默忽略。删除或禁用 Skill 后，其动态 Tool 也会从注册表移除。

### 内置 Tool

| Tool | 说明 | 开放方式 |
|---|---|---|
| `echo` / `now` | 验证工具调用闭环的最小工具 | `assistant` 始终可用 |
| `search_shared_objects` / `inspect_shared_object` / `read_shared_events` / `publish_shared_object` | 会话协作读写，见下文 | `collaborator` 固定开放 |
| `load_image` | 把 BlobStore 中的图像（按 `blob_ref`）加入下一轮上下文；返回元数据，图像由运行时作为 user 消息附件注入 | `viewer` 固定开放 |
| `mineru_parse` | 把 BlobStore 中的 PDF 提交给远程文档解析服务（MinerU 兼容三步协议），产物全部写回 BlobStore，返回 `path → blob_ref` 索引。不解释产物内容，版面语义由调用它的 Skill 处理 | 可选；需配置 `MINERU_URL`，否则不注册 |

`mineru_parse` 输入 `{pdf_blob_ref, filename?, timeout_s?}`，输出 `{task_id, doc_out, source, files: [{path, blob_ref, bytes, content_type, local_path?}], local_dir?, warnings?}`；
`files[].path` 相对于 `doc_out`（如 `images/xxx.jpg`），原样保留服务端返回值；`local_path` / `local_dir` 是目录视图里的定位（MinIO 为 `s3://bucket/key`，本地为文件路径）。
提交被拒、远端任务失败、轮询超时、结果格式错误、base64 损坏、路径非法都会显式返回 `ok=false`；目录视图写入失败只记入 `warnings`，不影响 Tool 成功。

### 上传文件

```bash
curl -s -X POST http://127.0.0.1:8000/api/v1/blobs --data-binary @paper.pdf
# → {"blob_ref": "<sha256>", "bytes": 123456, "content_type": "application/pdf", "url": "/api/v1/blobs/<sha256>"}
```

内容按 SHA-256 寻址，重复上传返回同一个 `blob_ref`。允许 PDF、常见图片和 JSON；类型按字节嗅探，不信任请求头。

### 存储：MinIO（推荐）或本地

配置 `S3_ENDPOINT_URL` 即启用 S3 兼容对象存储（MinIO），BlobStore 与目录视图都走它；未配置时回落到本地 `BLOB_ROOT` / `DOCUMENTS_ROOT`。两种实现的 bucket / 目录布局一致：

```text
{bucket}/
  blobs/{user_id}/{ref}                         ← 内容寻址的权威数据，扁平
  documents/{user_id}/{pdf_sha256[:16]}/        ← 解析产物目录视图，key 带 / 形成层级
    <论文名>_layout.json
    <论文名>_content_list.json
    images/*.jpg  merged_images/*.jpg  debug_*/
    index.json                                 ← 每次解析一条记录：path → blob_ref → 定位
```

对象存储没有真正的目录，控制台（MinIO Console，默认 `http://127.0.0.1:19001`）按 `/` 分割显示为树。`blobs/` 是给框架用的，`documents/` 是给人看的；目录视图可随时删除重建，不是权威数据源。所有调用方只依赖 `BlobStore` 协议，切换存储不改上层代码。

回放用例可通过 `tool_results` 提供 Tool 桩；二进制输入可放在 `tests/fixtures/`，在用例中用
`"$fixture:<相对路径>"` 引用，回放时按 SHA-256 装入内存 BlobStore。`pdf_pages` 即使用这一方式
提供确定性 PDF fixture。

## 文档

前端上传 PDF 并跟踪解析状态。解析是异步的：触发后立即返回，前端轮询直到 `parsed` / `failed`。

```bash
# 上传（multipart 字段名 file）；同一用户重复上传相同内容返回已有记录（created=false）
curl -X POST http://127.0.0.1:8000/api/v1/documents -F "file=@paper.pdf;type=application/pdf"
# → {"id": "doc_…", "status": "uploaded", "sha256": "…", "bytes": …, "created": true}

# 触发解析（后台执行，调 mineru_parse）；正在解析中返回 409
curl -X POST http://127.0.0.1:8000/api/v1/documents/doc_…/parse      # → 202 {"status": "parsing"}

# 轮询状态；parsed 时附带 parse_result（path → blob_ref 索引）
curl http://127.0.0.1:8000/api/v1/documents/doc_…

# 列表
curl "http://127.0.0.1:8000/api/v1/documents?limit=50&offset=0"
```

状态流转：`uploaded → parsing → parsed | failed`。`failed` 时 `parse_error` 给出原因，可重新触发；
`parsed` 后也可重新触发（覆盖结果）。所有查询按 `user_id` 隔离。文档记录在 `documents` 表
（迁移 `0002_documents`），PDF 本体在 BlobStore（`sha256` 即 `blob_ref`），产物在 `parse_result.files`。

解析在进程内后台任务中执行；进程重启后处于 `parsing` 的记录需重新触发（幂等）。只接受 PDF（按字节嗅探），上限 200 MB。

## 会话协作

`/api/v1/agent-sessions` 提供单会话内的共享工作记忆：

- `agent_sessions` / `agent_tasks`：大任务与子任务；任务创建时冻结输出 Schema 和 hash。运行失败会通过 `fail_task` 显式标记任务为 `failed` 并广播 `task_failed` 事件；失败后可重启（attempt 递增）并最终完成。
- `session_objects`：不可变、已校验的权威 JSON；修正通过 `supersedes_id` 建新版本。
- `session_events` / `session_cursors`：只携带描述卡和对象引用的发现流。持久游标只在完整读取时推进；带 `topics` 过滤的读取是临时查询，不会漏掉其他主题的公告。
- 目录卡不是证据；消费方必须调用 `inspect_shared_object` 读取原始 JSON。
- 同一任务相同最终 JSON 可幂等重放；不同结果显式冲突。

详见 `docs/interfaces/session-collaboration.md`。

## 多租户

当前 API **没有鉴权**，只应在本机或受信任内网运行。

- 所有表已有 `user_id`，所有查询已按 `user_id` 过滤。
- API 通过 `drugpaper/api/principal.py` 的 `UserIdDep` 统一取用户；当前固定返回 `default`。
- `Services.store_for(user_id)` 已按用户隔离 Blob 目录。
- 接入鉴权时替换 `get_user_id`，再按需要启用 PostgreSQL RLS。

## 开发

```bash
make test     # 单元测试，不访问外部服务
make test-int # PostgreSQL 集成测试，需要 TEST_DATABASE_URL
make lint     # ruff + mypy strict
make migrate  # 数据库迁移
```

```bash
uv run pytest tests -q
uv run pytest tests -q -m integration   # 需要 TEST_DATABASE_URL
uv run ruff check drugpaper tests
uv run mypy
```

测试使用假模型覆盖 ReAct 循环、工具调用、校验重试、结果落库和 API 闭环；真实模型测试需要 `.env` 中的 `LLM_*` 配置。

## 安全提示

- Skill 的 `kind: python` 目前**在进程内执行**；`sandbox` 字段是预留项，尚未实现隔离。不要加载不可信来源的 Skill。
- 工具输出、协作目录卡和 Skill 输入都应视为不可信数据；当前只在协作注入器中显式标注。
- API 没有鉴权，不要暴露到公网。
