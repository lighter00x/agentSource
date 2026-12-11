# JSON 工作文件：局部编辑与版本演进

> 第一阶段已实现，2026-12-10。适用于通用 JSON 工作数据，不预设流程图、SAR 或其他业务结构。
> 设计与事务说明见 [JSON Patch 设计](design/json-patch-tool.md)。

## 1. 当前能力

- 宿主初始化一个逻辑文件，绑定用户、协作会话、唯一逻辑键、单个写入任务和冻结的可编辑路径。
- Agent 使用 JSON Patch 增删改局部内容，不重新生成完整 JSON。
- 每次成功提交同时保留完整 JSON 快照、补丁记录和版本元数据；没有自动清理或删除接口。
- 同一会话其他 Agent 可按需读取最新提交结果或指定历史版本。
- 文件版本号/hash 防止覆盖旧版本；请求 ID 防止重试重复追加数据。
- 失败补丁不提交，旧版本不受影响；宿主可重新初始化为新版本，并保留全部旧版本。
- 已接入 `json_editor` Agent、ToolRegistry 和 HTTP API。普通聊天/探索 Agent 不自动获得写权限。

JSON 字节通过现有 BlobStore 保存：配置 S3 时落 MinIO，否则落本地 BlobStore。数据库保存逻辑文件头、版本号、内容引用、写入任务和修改记录。不是让 MinIO 直接执行字段级 PATCH；工具生成新 JSON 后保存完整对象。

**内容相同可复用同一个 Blob，版本记录仍独立保留。** 例如重新初始化后的内容与 V1 相同，仍会生成新的版本记录，但无需重复上传相同字节。

## 2. 使用前准备

```bash
.venv/bin/drugpaper db upgrade
```

迁移 `0006_json_files` 新增 `json_files` / `json_file_versions` 两表。现有消息、文献解析数据和协作对象不改。已有后端需重新加载；SQLite 新库的 create_all 路径也包含这两表。

必须先有显式协作 `session_id` 和写入 `task_id`，可通过 `/api/v1/agent-sessions` 及其 tasks API 创建。它们不同于前端聊天 `conversation_id`，当前不会自动替前端每张图分配任务。

当前 API 身份仍为默认用户，无公网鉴权。API 中的 `writer_task_id` 是受信任宿主声明，不能当作认证凭据；Agent 工具使用 Runtime 的 `ToolContext.task_id`，模型不能在参数中冒充其他写入者。

## 3. 初始化文件：宿主操作

```http
POST /api/v1/agent-sessions/{session_id}/json-files
```

```json
{
  "logical_key": "image-001",
  "writer_task_id": "task_...",
  "editable_paths": ["/content"],
  "initial": {
    "identity": {
      "image_id": "image-001",
      "bbox": [0, 0, 100, 100]
    },
    "content": {
      "status": "pending",
      "items": []
    }
  }
}
```

这些字段仅是示例，工具不识别图像、bbox、status或items的业务含义。

也可以不传 `initial`，改传 `initial_blob_ref`（当前用户 BlobStore 中的已有 JSON）；两者必须且只能有一个。读取后严格校验并规范化保存，原 Blob 不修改。

规则：

- `(user_id, session_id, logical_key)` 唯一，同样初始化可幂等返回 V1；同逻辑键不同初始值、策略或写入任务返回409。
- `editable_paths` 由宿主声明，不由 Agent 工具选择。必须指向已存在的对象或数组，不允许根路径、重复或重叠路径。
- `/content` 表示只能修改其内部子路径，不能整体覆盖或删除 `/content`，更不能修改 `/identity`。
- 初始化返回 `file_id`、V1、`blob_ref`/hash、补丁审计引用和版本 ID。后续把 `file_id` 交给 Agent 即可。

## 4. Agent 工具

| 工具 | 用途 |
|---|---|
| `list_json_files` | 当前会话的文件目录、最新版本和写入任务；不自动加载全文 |
| `read_json` | 按JSON Pointer读取最新或指定历史版本；可分页；`part=patch`读取补丁记录 |
| `patch_json` | 基于已读版本/hash提交局部补丁，只有分配的writer task能写 |
| `list_json_versions` | 按版本倒序查看完整历史，使用 `before_version` 游标分页 |

所有工具要求 `ToolContext.session_id`；写工具还要求 `task_id` 等于文件当前写入任务。跨用户或会话查询返回未找到。只读工具不要求调用任务成为写入者。

### 读取最新内容

```json
{
  "file_id": "jfile_...",
  "pointer": "/content",
  "offset": 0,
  "limit": 10
}
```

响应有明确的 `version` 和内容 hash。小片段返回完整 `value`；大对象/数组返回有界目录条目、`value_omitted`、`has_more` 和 `next_offset`。超大单个字符串只返回类型/大小及快照引用，不把截断内容冒充完整值。

后续分页请固定第一次返回的 `version`。不指定版本表示本次读取开始时的最新提交快照，不代表会自动更新其他 Agent 已读入 Prompt 的旧资料。

### 局部提交

```json
{
  "file_id": "jfile_...",
  "request_id": "edit-node-001",
  "expected_version": 1,
  "expected_sha256": "<read_json 返回的 blob_ref>",
  "operations": [
    {"op": "test", "path": "/content/status", "value": "pending"},
    {"op": "replace", "path": "/content/status", "value": "partial"},
    {"op": "add", "path": "/content/items/-", "value": {"name": "A", "status": "pending"}}
  ]
}
```

支持 RFC 6902 的 add/remove/replace/move/copy/test；路径采用 RFC 6901，数组从0起始，`/-`为追加，`~0`表示`~`、`~1`表示`/`。

新增子对象/数组允许；已存在的对象或数组不能用 replace 或 add-overwrite 整块替换，需改内部字段。数组插入不会误判为覆盖原元素。删除内部子项允许，但受变更字节预算限制。move 的来源也必须在可写范围内；copy 可以复制本文件可读内容，不改变来源。

`expected_version` 和 `expected_sha256` 必填。相同 `request_id` 和相同请求重试只返回原提交结果，不再产生版本；同 ID 换参数返回409。即使已经有后续版本，重试回执中的 `version` 仍是原提交版本，需要最新内容时重新读取。

工具不会自动修复无效路径，也不会因父对象不存在而猜测创建它。`test` 布尔与数字严格区分，包含嵌套值。

## 5. HTTP 接口

统一前缀：`/api/v1/agent-sessions/{session_id}/json-files`。

| 方法和路径 | 参数/说明 |
|---|---|
| `POST /` | `CreateFile`；宿主初始化，返回201及V1回执 |
| `GET /` | `after`、`limit`，文件目录 |
| `GET /{file_id}` | `version`、`part=document/patch`、`pointer`、`offset`、`limit` |
| `GET /{file_id}/versions` | `before_version`、`limit`，历史元数据 |
| `POST /{file_id}/patch` | 与patch_json相同，但file_id放路由，另需宿主声明 `writer_task_id` |
| `POST /{file_id}/reset` | 宿主重新处理入口，恢复V1内容并分配写入任务，生成新版本 |

完整参数以 `/openapi.json` 为准。错误有 HTTP 状态和 `error.code`；工具则返回 `ok=false` 及错误码。

### 重新处理

```json
{
  "request_id": "restart-001",
  "expected_version": 3,
  "expected_sha256": "<当前版本hash>",
  "writer_task_id": "task_new_writer"
}
```

`reset` 还原初始化快照为 V4，不删除V1～V3，冻结的可编辑策略不变；可保留原task或交给同一会话中的新task。旧写入task转为只读。Agent工具不开放reset，防止模型把清空数据当作普通局部编辑。

这是文件层重新初始化，不代表已经实现调度器自动重启任务、运行恢复或图像重新解析。

## 6. Agent 运行入口

专用 `json_editor` 已有固定工具集。示例：

```http
POST /api/v1/agents/json_editor/runs
```

```json
{
  "input": "读取 jfile_...，把content.status改为partial，保留其他内容，并说明生成的版本。",
  "session_id": "sess_...",
  "task_id": "task_..."
}
```

任务需通过现有任务启动流程进入可运行状态，最终输出Schema需容纳该Agent的 `AgentAnswer`。工具调用由ToolRegistry统一处理。其他自定义Agent/Skill可显式声明同一组工具；当前 `doc_qa` 和 `explorer` 不自动开放它们。

## 7. 限制、失败与留存

可通过 Settings/环境变量调整：

| 配置 | 默认 |
|---|---|
| `JSON_FILE_MAX_BYTES` | 5 MiB，输入和结果 |
| `JSON_PATCH_MAX_BYTES` | 256 KiB，补丁审计记录 |
| `JSON_PATCH_MAX_OPERATIONS` | 128 |
| `JSON_FILE_MAX_DEPTH` | 64 |
| `JSON_PATCH_MAX_CHANGED_BYTES` | 256 KiB，累计新增/替换/删除/复制的值 |

源JSON拒绝重复键、非有限数、非法UTF-8及过深结构。每步应用后检查结果大小，防止copy扩大文档后越限；所有操作完成后再次确认保护范围不变。

| 错误码 | 含义 |
|---|---|
| `NOT_FOUND` / `SOURCE_NOT_FOUND` | 目标会话、文件、版本或快照不存在 |
| `SESSION_REQUIRED` / `TASK_REQUIRED` | Agent调用未绑定协作上下文 |
| `WRITER_DENIED` | 非分配写入任务 |
| `PATH_DENIED` | 越界或整块覆盖 |
| `TEST_FAILED` / `PATCH_FAILED` / `POINTER_NOT_FOUND` | 补丁失败，当前版本不变 |
| `VERSION_CONFLICT` / `IDEMPOTENCY_CONFLICT` | 基础版本过时，或请求ID换参数 |
| `LIMIT_EXCEEDED` / `INVALID_JSON` | 输入/结果不合法或超限 |
| `CORRUPT_SNAPSHOT` | 存储内容与引用hash不符，明确失败 |

完整JSON和补丁先保存到BlobStore，再用短SQL事务原子更新文件头并插入版本。没有在数据库事务中执行模型调用或长时间对象上传。

MinIO与数据库不是分布式事务。失败或CAS冲突可能留下未引用的Blob，但不会留下部分逻辑文件版本；目前不做清理。提交成功但回复丢失时，用同一request_id重试可找回原结果。直接删除MinIO对象或破坏数据库不在此保证范围内；来源文档删除会检查已存在JSON版本引用，避免删除其保留快照。

当前不包括：本地任意路径文件编辑、dry_run、业务Schema/Skill规则、第三方审查、自动任务调度、沙盒、版本清理策略和前端JSON编辑面板。
