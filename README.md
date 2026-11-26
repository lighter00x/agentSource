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
```

`run` 返回结构化 `AgentRunResult`：`answer`、`stop_reason`、步数/模型调用/工具调用计数、token 用量、warnings 与错误。运行记录写入 `runs` 表，事件同时写入 `runs/<run_id>.jsonl`。

## 目录

```text
drugpaper/
  agent/          AgentRuntime（LangGraph ReAct）、预算、校验器、Runner、检查点
  gateway/        ModelClient 协议、OpenAI 兼容客户端、任务路由、端点限流
  tools/          Tool 协议、注册表、内置 echo/now
  skills/         Skill manifest/加载/测试/执行/注册/热加载
  capabilities/   能力索引、分层预测、动态 Toolset、元工具、prompt 预算
  collaboration/  会话内多 Agent：任务、不可变 JSON 对象、公告流、游标
  persistence/    SQLAlchemy 模型、Artifact 仓储、Alembic 迁移
  api/            FastAPI：Agent 运行、Skill 目录、会话协作、Blob
  tracing/        JSONL / 控制台 / 数据库 Tracer
  storage/        本地内容寻址 BlobStore
  domain/         通用 ID、Artifact、Work Unit
config/models.yaml 模型注册表（task → stage → pool → model → provider）
prompts/common/    可复用 prompt 片段
skills/            系统 Skill 包目录（热加载）
tests/             单元测试（默认不访问外部服务）
```

## Agent

内置两个示例 Agent（`drugpaper/agent/runner.py`）：

- `assistant`：可调用 `echo` / `now`、所有可见 Skill 和会话协作工具。
- `collaborator`：只开放会话协作读写工具。

新增 Agent 时实现一个 `AgentDefinition`，声明系统提示、工具名、预算、模型任务和输出 Schema（默认 `AgentAnswer`）。`AgentRunner` 负责装配 `AgentRuntime`、工具集、Tracer、Checkpointer 和可选的 `SessionResultSink`。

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
  tests/cases/*.json       # 可选：注册时回放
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

## 会话协作

`/api/v1/agent-sessions` 提供单会话内的共享工作记忆：

- `agent_sessions` / `agent_tasks`：大任务与子任务；任务创建时冻结输出 Schema 和 hash。
- `session_objects`：不可变、已校验的权威 JSON；修正通过 `supersedes_id` 建新版本。
- `session_events` / `session_cursors`：只携带描述卡和对象引用的发现流。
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
