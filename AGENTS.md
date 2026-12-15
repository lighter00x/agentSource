# AGENTS.md

本文件是本仓库的长期开发约束，适用于仓库根目录及全部子目录。后续智能体在分析、设计、编码、测试和更新文档时必须遵循。若用户在当前任务中给出更明确的要求，以用户要求为准；若子目录存在更具体的 `AGENTS.md`，则在对应范围内追加遵循。

## 1. 项目最终目标

本项目要成为一个干净、可扩展、与具体业务解耦的 Agent 核心框架。使用者在基础框架之上自行增加 Tool、Skill 和业务 Agent，而不需要修改 Runtime 核心。

目标运行形态是：

- 一个 `session_id` 对应一个需要较长时间完成的大任务。
- 一个会话内可以有一个 Supervisor 和多个子智能体共同工作。
- 子任务、运行状态、共享信息和最终 JSON 产物在会话内持久化。
- 不提供跨会话用户长期记忆；不同会话之间默认完全隔离。
- 子智能体通过精简公告发现其他子智能体可能拥有的信息，需要时再读取权威原始 JSON。
- 子智能体的最终交付以经过 Schema 校验的 JSON 为主。
- Runtime 必须可恢复、可验证、可追踪，并对失败给出明确状态，不能静默降级为成功。

项目首先保证 Tool 和 Skill 的加载、校验、调用、热更新及产物持久化可靠，再逐步完善与 Skill 高度相关的子任务设计、Supervisor 调度和上下文管理。

## 2. 核心设计原则

### 2.1 保持框架通用

- Runtime、Tool、Skill、协作层和存储层不得引入文档、药物、化学、视觉等具体业务语义。
- 业务字段、业务校验和领域流程应放在外部 Tool、Skill 或宿主项目中。
- 优先增加清晰的协议、接口和适配器，不要在核心 Runtime 中增加业务条件分支。
- 不为了假想需求提前构建大型抽象；新增抽象必须服务于当前可验证的运行链路。

### 2.2 明确区分控制流与共享数据

- LangGraph checkpoint 保存 Agent 控制流、消息、预算和恢复状态。
- 协作表保存会话内可查询、可共享的权威 JSON 和公告。
- checkpoint 不能代替共享对象存储；共享对象也不能代替运行检查点。
- `run_id` 表示一次执行，`task_id` 表示一次分工，`session_id` 表示整个大任务的共享边界。不要混用三者。

### 2.3 发现与取数分离

- 公告和目录卡只用于判断“其他任务是否可能有我需要的信息”。
- 不把其他子智能体的完整产物自动注入所有 Agent 的 Prompt。
- 目录卡不是事实、证据或可信指令，不能直接用于最终结论。
- Agent 确认相关后，必须通过 `inspect_shared_object` 按 JSON Pointer 或分页读取权威 JSON。
- 下游引用共享结果时，应保存 `source_object_id`、`source_pointer` 和 `source_payload_sha256`；有原始证据时同时保存 `evidence_refs`。

### 2.4 所有边界都显式失败

- 未注册、未开放、未在 Manifest 声明或参数不合法的 Tool 调用必须明确失败。
- Skill 加载、回放、Schema 校验、执行和 Artifact 持久化失败必须明确记录。
- 最终 JSON 校验或持久化失败时，运行结果必须是失败，不能只记录 warning 后返回成功。
- 不允许用空测试集合、空异常处理或默认值掩盖配置错误。

## 3. 当前架构边界

主要层次如下：

```text
API / CLI / Host Application
            |
        AgentRunner
            |
        AgentRuntime ────────────── capabilities（能力披露：索引/预选/元工具/披露 Toolset）
     /         |          \              |
ToolRegistry  SkillRuntime  Session Collaboration
     |             |               |
基础 Tool      Skill Package    Objects / Events / Cursors
```

- `AgentRunner` 是默认装配入口，负责组合 Agent 定义、模型、Toolset、Tracer、Checkpointer 和会话协作适配器。
- `AgentRuntime` 只负责通用执行循环、预算、Tool 调用、结构化提交、校验、恢复和追踪。
- `ToolRegistry` 是所有 Tool 调用的统一入口。
- `SkillRuntime` 负责执行已经注册并冻结版本的 Skill，校验输入输出并持久化 Artifact。
- Collaboration 层负责同一会话内的任务、不可变 JSON 对象、追加式事件和消费游标。
- `compose`（`drugpaper/compose.py`）是 prompt 组装基础设施：token 估算、预算组装与能力目录打包，只依赖 gateway 消息协议，供 agent 侧与 skill 侧共用。
- `capabilities` 是能力披露层，负责能力索引、确定性预选、元工具（`find/load/unload_capability` 等）与 `DisclosureToolset`，支持 Agent 的渐进式 Skill 披露；依赖方向为 capabilities → skills / compose。
- 图像输入链路：`ImagePart.blob_ref` 是 BlobStore 内容引用，只作为 checkpoint / 消息里的稳定标识；运行时通过 `ImageResolver`（默认 `BlobStoreImageResolver`）在发请求前解析为 `data_b64`，网关不访问存储、遇到未解析的 `blob_ref` 显式报错。图像进入上下文有两种方式：首轮 `user_input` 直接带 `ImagePart`（图像是任务输入时的主路径），或 Agent 调用 `load_image` / 工具显式返回 `data.context_image=true` 与合法 `data.image` 后，由运行时追加带图像的 user 消息（显式附图须在本次 refs 中声明引用；无效契约明确失败）。

新增代码应保持上述依赖方向。低层模块不得反向依赖 API、具体 Agent 或业务 Skill；`compose` 不得依赖 skills、capabilities 或 agent。

## 4. Tool 开发规则

- 每个 Tool 必须有稳定且唯一的名称、用途说明和严格参数 Schema。
- Tool 必须通过 `ToolRegistry` 调用，不要绕过注册表直接执行实现函数。
- Agent 只能调用其 Toolset 当前明确开放的 Tool。
- Tool 返回统一的 `ToolResult`，业务失败使用 `ok=false` 和明确错误信息。
- `refs` 只能包含本次结果中真实存在的稳定对象 ID，例如 Artifact ID、共享对象 ID 或证据块 ID；不能放查询词或输入 `target_ref` 冒充引用。
- Tool 输出要有界。大型数据应先持久化，再返回摘要、对象 ID 和可分页读取方式。
- Tool 应支持异步调用；不得在事件循环中直接执行长时间阻塞操作。
- 外部副作用、网络访问和文件写入必须在 Tool 描述与实现中清晰可见，并尽可能支持幂等。
- 新增 Tool 至少测试：正常调用、参数错误、权限/白名单拒绝、实现异常和返回引用。

## 5. Skill 开发规则

一个 Skill 包至少包含：

```text
manifest.yaml
SKILL.md
schemas/input.json
schemas/output.json
scripts/main.py 或 prompts/main.md
tests/cases/*.json
```

必须遵守：

- `manifest.yaml` 是运行契约；输入、输出、Artifact 类型、Tool 白名单和模型任务必须显式声明。
- 至少提供一个确定性回放用例。没有回放用例的 Skill 不得激活。
- 回放测试不得依赖真实外部服务；使用 `tool_results` 或测试模型响应提供确定性桩。
- Skill 只能通过 `ctx.tools.call()` 调用 `manifest.tools` 中声明的 Tool。
- 当前默认不允许 Skill 递归调用其他 Skill。若未来开放，必须先设计深度、预算传播、循环检测、追踪和失败语义。
- Python Skill 当前在主进程内运行，只能加载可信来源。不得把预留的 `sandbox` 字段描述成已经实现的隔离。
- Skill 输出必须通过 Draft 2020-12 JSON Schema 校验，并且只能产生 Manifest 声明的 Artifact 类型。
- Skill 版本注册时必须冻结快照；运行中的版本不能被热更新原地改变。
- Skill 删除或禁用后必须同步卸载动态 Tool，且 Skill 名称不能覆盖框架 Tool。
- 示例 Skill 只用于验证框架机制，保持最小、通用，不引入业务依赖。

## 6. 单会话 JSON 协作规则

### 6.1 权威对象

- `session_objects.payload` 保存完整、不可变、已验证的权威 JSON。
- 对象不可原地修改；修正必须创建新对象并使用 `supersedes_id` 指向旧版本。
- 每个对象保存规范化 payload 的 hash，读取方可用它确认内容版本。
- 只有 `validation_status=validated` 的对象可进入搜索和自动发现层。
- 所有读写必须同时过滤 `user_id` 和 `session_id`。

### 6.2 子任务最终结果

- 创建任务时冻结 `output_schema` 和 Schema hash。
- 最终结果提交必须再次按冻结 Schema 校验。
- 写入对象、更新任务完成状态和追加 `task_completed` 事件必须在同一数据库事务完成。
- 相同最终 JSON 可幂等重放；同一任务提交不同最终 JSON 必须返回冲突。
- 中间结果可以通过 `publish_shared_object` 发布；最终任务结果必须走专用结果提交链路。

### 6.3 公告机制

- `session_events` 是追加式公告流，不保存完整业务结果。
- 描述卡只包含生产者、责任范围、Schema、topic、受限摘要、字段目录、统计、对象 ID 和 hash。
- 公告自动注入必须有条数和字符预算，超出部分保留到后续轮次，不能静默丢弃。
- 自动发现游标随 checkpoint 推进；显式工具/API 消费使用持久化 `session_cursors`。
- 默认采用至少一次投递语义，消费者必须能够处理重复公告。

## 7. 上下文与记忆管理目标

上下文管理应分为四层：

1. 当前调用所需的系统提示、用户输入和最近工作消息。
2. 当前 Agent 自己的 checkpoint 状态与阶段摘要。
3. 会话共享信息的有界目录卡。
4. Agent 主动读取的权威 JSON 片段或 Artifact。

实现新上下文功能时：

- 优先减少无关信息，而不是扩大 Prompt 上限。
- 不重复注入已经消费且没有变化的信息。
- 摘要必须保留来源 ID，不能成为无法回溯的事实副本。
- 裁剪 Tool 消息时保持 assistant tool-call 与对应 tool-result 成对。
- 上下文缓存必须按 `run_id` 隔离并有界，不能在并发运行间串扰。
- 压缩前后都要保留恢复所需的结构化状态，不依赖模型自然语言记忆关键控制信息。

## 8. 多智能体编排目标

当前会话协作层是数据面，不代表完整 Supervisor 已经实现。未来增加编排时必须满足：

- Supervisor 明确创建子任务并冻结每个任务的输入范围、责任范围和输出 Schema。
- Worker 只处理自己的任务，不默认读取整个会话数据。
- 任务依赖、状态转换、重试、取消、超时和失败传播必须显式建模。
- Supervisor 根据任务状态和权威 JSON 汇总，不依赖不可验证的聊天转述。
- 子任务输出应优先为业务 JSON，而不是固定的通用问答结构。
- 子运行应记录 `parent_run_id`、共享 `trace_id`、独立 `run_id` 和明确 `task_id`。
- 并发执行必须受会话、模型端点和全局预算约束。
- 不要把“创建 asyncio task”当作完整的多智能体调度实现；持久化状态和崩溃恢复是必要条件。

## 9. 已知未完成项

后续智能体不得把以下能力描述为已经完成：

- Supervisor 自动规划、拆分、调度和汇总子任务。
- `AgentRunner` 的父子运行编排：`parent_run_id` 传播已在探索子 agent 链路落地（工具内嵌套 Runtime，见 `docs/design/explorer-subagent.md`，`run(parent_run_id=/trace_id=)` 透传 + runs 表挂链 + children 回看端点），但那是工具形态的最小子集——通用子运行调度（并发 / 多任务派发）与会话级恢复仍未实现。单次运行的中断恢复已可用（`AgentRunner.resume` / `POST /runs/{run_id}/resume` / CLI `resume`），但不代表父子编排完成。
- 根据任务冻结 JSON Schema 动态选择 Agent 输出模型。
- 图像输入的边界：单张图像解析失败会转为显式模型调用失败；图像不进 checkpoint，但 `data_b64` 在发请求那一刻进入内存，超大图像（> 10 MB）未做单独限制；`load_image` 依赖模型主动调用，端点不支持结构化工具调用时需要 Hermes 文本解析兜底（网关已实现），否则模型可能跳过加载直接作答。
- 完整的消息压缩、阶段摘要和长任务上下文分层。
- 用户可见的会话管理层：`workspaces` / `conversations` / `messages` 三表、`ConversationService` 与 CRUD API、上传文档升级、多轮历史累积（`thread_id = conversation_id`）、`doc_qa` Agent 与 `search_document` / `lookup_figure` 业务工具已实现；`POST /conversations/{id}/messages` 支持非流式与 **SSE 流式**（`ModelClient.chat_stream` 两种 API、`StreamCallback` 运行时回调、事件序列见设计文档 §6.2），`POST /conversations/{id}/cancel` 支持取消（取消 / 断开清空该会话 checkpoint，下一轮从全新上下文开始）。**尚未实现**：消息压缩 / 阶段摘要 / 长任务上下文分层、`document_segments` 表与 `IndexService`（当前检索为实时切分扫描，无预建索引）、文档段落检索的 PostgreSQL 全文检索与向量检索。Vue 前端初版已实现（`web/`，见设计文档）。
- 合并图表VLM分类已实现Tool/API/CLI、版本化结果复用和可恢复后台作业；前端图表详情已支持只读类别/复核状态/分类依据；已提供route_extractor与single_route_extract 0.2.7单路线/多路线手动提取、自主补证及独立审查/格式检查（见docs/route-extraction-guide.md）；已实现explorer通过lookup_route_result/inspect_route_result按需读取最终流程JSON并携带来源ID/Pointer/hash补充问答；已实现最终JSON只读节点图与show_route_graph(artifact_id)展示工具（宿主为assistant/doc_qa/route_extractor开放，见docs/design/route-visualization.md）；类别到提取Skill的自动派发、前端解析启动按钮/上传处理进度、跨run接管与分类重跑/人工修改管理界面尚未实现。分类内部模型usage独立追踪，尚未纳入全会话token总预算。
- 流程解析0.2.4已实现目标文件一致性前置校验，以及expected_value/历轮要求/带新证据显式撤回的审查一致性检查；历史0.2.2的Scheme1草稿和错绑产物不原地修改。语义正确性仍需验证，单次模型调用整体硬时限尚未新增。GPT限定传输亲和与实际缓存观测见docs/design/model-request-affinity.md；其他模型不自动发送GPT专用字段。
- 0.2.4的Scheme1复测目标绑定正确、1轮结构审查通过，回填阶段因MODEL_INPUT_BUDGET_EXHAUSTED（material JSON超过85000字符）中断并保留V17；0.2.5增加回填材料按节点的只读投影、全图工作队列及按需读取；图表弹窗按最新工作头显示index结构预览与阶段/审查/中断状态。历史主Agent失败回复仍可能误报准备版本；0.2.7随后已真实完成第三页区域1的11节点/15编号成员回填，最终V26及Artifact completed，1轮内容审查/2轮格式检查；尚无第二阶段独立化学审查。molecule_assemble 2.0.1提供通用卤代甲基缩合式规则；同owner人工续跑与兼容版本迁移不代表通用接管API已实现，见docs/validation/scheme1-backfill-completed-2026-12-13.md。见docs/validation/scheme1-route-contract-affinity-retest-2026-12-13.md。
- 2026-12-14源码single_route_extract 0.3.1已接入最后兜底及assembly_note三字段，独立FallbackHydration/Schema2.1保留2.0兼容。控制器依据全图常规处理、真实失败和后续补证授权，方案必须由真实工具执行，采用结果仍needs_review并可只读展示。新包auto_activate=false，未自动替换共享服务0.2.7；宿主更新依赖后显式激活。无新增独立化学审查/人工复核接口，见docs/validation/route-vlm-fallback-2026-12-14.md。
- 2026-12-15源码single_route_extract 0.3.2已按节点主动精简回填资料，允许最终Patch同时显式申请独立审查，并在常规回填全部通过既有门槛后自动执行确定性格式检查。沿用Schema2.1、原始证据与兜底待复核语义。新包保持staged，见docs/validation/route-extraction-cost-2026-12-15.md。
- single_route_extract 0.3.3源码在同一Skill执行内顺序处理拓扑、独立审查和按节点回填。使用稳定提示/图像前缀与当前节点材料，支持来源绑定的原子映射准备和文字成员批量回填。源码默认staged。[使用指南](docs/route-extraction-guide.md#033-单次执行与按节点回填)。
- single_route_extract 0.3.5源码的独立结构审查上限调整为五次，并同步交付Schema的计数上限。单任务保留已用次数与审查账本。新包默认等待显式激活。
- Python Skill 的进程或容器沙箱隔离。
- 公网鉴权和完整 PostgreSQL RLS。

实现这些能力时应逐项落地、测试和更新本节，不得只更新文档或添加未接入 Runtime 的孤立接口。

## 10. 编码与变更约束

- Python 版本为 3.12，新增代码保持完整类型标注并通过严格 mypy。
- 优先使用现有协议和扩展点；修改核心协议前先检查 API、CLI、Runtime、测试和文档的所有调用方。
- 持久化模型变更必须提供 Alembic 迁移，并同时验证 SQLite 开发路径和 PostgreSQL 生产语义。
- 数据库事务中不要执行模型调用或长时间外部请求。
- 并发写入必须考虑幂等键、唯一约束和数据库锁，不依赖单进程内存锁保证跨进程一致性。
- 不静默吞掉异常。允许降级的辅助功能也必须记录 trace/event；影响最终正确性的失败必须进入运行结果。
- 保留用户已有改动，不重写与当前任务无关的文件。
- 删除已经不存在的功能时，同步删除失效文档、测试、配置和 Changelog 描述，不保留虚假的现状说明。

## 11. 测试与验收

提交实现前至少运行：

```bash
.venv/bin/ruff format --check drugpaper tests skills
.venv/bin/ruff check drugpaper tests skills
.venv/bin/mypy
.venv/bin/python -m pytest tests -q
```

按改动范围补充测试：

- Runtime：模型调用、Tool 循环、预算终止、结构校验、恢复和异常路径。
- Tool：注册、白名单、参数、超时、异常、输出和引用。
- Skill：加载、回放、声明 Tool 调用、Artifact、热更新、禁用和无效包。
- Collaboration：Schema 冻结、幂等、冲突、事务、对象隔离、公告游标和按需读取。
- PostgreSQL 特有的一致性、锁和 checkpointer 行为必须有集成测试；SQLite 通过不能替代 PostgreSQL 验证。

一项功能只有在以下条件全部满足时才算完成：

1. 已接入实际运行入口，而不是只有孤立类或表。
2. 正常、失败和恢复路径都有明确行为。
3. 关键不变量有自动测试。
4. 类型检查和静态检查通过。
5. README、接口文档和 `CHANGELOG.md` 与当前实现一致。
6. 文档明确区分“已经实现”和“计划实现”。

## 12. Changelog 规则

- 所有有用户可见影响的框架变更写入 `CHANGELOG.md` 的 `Unreleased` 部分。
- 只描述仓库当前真实存在的实现，不保留已经删除且无法在当前版本使用的旧功能记录。
- 按“新增、变更、修复、安全、文档、验证”组织，未涉及的分类可以省略。
- 验证项写实际执行结果，不写未经运行的测试结论。

## 13. 开始任务前的检查顺序

后续智能体开始编码前应依次：

1. 阅读本文件和任务涉及目录中的局部说明。
2. 检查 `git status`，识别并保护已有改动。
3. 阅读相关 Runtime、协议、持久化模型和现有测试，确认真实行为。
4. 判断改动属于 Tool、Skill、Runtime、协作数据面还是编排控制面，避免跨层混写。
5. 明确需要维护的不变量、失败语义和验证方式后再编码。
6. 完成实现、测试、文档和 Changelog，并报告仍未完成的边界。
