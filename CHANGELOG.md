# Changelog

格式参考 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)。仅记录当前仓库仍然存在的实现；已经移除的历史业务模块不再保留在本文件中。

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
