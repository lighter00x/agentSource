# 会话内多 Agent JSON 协作

## 边界

该能力只提供单个 `session_id` 内的持久化工作记忆，不形成跨会话用户记忆。

- `run_id` 表示一次 Agent 执行；一个会话可包含一个 supervisor run 和多个 child run。
- `task_id` 表示会话内的一次具体分工，也是 Worker 的公告消费身份。
- `session_id` 是共享对象、事件和访问控制的强制过滤条件。
- LangGraph checkpoint 负责恢复控制流；协作表负责保存可查询的业务 JSON，二者不能互相替代。

## 数据模型

| 表 | 用途 |
|---|---|
| `agent_sessions` | 一个大任务的共享边界、目标和配置 |
| `agent_tasks` | 子任务、冻结的输出 Schema、执行状态和最终对象引用 |
| `session_objects` | 不可变、已校验的权威 JSON；修正通过 `supersedes_id` 建新版本 |
| `session_events` | 追加式公告流，只保存描述卡和对象引用 |
| `session_cursors` | 工具/API 消费公告时的持久化已读位置 |

自动注入模型上下文的公告游标存放在 `AgentState.shared_event_cursor`，与 LangGraph checkpoint
原子推进。数据库 cursor 服务于显式的 `read_shared_events` 工具和 API 消费者。

## 发现与取数分离

`SharedObjectDescriptor` 只包含：

- 生产任务、Agent 和责任范围；
- Schema 名称、版本和 hash；
- 受限的摘要与 topic；
- JSON Pointer 字段目录；
- 数组/对象数量统计；
- `object_id` 与 `payload_sha256`。

描述卡不能作为事实或证据。Agent 判断可能相关后，必须调用 `inspect_shared_object`，按 JSON
Pointer 或分页读取 `session_objects.payload`。下游产物引用其他 Agent 结果时，应记录：

```json
{
  "source_object_id": "sobj_...",
  "source_pointer": "/data/measurements/17",
  "source_payload_sha256": "...",
  "evidence_refs": ["p012.table03.r07.c04"]
}
```

## 最终结果提交

每个任务创建时冻结 `output_schema` 和 `output_schema_hash`。`SessionResultSink` 将
`AgentRuntime` 已通过结构和业务校验的最终答案交给 `submit_task_result`：

1. 使用 Draft 2020-12 JSON Schema 再校验；
2. 规范化 JSON 并计算 payload hash；
3. 写入不可变 `session_objects`；
4. 更新 `agent_tasks.result_object_id` 和状态；
5. 追加带描述卡的 `task_completed` 事件。

步骤 3–5 位于同一数据库事务。相同最终 JSON 可安全重放；同一任务提交不同最终 JSON 返回冲突。
只有 `validation_status=validated` 的对象会被搜索和注入发现层。

## Runtime 装配

推荐通过 `AgentRunner` 装配；它会在传入 `session_id` + `task_id` 时自动挂载
`SessionResultSink` 与 `SessionDiscoveryInjector`：

```python
runner = await services.runner()
result = await runner.run(
    "assistant",
    user_input,
    session_id=session_id,
    task_id=task_id,
    scope_id=scope_id,
)
```

需要自定义 Agent 时，也可以直接装配 `AgentRuntime`：

```python
collaboration = services.collaboration()
runtime = AgentRuntime(
    config=config,
    model=model,
    registry=registry,
    tracer=tracer,
    checkpointer=checkpointer,
    result_sink=SessionResultSink(collaboration, schema_name="task_result"),
    context_injector=SessionDiscoveryInjector(collaboration),
)
```

传给 Worker 的 `ToolContext` 必须包含：

```python
ToolContext(
    run_id=child_run_id,
    session_id=session_id,
    task_id=task_id,
    trace_id=root_trace_id,
    parent_run_id=supervisor_run_id,
    scope_id=scope_id,  # 可选的外部作用域
)
```

共享 `bootstrap` 会把下列工具注册到框架工具表；具体 Agent 仍需通过 toolset/disclosure
显式开放。独立装配 Runtime 时，也可直接注册 `collaboration_tools(collaboration)`：

- `search_shared_objects`
- `inspect_shared_object`
- `read_shared_events`
- `publish_shared_object`（仅中间对象；最终结果禁止从此入口提交）

## 一致性与可见性

- 同一会话的已验证最终 JSON 默认可发现和读取；完整 JSON 不自动进入 prompt。
- 运行轨迹、模型内部推理、未验证结果和未发布草稿不共享。
- 对象不可原地修改；新对象可以 `supersedes_id` 指向被纠正对象。
- 自动发现公告随 checkpoint 至少投递一次；崩溃发生在节点提交前时会重放。
- 自动注入只投影有界目录卡（默认最多 20 条、8,000 字符）；超出的公告留待下一轮，不会静默跳过。
- PostgreSQL 提交最终结果时锁定任务行；SQLite 用于本地和测试，依赖单进程写入。
- 所有查询同时过滤 `user_id` 与 `session_id`，避免对象跨会话泄漏。

## HTTP API

接口挂载在 `/api/v1/agent-sessions`：

- `POST /agent-sessions`
- `POST /agent-sessions/{session_id}/tasks`
- `POST /agent-sessions/{session_id}/tasks/{task_id}/start`
- `POST /agent-sessions/{session_id}/tasks/{task_id}/result`
- `GET /agent-sessions/{session_id}/objects`
- `GET /agent-sessions/{session_id}/objects/{object_id}`
- `GET /agent-sessions/{session_id}/events`

当前 API 延续项目现状，不提供公网鉴权，只应部署在可信网络。
