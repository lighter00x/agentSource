# 分子流水线（检测→裁剪→识别→持久化→上下文注入）— 后端规划

> 状态：**已实现**（2026-12-02，§1–§7 全量；实现裁定与差异见 §10 补记）。P2 项（§8 进度推送 SSE / 结果 blob 化）保留未做。
> 配套阅读：`web/docs/MOLECULAR-PLAN.md`（前端规划，已实现）、`docs/design/pdf-viewer-backend.md`（查看器后端，分子叠加复用其数据模式）、`AGENTS.md`（开发约束）、`docs/design/explorer-subagent.md`（子 Agent 自主探索设计：本流水线的 context_note 是探索的输入锚点，规划中）。

## 1. 背景与目标

前期 MinerU 解析面向**医药论文**——图表大多包含分子结构。解析完成后，需要一条**自动后处理流水线**：

```text
MinerU 解析成功（parsed）
  → 自动触发分子流水线（后台，与解析同模式）：
     遍历 merged_images/ 全部图表图（合并后保留的全部图表；不单独送 table_body）
      ├ ① detect_molecules（YOLO）    → 每图 N 个分子 bbox（conf 0.95 量级）
      ├ ② crop_image_regions（本地）   → 分子子图写回 BlobStore（内容寻址）
      └ ③ recognize_molecules（MolParser）→ 每分子 esmi / smi / markush
  → 树状 JSON 持久化（document → figures → molecules）
  → 前端可视化叠加 + 点击展示 + 添加上下文时附分子摘要
```

**已验证的链路事实**（`scripts/mol_pipeline_demo.py`，2026-12-02 真实服务端到端）：Figure 1（`merged_images/1495ea…jpg`，673×320）→ 检出 2 分子（conf 0.95/0.93）→ 裁剪 2 子图（254×205、328×167）→ 识别 SMILES 与论文真值一致（LY3154207 / ASP4345，结构细节含手性、CF₃、噁唑烷酮全对）。三工具（`tools/mol_detect.py` / `tools/crop.py` / `tools/mol_recognize.py`）协议适配均已实现并通过测试；本规划是**编排与持久化层**，不改动三个工具本身。

**后端职责**：
1. 流水线编排（触发、状态机、逐图处理、失败继续、分批）
2. 树状 JSON 契约与持久化
3. 查询/重跑 API
4. `context_note` 消息协议（分子摘要注入模型上下文，展示保持原文）

## 2. 已确认的需求决策（2026-12-02）

| 决策点 | 结论 |
|---|---|
| 触发时机 | 解析完自动执行；手动重跑入口兜底（存量文档走它） |
| 送检范围 | **仅 `merged_images/` 全部图表**（合并后保留的全部图表；`table_body` 的 `images/` 图不送） |
| 持久化 | `documents` 表新增 JSON 列（模式与 `parse_result` 一致，迁移 `0004_molecular`） |
| index 编号 | 单图内按 bbox 顺序从 0 开始；全局定位 = (figure, index) |
| 单分子状态 | 每个分子带状态记录（`recognized` / `detect_only` / `failed`） |
| 上下文注入 | `context_note` 新字段：前端生成摘要文本，后端并入 `user_input`；`messages` 表与前端气泡保持用户原文 |
| 摘要格式 | "图中红色方框，编号为0的分子，smiles为C[C@H]1…，编号为1的分子，smiles为CN(Cc1nc2cc…" |

## 3. 数据事实与约束（2026-12-02 实测）

| 事实 | 数据 |
|---|---|
| 服务端点 | YOLO `10.154.24.41:8015`（`YOLO_URL`/`YOLO_API_KEY` 已有 Settings）；MolParser `10.154.24.43:8003`（`.env` 的 `MOLPARSER_BASE_URL`；Settings 侧 `MOLPARSER_URL`，**需统一命名，见任务 2**） |
| 图表来源 | `parse_result.files[]` 中 `path.startswith("merged_images/")` 且 `content_type` 为 `image/*`（样例 17 张，与 `layout.json` 块的 `merged_img_path` 同一集合） |
| 坐标对齐 | 检测跑的图 = 前端弹窗显示的图（`merged_img_path` 优先，已实现）→ bbox 像素坐标与前端展示天然同源，叠加零换算 |
| 批量限制 | `recognize_molecules` 输入 ≤16 blob_refs；单图检测出 >16 分子需分批识别 |
| 工具直调模式 | 流水线内部直接构建工具实例调 `.run(ctx, input)`（demo 已验证）；不经过 ToolRegistry.invoke——流水线是宿主后台编排，不是模型发起的调用，无需白名单机制 |
| 幂等性 | 子图/图像均内容寻址（BlobStore），重跑天然幂等；`molecular_result` 整体覆盖写 |

## 4. 树状 JSON 契约（核心数据契约）

`documents.molecular_result` 列存储（GET 端点原样返回其 `result` 字段）：

```json
{
  "version": 1,
  "generated_at": "2026-12-02T20:16:00+00:00",
  "figure_count": 17,
  "molecule_count": 4,
  "figures": [
    {
      "index": 0,
      "img_path": "merged_images/1495ea870aa….jpg",
      "blob_ref": "…64hex…（该图本身）",
      "width": 673,
      "height": 320,
      "status": "processed",
      "molecule_count": 2,
      "error": null,
      "molecules": [
        {
          "index": 0,
          "bbox": [4.27, 4.13, 257.70, 208.77],
          "confidence": 0.95,
          "status": "recognized",
          "error": null,
          "crop_blob_ref": "…64hex…（裁剪子图）",
          "smi": "C[C@H]1c2cccc(CCC(C)(C)O)…",
          "esmi": "C[C@H]1c2cccc…<sep>…",
          "markush": false,
          "sru": false,
          "groups": ""
        },
        {
          "index": 1,
          "bbox": [345.4, 22.6, 672.3, 188.6],
          "confidence": 0.93,
          "status": "detect_only",
          "error": "识别失败：HTTP 500: gpu oom",
          "crop_blob_ref": "…",
          "smi": null, "esmi": null, "markush": null, "sru": null, "groups": null
        }
      ]
    },
    {
      "index": 3,
      "img_path": "merged_images/0f7b7b4c2….jpg",
      "status": "processed",
      "molecule_count": 0,
      "molecules": []
    }
  ]
}
```

**字段语义：**

| 字段 | 说明 |
|---|---|
| `figures[].index` | 流水线处理序号（按 `path` 排序稳定遍历）；`img_path` 是反查 key |
| `figures[].status` | `processed`（跑完，含 0 分子的空记录——**空记录是显式结果**，区分"未处理"）/ `failed`（该图检测即失败，`error` 记原因，`molecules=[]`） |
| `molecules[].index` | 单图内按 bbox 顺序从 0（用户确认） |
| `molecules[].bbox` | 检测服务返回的 `bbox_xyxy` 原值（像素，左上原点，对检测图） |
| `molecules[].status` | `recognized`（完整识别，有 smi/esmi）/ `detect_only`（检测到但识别失败，有 bbox+crop，无 smi）/ `failed`（裁剪失败，仅 bbox） |
| `molecules[].smi/esmi/…` | 失败时为 `null`（不省略键），成功时来自识别结果 |
| 顶层统计 | `figure_count` / `molecule_count`（`recognized` + `detect_only` 计入，`failed` 也计入总数） |

**不变量**：`figures[]` 覆盖 `merged_images/` 的**全部**图表（一张不漏；失败的也带 `status=failed` 占位）；`molecules[].index` 在图内连续不重排。

## 5. 持久化与状态机

### 5.1 `documents` 表新增列（Alembic `0004_molecular`）

| 列 | 类型 | 语义 |
|---|---|---|
| `molecular_status` | str，默认 `"none"` | `none` / `running` / `done` / `failed` |
| `molecular_result` | JSON，可空 | §4 树 |
| `molecular_error` | str，可空 | 整体失败原因（如服务不可达导致全部图失败） |
| `molecular_started_at` / `molecular_finished_at` | datetime，可空 | 对齐 `parse_started_at` / `parsed_at` 模式 |

模式与 `parse_result` / `index_status`（预留列）完全一致：SQLite 开发路径 + PostgreSQL 生产语义都要跑迁移验证（AGENTS.md §10）。

### 5.2 状态机

```text
none ──(触发)──→ running ──→ done（≥1 图 processed，含全部空记录）
                     └────→ failed（全部图 failed / 编排异常）
触发条件：
  a) MinerU 解析成功（_finish 自动）
  b) POST /documents/{id}/molecules/rerun（手动，含存量文档）
重置条件：
  - start_parse 重新解析时：molecular_* 全部重置（旧结果作废），解析成功后自动重跑
  - rerun 触发时：清旧结果重入 running
跳过条件：
  - YOLO_URL 或 MOLPARSER_URL 未配置 → 保持 none（不报错；与"可选外部服务"语义一致）
```

**失败语义**（AGENTS.md §2.4）：分子流水线失败**不回滚**文档 `status=parsed`（解析与分子处理独立）；单图失败记录后**继续处理其余图**；单分子识别失败落 `detect_only` 不中断同图其余分子；整体 `failed` 时已处理的部分结果仍落库（`molecular_result` 保留，`molecular_error` 记整体原因）。

### 5.3 进程内运行互斥

与 `DocumentService._running` 同模式：`MolecularService` 持 `_running: set[str]`（document_id）防同文档并发触发；`Services.aclose()` 等待后台任务收尾。不做跨进程协调（与解析现状一致，单进程部署）。

## 6. 流水线服务设计（`documents/molecular.py`）

```text
class MolecularService:
    __init__(db, blobs_for, settings)          # 工具实例在触发时按配置构建
    + async run_pipeline(document_id, *, user_id)          # 编排主体（后台任务内执行）
    + async trigger(document_id, *, user_id) -> DocumentRow  # 状态检查+置 running+spawn（409 互斥在这）
    + async result(document_id, *, user_id) -> dict          # 查询（状态+树+进度）
    + _running: set[str] / _tasks: set[asyncio.Task]

run_pipeline 流程（每文档一次后台任务）：
  1. 取 parse_result.files[] → merged_images/ 图表列表（path 排序稳定序）
  2. 置 running（started_at）
  3. 逐图（顺序处理，服务端自身攒批，客户端不并发）：
     a. detect_molecules(figure.blob_ref)
        - ok=false → figure.status=failed + error，continue
        - detection_count=0 → 空记录（figure.status=processed, molecules=[]）
     b. crop_image_regions(source, regions=[bbox…] labels=[f"mol-{i}"])
        - 整体 ok=false → 全部分子 status=failed + error，continue
     c. recognize_molecules(crop_refs 分批 ≤16, rec_only=true)
        - 分批聚合结果按 crop 顺序对位映射回分子
        - 单分子缺结果 / esmi 链空 → 该分子 detect_only + error
     d. 图完成即**增量落库**（running 期间每图一事务写 molecular_result 局部）→ 前端轮询可见进度
  4. 全部完成 → done（finished_at、顶层统计重算）
  5. 任何编排级异常（网络不可达等）→ failed + molecular_error（已处理的图结果保留）

ToolContext：run_id=new_id("molpipe")、scope_id=document_id、user_id 透传
工具实例：触发时构建（YOLO_URL / MOLPARSER_URL 任一为空 → 不构建、置 none 跳过）
```

**挂接点**（`documents/service.py`）：

- `_finish` 成功分支（`status=parsed` 落库后）→ 追加 `await molecular.trigger(...)`；`DocumentService` 构造注入 `MolecularService`（或在 `Services` 层组合，避免 service 间循环依赖——采用后者：`Services` 持有两者，`_finish` 回调注入）
- `start_parse`：重置 `molecular_*` 五列为初始值（旧结果作废）

## 7. API 契约

### `GET /api/v1/documents/{document_id}/molecules`

```json
{
  "document_id": "doc_01J…",
  "molecular_status": "done",
  "molecular_error": null,
  "progress": {"figures_done": 17, "figures_total": 17},
  "result": { "…§4 树…" }
}
```

| 状态 | code | 条件 |
|---|---|---|
| 404 | `NOT_FOUND` | 文档不存在 / 跨用户 |
| 409 | `NOT_PARSED` | `status != "parsed"`（分子依赖解析产物） |

`molecular_status=none`（服务未配置）→ 200，`result=null`；`running` → 200，`result` 为已完成的局部树 + `progress`（前端轮询用）；`done`/`failed` → 200 全量。

### `POST /api/v1/documents/{document_document}/molecules/rerun`

- 语义对齐 `POST /documents/{id}/parse`：触发 → 202 `{"molecular_status": "running"}`；已在 running → 409 `ALREADY_RUNNING`；未 parsed → 409 `NOT_PARSED`；服务未配置 → 409 `MOLECULAR_SERVICES_UNCONFIGURED`（显式，不静默）
- 重跑覆盖旧 `molecular_result`（`blob` 内容寻址，无孤儿）

### `context_note` 协议（`POST /conversations/{id}/messages` 扩展）

```python
class SendMessageRequest(BaseModel):
    content: str = Field(min_length=1)
    image_blob_refs: list[str] = Field(default_factory=list, max_length=16)
    context_note: str | None = Field(default=None, max_length=8000)  # 新增
```

后端注入逻辑（SSE 与非流式两路径统一）：

```text
full_text = content + ("\n\n" + context_note if context_note else "")
带图：user_input = [TextPart(text=full_text), *ImagePart(…)]     # TextPart 换为 full_text
纯文本：user_input = full_text
begin_turn 落库 content = 原文（不含 context_note）              # 展示保持用户原文
checkpoint：user_input（含注入）进 LangGraph 历史                 # 多轮累积保留，辅助回答
```

`context_note` 文本由**前端生成**（它持有 molecules JSON）；后端只拼接不解释内容（框架层零语义，注入发生在 `api/conversations.py` 宿主层）。

## 8. 分步任务清单

| # | 任务 | 优先级 | 验收 |
|---|---|---|---|
| 1 | `persistence/models.py` DocumentRow 加 5 列 + Alembic `0004_molecular` | P0 | SQLite/PG 迁移双向验证；`drugpaper db upgrade` 幂等 |
| 2 | Settings 统一：`MOLPARSER_URL`/`MOLPARSER_TIMEOUT_S`（`.env` 现用 `MOLPARSER_BASE_URL` 名称需对齐，兼容读取） | P0 | mypy 通过；`.env` 两种命名均可读 |
| 3 | `documents/molecular.py` 流水线服务（§6 全量：状态机、逐图、增量落库、分批、失败继续、空记录） | P0 | 单元测试 §9 1–8 |
| 4 | `Services` 组合 + `_finish` 自动触发 + `start_parse` 重置 + `aclose` 等待 | P0 | 解析完成自动进 running；re-parse 重置重跑 |
| 5 | API 两端点（GET + rerun） | P0 | OpenAPI 正确；错误语义 §7 表 |
| 6 | `context_note` 协议（请求模型 + 两路径注入） | P0 | 测试 §9 9–11 |
| 7 | 全量门禁 + 文档同步（§10） | P0 | ruff/mypy/pytest 全绿 |
| 8 | （可选）进度推送 SSE / 分子结果 blob 化 | P2 | 需要时立项 |

依赖：1 → 2 → 3 → 4 → 5；6 独立可并行（只动 conversations.py）。

## 9. 测试计划（`tests/unit/test_molecular.py` + `test_conversations.py` 增例）

流水线（MockTransport 假 YOLO/MolParser + MemoryBlobStore，模式同 `test_mol_detect_tool.py`）：

1. **完整链路**：2 图（各 2 分子 / 0 分子）→ `done`；树结构逐字段断言（index 连续、bbox 原值、统计数、空图空记录占位）
2. **单图检测失败**：figure.status=failed + error，其余图正常，整体 done
3. **单分子识别失败**（服务返回该子图无结果 / esmi 链全空）：`detect_only` + error + crop_blob_ref 保留；同图其余分子正常
4. **裁剪失败**：分子 `failed`（仅 bbox）；图继续
5. **>16 分子分批**：17 分子 → 2 批识别调用，结果按序映射正确
6. **编排异常**（YOLO 全程不可达）：全部图 failed → 整体 `failed` + `molecular_error`；已完成图结果保留
7. **状态机与互斥**：running 中再 trigger → 409；rerun 覆盖旧结果；start_parse 重置五列；解析成功自动触发（假解析夹具端到端）
8. **服务未配置**：YOLO/MolParser 任一空 → 状态保持 `none`，不报错，不 spawn
9. **API**：GET 各状态响应（none/running 局部树+进度/done/failed）；未 parsed 409；rerun 202/409/409；跨用户 404；错误体格式一致

context_note（`test_conversations.py` 增例，假模型）：

10. 带 `context_note` 发消息 → 假模型收到的 `user_input` 文本 = `content + "\n\n" + context_note`；带图时 TextPart 为拼接文本 + ImagePart 原样；**messages 表落库 content = 原文**（不含注入）
11. 不带 `context_note` 行为与现状完全一致（回归）；超长（>8000）→ 422
12. 多轮累积：第二轮 checkpoint 历史含第一轮注入文本（thread_id 复用断言）

**手动 E2E**（真实服务，样例文档 `add53facc553df30`）：`POST /rerun` → 轮询 GET 至 done（17 图）→ Figure 1 的 molecules[0].smi = LY3154207、molecules[1].smi = ASP4345（与 demo 已验证真值一致）→ 带图 + context_note 提问"对比图中两个分子的骨架差异"，模型回答引用两个 SMILES。

## 10. 文档与 Changelog 更新点（已执行）

- `CHANGELOG.md` Unreleased：分子流水线（自动触发/树状 JSON/新列/两 API/context_note）+ 验证结果 ✅
- `docs/code-map.md`：§3 架构图 documents 域、§7 `documents/` 表补 `molecular.py`、§9 端点表补两路由、§13 表清单补迁移 0004 ✅
- `README.md`：分子链路章节（自动流水线、JSON 结构、context_note 用法）✅
- 本文档状态头改「已实现」，P2 项保留标注 ✅

### 实现裁定与差异补记（2026-12-02 实现时确定）

1. **0 图（无 `merged_images/` 图表）→ `done` 空树**，非 `failed`——空是显式结果（与 §4"空记录是显式结果"一致）。
2. **`molecules[].index` = 图内 `enumerate(detections)` 显式重编号**，不透传服务端 `index` 字段（样例一致但契约上服务端值不可依赖）。
3. **recognize 批内"缺 `input_index` 条目"与"整批 ok=false"两种路径都落 `detect_only`**——工具校验只保证 ok=true 时每条非空，服务端漏图必须显式建模（error 文本区分两种来源）。
4. **`to_dict` 增加 `molecular_status` / `molecular_error`**——前端 `pollDocument` 轮询 `GET /documents/{id}` 的驱动字段（前端规划 §1"轮询 document 详情已够用"依赖此项）。
5. **`DocumentService.delete()` 补分子产物 blob 清理**：refs 与 shared 两处遍历 `molecular_result` 树的 `molecules[].crop_blob_ref`（裁剪子图随文档删除清理，共享保护不变）——规划未覆盖，实现时发现的孤儿 blob 隐患。
6. **Settings 双命名兼容是现行 bug 修复**：`.env` 的 `MOLPARSER_BASE_URL` 旧名此前从未被读入（`recognize_molecules` 从未注册）；`.env` 亦无 `YOLO_URL`（只有 yolo 服务自身部署变量 `YOLO_BASE_URL`）——两处配置补齐后才真正满足自动触发条件。
7. **流水线写库守卫**：所有写入前校验 `molecular_status == running`，期间发生重新解析（`start_parse` 重置为 `none`）则本任务写入全部跳过（旧结果作废，rerun 兜底）——防解析/分子两个后台任务交错写库的竞态。
8. **测试夹具注意**：带 `validation_alias` 的 Settings 字段 init 时必须用 alias 名传参（字段名被忽略）；MockTransport 假服务的 ref 反查按"multipart 文件字节 sha256"（内容寻址一致），无需预注册裁剪子图。
9. **裁剪子图写入目录视图**（2026-12-03 增补）：`_write_figure_view` 把每图子图写 `documents/{user}/{sha16}/molecules/{图名}_mol{N}.jpg` + `index.json` 追加 `kind=molecular` 账本；终态另写 `molecules/result.json` 快照（与 GET /molecules 响应同构、orjson 缩进，本地调试用）；均非权威（失败只记 warning）；删除文档整目录清理。**边界**：重跑后分子数变少时旧视图文件残留（非权威无害，权威以树为准）。
