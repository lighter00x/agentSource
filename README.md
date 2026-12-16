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

默认Agent包括`assistant`（渐进式Skill披露）、`collaborator`（会话协作）、`viewer`（看图）、`doc_qa`（文档问答）及`json_editor`（工作JSON）；宿主另注入`explorer`（探索）和`figure_classifier`（合并图表分类）。
单路线解析在回填前以带来源的分子index占位，结构审查通过后由宿主按冻结目录读取已存SMILES/eSMILES；模型不生成或手抄已有结构，通式完整成员只取真实拼接结果。前端解析按钮尚未实现。
独立分子拼接能力已实现为 `molecule_assemble` 2.0 Skill：首次启动前执行 `uv sync --extra molecule-assembly`，支持带证据的结构操作计划、位置映射、复合基团/模板片段、环内原子替换和有界枚举；可经单路线解析的宿主工具调用，上传时不会自动详细解析。见[使用指南](docs/molecule-assembly-guide.md)。

单路线图解析已接入 `route_extractor` Agent 与 `single_route_extract` Skill：自主补证/局部修订、证据与当前值绑定的结构审查、逐项答复和重复送审拦截、原子映射辅助、独立格式检查与真实worker结果自动回填。最终JSON在节点内部回填SMILES，通式展开成员直接包含complete_smiles，内部工作索引保留用于恢复与追溯。使用前执行数据库迁移；默认不自动详细解析。入口、Schema及恢复边界见[解析指南](docs/route-extraction-guide.md)。

图表详情已支持最终解析JSON驱动的流程节点图：自由拖拽、平移/缩放、展开查看，悬浮显示分子信息并选择通式成员。箭头方向及条件按结果JSON展示，布局仅保存在当前浏览器，不修改解析结果。只读接口不会启动解析；前端解析启动按钮和统一处理进度仍待接入。

Agent可用`show_route_graph(artifact_id)`取得固定产物的`/graphs/routes/{artifact_id}`链接；普通助手、文档助手与route_extractor由宿主开放该能力。独立页面与图表详情共用最终JSON渲染器，支持明确标记的历史版本，不生成网页代码或按论文图号特判。见[可视化能力设计](docs/design/route-visualization.md)。
会话 API（`/api/v1/conversations`）支持多轮对话（thread_id=会话 ID 的 checkpoint 累积）、SSE 流式发送（`Accept: text/event-stream`）、取消与级联删除；任务 API（`/api/v1/workspaces`）
支持普通会话上传 PDF 升级为一任务多会话。

启动前端（开发）：

```bash
cd web && npm install && BACKEND_URL=http://127.0.0.1:8000 npm run dev
```

局域网其他机器访问：后端与前端都要监听全部网卡（默认仅 localhost），`/api` 由前端代理转发，
局域网客户端无需感知后端地址。

```bash
# 后端（8000 被占时换空闲端口）
drugpaper serve --host 0.0.0.0 --port 18090
# 前端（dev:lan = vite --host 0.0.0.0；5173 被占时加 -- --port 5174）
cd web && BACKEND_URL=http://127.0.0.1:18090 npm run dev:lan
# 构建后预览同样支持：npm run build && BACKEND_URL=... npm run preview:lan
```

其他机器浏览器访问 `http://<本机IP>:5174`（本机 IP 用 `hostname -I` 查，取物理网卡地址）。
**注意**：当前无鉴权（`user_id` 固定 `default`），局域网暴露即全员可读写同一数据，仅适合可信内网。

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
  tools/          Tool 协议、注册表、内置 echo/now、可选的 mineru_parse / detect_molecules / recognize_molecules（远程文档解析 / 分子检测 / 分子识别）、crop_image_regions（图像裁剪）
  skills/         Skill manifest/加载/测试/执行/注册/热加载
  compose.py      Prompt 组装基础设施：token 估算、预算组装、能力目录打包
  capabilities/   能力索引、确定性预选、元工具、渐进式披露 Toolset
  collaboration/  会话内多 Agent：任务、不可变 JSON 对象、公告流、游标
  persistence/    SQLAlchemy 模型、Artifact 仓储、Alembic 迁移
  api/            FastAPI：Agent 运行、Skill 目录、会话协作、Blob、文档、会话/任务 CRUD、SSE
  conversations/  用户可见的会话管理层：任务（workspace）/ 会话 / 消息持久化、升级、取消
  documents/      PDF 上传登记、按内容去重、后台解析与状态跟踪
  tracing/        JSONL / 控制台 / 数据库 Tracer
  storage/        内容寻址 BlobStore（S3/MinIO 或本地文件系统）与文档目录视图
  domain/         通用 ID、Artifact、Work Unit
config/models.yaml 模型注册表（task → stage → pool → model → provider）
skills/            系统 Skill 包目录（热加载）
web/               Vue 3 + Vite + Pinia 前端（会话/任务侧边栏、SSE 消息流、Agent 回答 Markdown 渲染、上传升级）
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

### 创建 Skill

`skills/skill_creator/` 使用 Codex skill-creator 的编写原则，生成符合本项目加载协议的技能包。
官方原包完整保留在 `upstream/`，来源提交与文件 hash 见 `upstream.json`；
项目说明在 `SKILL.md` 与 `references/`，包含需求拆解、实现选型、执行契约、失败分支和回放验收。

后端启动扫描后，通用 `assistant` 可先 `load_capability(name="skill_creator")` 再调用；
自定义 Agent 须通过自己的 Toolset 开放该 Skill。例如：

```json
{
  "target_ref": "draft_demo",
  "inputs": {
    "name": "title_writer",
    "kind": "prompt",
    "request": "根据输入文本生成标题，明确空文本的处理方式，提供正常与边界输入的确定性回放"
  }
}
```

`name` 遵循项目下划线命名。`kind` 可指定 prompt/python，省略时由生成模型按任务选择。
修改时通过 `existing_files: [{"path": "manifest.yaml", "content": "..."}, ...]` 提供完整现有包；
通过 `available_tools`（默认空）和 `available_model_tasks`（默认 `["default"]`）约束可用能力。
工具参数和返回结构须在请求或已有资料中说明，不能只给名字让模型猜测。

生成模型会实际收到完整官方指导、本项目 SKILL.md、框架契约、质量标准，
以及按 kind 选择的 Prompt/Python 编写资料；省略 kind 时两种实现资料都提供。
生成包保留 `manifest.yaml`、`SKILL.md`、输入输出 Schema、声明入口及确定性回放文件。
详细规则通过 references 组织，运行时判断所需的内容必须进入生成包的实际 prompt 或 Python 入口；
框架不会自动把生成包的全部 SKILL.md 正文与参考资料注入其模型。

一次 `default` 模型调用后，对结果执行框架加载校验、Python 语法检查、Schema 本地引用检查、
回放输入与工具声明检查，以及 prompt 模型桩和 expect 的一致性检查。
返回 `skill_package_draft` Artifact，包含 `name`、完整 `files`、`content_hash`、
`validation_status=static_validated`、`replay_status=pending`，状态为 `needs_review`。
输出最多 40 个文本文件、合计 200KB。

生成器不执行生成代码或渲染其 Jinja 模板；静态检查不能证明语义质量或行为正确。
将可信代码审查后的文件保存到 `SKILLS_ROOT/<name>/`，注册流程会冻结快照、执行回放并决定是否激活，
随后 Agent 才能通过现有能力披露或 Toolset 调用。Python 当前仍在主进程运行。

Skill 在 `manifest.tools` 中声明的框架 Tool 会通过受白名单约束的 `ctx.tools.call()` 调用；
未声明、未注册或执行失败的 Tool 不会被静默忽略。删除或禁用 Skill 后，其动态 Tool 也会从注册表移除。

### 内置 Tool

| Tool | 说明 | 开放方式 |
|---|---|---|
| `echo` / `now` | 验证工具调用闭环的最小工具 | `assistant` 始终可用 |
| `search_shared_objects` / `inspect_shared_object` / `read_shared_events` / `publish_shared_object` | 会话协作读写，见下文 | `collaborator` 固定开放 |
| `load_image` | 把 BlobStore 中的图像（按 `blob_ref`）加入下一轮上下文；返回元数据，图像由运行时作为 user 消息附件注入 | `viewer` 固定开放 |
| `mineru_parse` | 把 BlobStore 中的 PDF 提交给远程文档解析服务（MinerU 兼容三步协议），产物全部写回 BlobStore，返回 `path → blob_ref` 索引。不解释产物内容，版面语义由调用它的 Skill 处理 | 可选；需配置 `MINERU_URL`，否则不注册 |
| `detect_molecules` | 对一张图像（按 `blob_ref`）执行远程分子结构检测（YOLO 兼容单步 `POST /detect`），返回检测框：类别、置信度、像素坐标 `bbox_xyxy` 与归一化坐标 `bbox_xywh_normalized`。输入与 `lookup_figure` 的返回直接衔接（PDF 图表 → blob_ref → 检测框）；检测框是模型原始输出而非结论，结果不写入存储 | 可选；需配置 `YOLO_URL`，否则不注册 |
| `recognize_molecules` | 识别图像中的分子结构（MolParser 兼容单步 `POST /recognize`），每条结果含标准 SMILES（`smi`）、E-SMILES（`esmi`：`骨架<sep>Markush 标注`，含 R 基团变量，后续 Markush 替换与分子拼接的原料）、CXSMILES、`markush`/`sru` 标记与 `groups` 标注。输入为 `blob_ref` 列表（与 `detect_molecules` 衔接）；`rec_only=false` 先检测分子框再逐框识别（结果带 `bbox`/`confidence`）。识别结果由模型输出，非人工确认的事实，结果不写入存储 | 可选；需配置 `MOLPARSER_URL`，否则不注册 |
| `crop_image_regions` | 按像素坐标 bbox 列表把一张图像裁剪为多个子图（纯本地计算，PyMuPDF 实现），子图写回 BlobStore 并返回 blob_ref 列表——串起分子链路的中间一环：`detect_molecules` 检测框 → 本工具裁剪子图 → `recognize_molecules` 识别 | 始终注册（无外部服务依赖） |

`mineru_parse` 输入 `{pdf_blob_ref, filename?, timeout_s?}`，输出 `{task_id, doc_out, source, files: [{path, blob_ref, bytes, content_type, local_path?}], local_dir?, warnings?}`；
`files[].path` 相对于 `doc_out`（如 `images/xxx.jpg`），原样保留服务端返回值；`local_path` / `local_dir` 是目录视图里的定位（MinIO 为 `s3://bucket/key`，本地为文件路径）。
提交被拒、远端任务失败、轮询超时、结果格式错误、base64 损坏、路径非法都会显式返回 `ok=false`；目录视图写入失败只记入 `warnings`，不影响 Tool 成功。

`detect_molecules` 输入 `{blob_ref, conf?, iou?, imgsz?}`（`conf`/`iou` ∈ [0,1]、`imgsz` ∈ [32,4096]，省略用服务端默认），输出 `{source, width, height, detection_count, detections: [{index, class_id, class_name, confidence, bbox_xyxy, bbox_xywh_normalized}], notice}`——`bbox_xyxy` 为相对上传图像的像素坐标，归一化框与图像宽高对应。blob 缺失、非受支持图像类型（与 `load_image` 同白名单）、超过 10 MiB、服务端 4xx/5xx（401 鉴权 / 413 过大 / 429 队列满）、响应不是合法 JSON 或结构不合法均显式返回 `ok=false`；`refs` 为被检测图像的 `blob_ref`。服务配置了 `YOLO_API_KEY` 时需在 `.env` 填一致的密钥。

`recognize_molecules` 输入 `{blob_refs: [≤16], rec_only?}`（重复 `blob_ref` 去重后只上传一次），输出 `{source, result_count, results: [{source, input_index, page_index?, bbox?, confidence?, raw_caption, caption, smi, esmi, cxsmiles, markush, sru, groups}], esmiles, notice}`——`esmiles` 是按服务端一致回退链（`esmi` → `caption` → `raw_caption`）提取的 E-SMILES 列表；某条结果三字段全空则整次调用显式 `ok=false`（拿不到结构文本不静默丢条）。blob 缺失 / 非图像 / 超 10 MiB、服务 4xx/5xx（detail 透传）、响应非 JSON 或 `results` 为空 / 结构不合法均显式失败；`refs` 为实际上传的去重图像引用。`MOLPARSER_TIMEOUT_S` 需覆盖服务端攒批窗口 + GPU 推理（默认 60s）。

`crop_image_regions` 输入 `{blob_ref, regions: [{bbox: [x0,y0,x1,y1] 像素坐标, label?}] (≤32), format?}`——`bbox` 与 `detect_molecules` 的 `bbox_xyxy` 同一坐标系（对原图的像素框；`bbox_xywh_normalized` 需先乘宽高还原为像素）。输出 `{source, cropped_count, regions: [{index, bbox, width, height, blob_ref, content_type, label}]}`，子图编码为 JPEG（默认）或 PNG，`refs` 为子图 `blob_ref` 列表（可直接作为 `recognize_molecules` 输入）。越界 bbox 夹取到图像边界（交集）；逆序 / 夹取后小于 4×4 像素 / 解码失败 / 非 RGB（CMYK、带 alpha）转换失败均显式 `ok=false`；`regions` 内一条非法即整次失败（报 `regions[i]` 定位）。已写回的子图不受回滚影响（内容寻址、幂等重放）。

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
    molecules/{图名}_mol{N}.jpg                 ← 分子流水线裁剪子图（图名 = merged_images/ 文件名 stem）
    molecules/result.json                        ← 终态快照：整棵识别结果树（与 GET /molecules 同构，本地调试用）
    index.json                                 ← 追加式账本：每次解析一条 + 每图分子一条（kind=molecular）
```

对象存储没有真正的目录，控制台（MinIO Console，默认 `http://127.0.0.1:19001`）按 `/` 分割显示为树。`blobs/` 是给框架用的，`documents/` 是给人看的；目录视图可随时删除重建，不是权威数据源。所有调用方只依赖 `BlobStore` 协议，切换存储不改上层代码。

回放用例可通过 `tool_results` 提供 Tool 桩；二进制输入可放在 `tests/fixtures/`，在用例中用
`"$fixture:<相对路径>"` 引用，回放时按 SHA-256 装入内存 BlobStore。`pdf_pages` 即使用这一方式
提供确定性 PDF fixture。

## 文档

完整使用流程、主/子 Agent 分工、工具与 Skill 目录见 [Agent 工作流程与能力说明书](docs/agent-workflow-guide.md)。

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

## 分子流水线

文档解析成功后**自动触发**分子后处理流水线（需同时配置 `YOLO_URL` 与 `MOLPARSER_URL`，任一未配置则保持 `none` 不报错）：

```text
MinerU 解析成功（parsed）
  → 遍历 parse_result 中 merged_images/ 全部图表（按 path 排序）
     ├ detect_molecules（YOLO）     → 每图 N 个分子 bbox
     ├ crop_image_regions（本地）    → 分子子图写回 BlobStore（内容寻址）
     └ recognize_molecules（MolParser）→ 每分子 smi / esmi / markush（≤16 分批）
  → 树状 JSON 落 documents.molecular_result（每图一事务增量写入，轮询可见进度）
```

结果按文档聚合为树状 JSON（`GET /documents/{id}` 响应的 `molecular_status` / `molecular_error` 字段可轮询进度）：

```json
{
  "figure_count": 17, "molecule_count": 4,
  "figures": [
    { "index": 0, "img_path": "merged_images/….jpg", "blob_ref": "…",
      "status": "processed", "molecule_count": 2, "molecules": [
        { "index": 0, "bbox": [4.27, 4.13, 257.7, 208.77], "confidence": 0.95,
          "status": "recognized", "crop_blob_ref": "…", "smi": "C[C@H]1…", "esmi": "…" }
      ] }
  ]
}
```

- 状态机：`none → running → done | failed`（`molecular_status` 列，迁移 `0004_molecular`）；流水线失败**不回滚**文档 `parsed` 状态（解析与分子独立）。
- 失败语义全部显式：单图检测失败继续其余图；单分子识别失败落 `detect_only`（有 bbox+裁剪子图、无结构文本）；`figures[]` 覆盖全部图表一张不漏（失败占位、0 分子空记录也是显式结果）。
- API：`GET /api/v1/documents/{id}/molecules`（状态+树+`progress`）；`POST …/molecules/rerun`（202 手动重跑兜底，覆盖旧结果；running 中 409）。

### context_note：附加上下文注入

`POST /conversations/{id}/messages` 支持可选 `context_note`（≤8000 字符）：前端生成的附加上下文文本（如分子摘要 `"图中红色方框，编号为0的分子，smiles为CCO…"`），后端**只拼接不解释**——送模型的输入变为 `content + "\n\n" + context_note`（进多轮历史），`messages` 表与前端气泡保持用户原文：

```bash
curl -X POST http://127.0.0.1:8000/api/v1/conversations/conv_…/messages \
  -H 'content-type: application/json' \
  -d '{"content": "对比图中两个分子的骨架差异", "image_blob_refs": ["<图表 blob_ref>"],
       "context_note": "图中红色方框，编号为0的分子，smiles为C[C@H]1…，编号为1的分子，smiles为CN(Cc1…)"}'
```

## 探索子 Agent（自主检索补充）

分子追问默认可直接使用同图同版本的已有识别结果并简要注明来源。缺失结果或用户明确要求重做时，探索子 Agent 按需调用检测→裁剪→识别工具（远程服务须已配置）；有可用框或子图时只补缺失步骤。使用原图，按 bbox 对应原框号，新结果不会自动覆盖文档分子 JSON。用户要求不重做时继续遵守。

绑定文档的会话中，主 agent（`doc_qa`）判断**上下文不足以回答**时（例如 `context_note` 只带分子 SMILES 摘要，但合成路线在论文正文其他位置），调用 `explore_document` 工具派生独立的 explorer 子 agent 到论文原文自主检索，把结构化 findings 回填主上下文后综合作答：

```text
主 agent doc_qa（判断不足）
  → explore_document{query, anchor_page?, anchor_blob_ref?}   一次工具调用内：
      explorer 子 agent（独立 thread / 独立预算 8 步 / parent_run_id 挂主 run）
        ├ search_layout：layout.json 块级检索 → 页码定位（块引用 blk:{page}:{i}）
        ├ render_pages：origin.pdf 渲染整页 / 2×2 拼图 → 视觉探索
        ├ list_figures → lookup_figure → load_image：细看某页某张图
        └ detect/recognize（已配置时）：图无分子数据时自己补齐
  → ExploreFindings（Schema 校验：findings[ref+页码+摘录]/conclusion/gaps/confidence）
  → 主 agent 引用 findings 作答；过程 explore.* 实时推流
```

- **触发**：模型自主（query 须写明信息主题、涉及对象、期望形态）；同一 run 内同 `(query, 锚点)` 幂等缓存，不重复探索。
- **SSE**（`POST /conversations/{id}/messages` 流式）：`explore.start → explore.token（子 agent 思考增量）→ explore.tool.start/end → … → explore.end`，`explore_id` 区分一轮回复内的多次探索；非流式请求不发射事件（探索照常执行）。
- **回看**：`GET /api/v1/runs/{run_id}/children` 返回探索子运行树（步骤摘要 + findings 原文）。
- **生命周期**：探索是一次性运行——子 thread checkpoint 探索结束即删；runs 表记录 7 天后自动清理（每 24h 一轮），**结论不受影响**（最终回答与引用在 messages / blob 层）。
- **失败语义**：预算耗尽 / findings 校验失败 / 子 runtime 异常 → `ok=false` 明示原因，主 agent 如实说明信息不足并基于有限信息作答，不编造；分子服务未配置时相关需求落 `gaps`。
- **边界**：探索串行（并发多 query 属后续完整 Supervisor 编排）；普通会话（未绑定文档）不可探索；子 agent 工具集结构性不含 `explore_document`（无递归）。

详见 `docs/design/explorer-subagent.md`（设计与决策）、`docs/design/explorer-subagent-implementation.md`（实施细案）。

## JSON 局部编辑与版本文件

通过宿主API初始化会话内JSON文件，冻结可编辑路径和writer task；`json_editor` 使用 `read_json` / `patch_json` / `list_json_versions` / `list_json_files` 逐版本完善内容。每次成功提交保留完整快照及补丁，配置S3时落MinIO；支持历史读取、请求去重和版本冲突检查，不自动清理。初始化与重新处理由宿主API控制，不给探索Agent默认写权限。

已有库执行 `.venv/bin/drugpaper db upgrade` 应用 `0006_json_files` 后重新加载后端。使用示例与容量配置见 [JSON工作文件指南](docs/json-files-guide.md)，实现边界见 [设计](docs/design/json-patch-tool.md)。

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


探索子 Agent 支持追问任务交接：主 Agent 从相关会话历史提炼明确对象、背景来源、
待确认问题和完成标准，通过 `explore_document.task` 发送，不复制整段历史。
历史结论与引用仅作为待复核线索；子 Agent 仍需读取原文。旧 query-only 调用保持兼容。
协议和边界见 [探索子 Agent 设计](docs/design/explorer-subagent.md#追问任务交接2026-12-08-已实现)。


单页探索支持 layout 合并块框选与编号：`render_pages(single)` 生成带编号页图，
Agent 用 `inspect_layout_block` 选择区域，取得带分子 bbox 和框号的图表及严格匹配该图的分子参考。
编号统一为页内合并块号（显示从1开始），分子检测索引仅作为块内条目索引；图中框号为“块号:检测索引”，与每条参考的 annotation_label 对应。
前端版面视图、选图上下文及引用使用同一规则；无识别结果时仍发送图像定位信息。
详见 [页面区域探索](docs/design/layout-region-exploration.md)。前端纯函数契约检查：`cd web && npm run test:layout`。


选图后可直接问“分子框0和1分别是什么”，页码、区域和图像引用由选图上下文自动携带，无需手写 blk。
过程轨迹显示 Agent 实际查看的页面/分子标注图，点击图片可放大；点击来源位置可定位右侧文档区域。
更多图像同号且无法区分时才需说明是哪张已选图。inspect_layout_block 兼容内部引用，并支持模型使用界面1-based位置读取。

选块返回的分子标注图会自动进入下一轮模型上下文，过程卡片也显示同一图像；无需模型额外调用load_image才能看到分子框。

当前编号以layout的confirmed_index为准（缺失时使用原始para_blocks索引），区域从0开始，内部子块不另画框；分子框直接显示molecules[].index（0、1、2），不再拼区域前缀。更新后请刷新查看器重新选图。

聊天记录中的文档图表也显示已存分子bbox与0起始编号，点击图片可放大、点击框可查看结构；聊天区独立读取当前文档的分子结果，不需要先打开右侧查看器，刷新后仍可显示。


文本区域合并后的查看：点击自身文本为空的正文区域时，前端使用原稿 PDF 中该 bbox 的文字，匹配同页前序或前一页的已有完整段落。可靠且唯一匹配后显示完整合并文本和起始位置，复制同样使用完整文本；无法确认时明确提示。此过程不修改 layout.json 或编号；原稿缺少可提取文字、片段过短、候选歧义或超出相邻页范围时不会猜配。


文本块也可“添加到会话上下文”：选中文本后直接提问，主Agent参考完整段落回答，信息不足时可调用探索子Agent查阅原文。跨页合并段落同时保留点击位置和完整文本起始位置，重复选中同一段落会去重。文本附件在聊天中可展开，刷新后保留；最多16段、总计32000字符，超限明确提示，不截断。已有数据库需执行 `.venv/bin/drugpaper db upgrade` 应用 `0005_text_contexts` 后重新加载后端。


## 合并图表 VLM 分类

已支持对解析后的顶层合并图表分类，保存类别、视觉依据、复核状态与源版本；同图同图注同策略结果默认复用。三项Tool、API、宿主figure_classifier和CLI均可使用：

```bash
.venv/bin/drugpaper db upgrade
.venv/bin/drugpaper classify-figures DOCUMENT_ID --request-id classify-001
```

默认不自动分类；FIGURE_CLASSIFICATION_AUTO=true可在解析成功后自动提交。图片和图注送往已配置模型端点。支持独立作业、取消、历史保留与重启接续；点击前端图表详情可查看已保存类型、需复核状态和分类依据；暂无分类重跑/人工修改管理界面，后续类别驱动的提取Skill尚未实现。详见[使用说明](docs/figure-classification-guide.md)。

探索Agent可通过 `lookup_route_result` / `inspect_route_result` 按图表位置发现并按JSON Pointer分页读取已保存的单路线最终解析（节点、步骤、条件、成员及回填结构），不足再查全文；来源ID、路径、hash随findings返回。见[探索设计](docs/design/explorer-subagent.md)与[解析指南](docs/route-extraction-guide.md)。

已确认的构效关系表可在图表弹窗展开“解析结果”，阅读已导入的 OXR Markdown 初步预览。见 [SAR 表预览与导入](docs/figure-classification-guide.md#sar-表解析预览)。

流程图提取Skill 0.2.2支持单张图中的单路线或多路线（含独立子图/分支），保留真实分类与既有审查/回填协议。见[调用指南](docs/route-extraction-guide.md)。

表格和流程图产物按页码、区域和版本写入已配置的本地文档目录和 MinIO。已有结果可用 `export-figure-results` 补写。见 [图表结果文件](docs/route-extraction-guide.md#图表结果文件)。

流程解析0.2.4增加目标文件前置绑定与跨轮审查一致性约束，历史快照不覆盖。GPT模型按上下文携带稳定的会话头/缓存键并记录真实缓存指标，其他模型默认不发送，支持显式关闭。见[请求亲和说明](docs/design/model-request-affinity.md)。


单图单路线/多路线共用提取、审查和逐节点回填流程。图表弹窗支持按最新工作头显示index结构预览、审查及中断状态；最终Artifact展示链路保持严格校验。回填按当前节点组装模型材料，其他详情可通过JSON Pointer按需读取。


2026-12-13：single_route_extract 0.2.7统一结构/完成阶段的not_required成员策略；已编号系列仍须完整展开。相同动作/参数/错误连续三次明确停止。molecule_assemble 2.0.1增加满足单端口价态的通用卤代甲基缩合式规则，支持既有O/S前缀组合。第三页区域1已真实完成11节点及15编号成员回填，V26最终Artifact completed，格式检查通过，尚无第二阶段独立化学审查。[真实运行与最终JSON](docs/validation/scheme1-backfill-completed-2026-12-13.md)。


流程图知识兜底已接入源码single_route_extract 0.3.1 / Schema2.1：常规流程完成且真实失败后补证仍不能确定时，控制器才授权VLM方案；实际工具执行后，备注与结果原子保存，并保持needs_review。新包默认不自动激活，宿主更新代码依赖后显式激活；当前共享服务与旧冻结0.2.7未被本次替换。[实施与启用边界](docs/validation/route-vlm-fallback-2026-12-14.md)。

流程图提取源码 `single_route_extract 0.3.2` 支持在最后一批Patch中显式申请独立审查，普通回填结果满足门槛后自动执行确定性格式检查。模型材料按节点精简，继续保留全图、证据和完整产物。新包默认等待显式激活。[用量与质量验收](docs/validation/route-extraction-cost-2026-12-15.md)。

流程图 Skill `0.3.3` 在一次执行内完成拓扑识别、独立审查与按节点回填。GPT 请求复用稳定提示与原图前缀，后续材料突出当前节点、缺口和补证；同一来源和同一方案的文字成员可以批量回填。[用法与边界](docs/route-extraction-guide.md#033-单次执行与按节点回填)。

当前流程图 Skill `0.3.5` 的独立结构审查最多 5 次有效结论，保留既有审查计数、独立格式检查和来源验证。
