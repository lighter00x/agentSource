# 文档查看器（PDF 渲染 + 版面块点击提取）— 后端规划

> 状态：**已实现（P0/P1 任务 1–6 全部落地，2026-12-01；测试 11 项全过、门禁通过）**。P2 两项（§7 任务 7/8：页缩略图、blob Range）保留未做。本文档 §1–§6 现在同时是现状描述；实现细节以代码为准。
> 配套阅读：`web/docs/PDF-VIEWER-PLAN.md`（前端规划）、`docs/design/conversation-and-doc-qa.md`（会话与文档问答设计）、`AGENTS.md`（开发约束）。

## 1. 背景与目标

会话升级为任务（workspace 绑定文档）且文档解析完成后，前端在**聊天界面右侧**打开 PDF 渲染面板：

1. **渲染**：看到 PDF 页面与版面识别结果；
2. **点击提取（文本块）**：点击文本类版面块 → 弹出该块 OCR 文本的渲染结果 → 一键复制文本；
3. **右键添加上下文（图像/表格块）**：图像与表格暂无 OCR/结构化解析结果，不做文本提取；右键「添加到会话上下文」→ 随下一条消息进入 `doc_qa` 上下文做针对性问答（**复用既有消息链路，后端零改动**，见 §4 末小节）。

**渲染方案（已定，前端文档同述）**：以 `_merged.pdf` 为基础渲染层（它本身就是**带版面标注的 PDF**），`_layout.json` 作为叠加热区层提供点击提取。不采用纯 layout.json 实时渲染——理由见 §2。

**后端职责**：以受控方式提供前端所需的**两份数据**——① 可渲染的 PDF 清单（文件 → blob 引用）；② 块点击提取所需的 `layout.json` 与**图片产物映射**（`img_path` → blob）。文件字节传输复用既有 blob 端点，后端不做任何 PDF 处理与坐标计算。

## 2. 关键数据事实（2026-12-01 实测，样例 `add53facc553df30`，17 页论文）

> **2026-12-01 实测更正（含流水线语义）**：MinerU 流水线为 `images/`（**中间过程文件**）
> → 处理后成图 `merged_images/`（**最终使用**）→ `merged.md` 由 `layout.json` 渲染而来并引用成图。
> 实测（样例 17 页论文）：25 个图/表块中 **17 块有 `merged_img_path`**（16 image_body + 1 table_body，
> 此时 `img_path` 已同步指向 `merged_images/`，即成图）；**8 块无 `merged_img_path`**（5 图 + 3 表，
> `img_path` 停留在 `images/` 中间产物，未参与 merged.md 渲染）。`merged.md` 的 17 条引用与
> `merged_img_path` 集合**完全一致**；两目录文件名零交集。

### 2.1 产物清单（`documents.parse_result.files[]`，69 项）

| 产物 | 说明 | v1 用途 |
|---|---|---|
| `*_origin.pdf`（8.17 MB） | 原始上传件 | 「原稿」对照视图 |
| `*_merged.pdf`（8.96 MB） | **带版面标注的 PDF**（检测框已画在页面上） | 默认渲染项 = 版面识别结果可视化 |
| `*_layout.json`（146 KB） | 版面块结构 + OCR 文本 | **v1 必需**：点击提取数据源 |
| `*_content_list.json`（118 KB） | 阅读顺序内容 | v1 不用（与 layout.json 文本重复，无表格结构） |
| `merged_images/*.jpg`（17 张） | **处理后成图（最终使用）**：`merged.md` 全部 17 条引用来源 | **v1 必需**：图/表块弹窗首选（解析顺序 `merged_img_path` 优先） |
| `images/*.jpg`（19 张） | **中间过程文件**（合并前产物） | **回退必需**：仅 8 张被无 `merged_img_path` 的块（5 图 + 3 表）的 `img_path` 引用，viewer 弹窗的回退数据源；其余 11 张无任何引用，可不暴露 |
| `*_layout.pdf`、`*_spans.pdf`、`middle/model.json`、`debug_*/` | 调试产物 | 不暴露 |

### 2.2 `layout.json` 块结构（点击提取的数据契约）

```text
顶层: [ { page_idx, page_size:[607.408, 800.901], para_blocks:[…block] } ]   # 17 页
文本类块（title 18 / text 96 / list 7）:
  { type, bbox:[x0,y0,x1,y1], text, page_idx, detailed_index, confirmed_index, title_level? }
  # text = OCR 结果，混有 LaTeX 片段（如 "\mathsf { D } _ { 1 }"）
图片块（image_body 21）/ 表格块（table_body 4）:
  { type, bbox, page_idx, img_path, merged_img_path?, caption_text, footnote_text, sub_blocks }
  # 无 text 字段。图片解析顺序：**优先 merged_img_path（成图），无则回退 img_path**。
  # 17 块有 merged_img_path（此时 img_path 同指 merged_images/ 成图）；8 块无
  # merged_img_path（img_path 停留在 images/ 中间产物）。两目录文件名零交集，
  # assets 映射必须同时含两个前缀，两种 img_path 才都能解析为 blob。
  # 表格块的 sub_blocks 含 table_caption / table_footnote（有 text）；markdown 表格结构不存在
```

**坐标系核验**：`merged.pdf` MediaBox `[0,0,607.408,800.901]` 与 `layout.json` `page_size` 完全一致——bbox 与 pdf.js 渲染画布同坐标系（PDF 点、左上原点），前端叠加是**确定性换算**（bbox × 渲染 scale），无配准问题。

**明确的事实边界（不得在文档/UI 中掩盖）**：本 MinerU 输出中**表格没有 markdown/HTML 结构化文本**（content_list 的 table 无 `table_body` 字段，middle.json 无 `<table>`）——表格块弹窗只能展示表格图片 + caption/footnote 文本。

### 2.3 渲染方案决策记录（A vs B）

| 维度 | A：merged.pdf 渲染 + layout.json 热区叠加（**选定**） | B：纯 layout.json 实时渲染 |
|---|---|---|
| 页面保真 | 真实页面外观（字体/公式/图片/表格） | 绝对定位重排，保真度差 |
| 坐标对齐 | MediaBox = page_size，确定性乘法 | 天然对齐（自己就是渲染器） |
| 实现成本 | 复用 v1 的 pdf.js 渲染 + 一层热区 | 重写版面排版器（文本+摆图+贴表） |
| 降级行为 | bbox 偏移只影响热区，页面仍正确 | JSON 缺块整页受损 |
| 点击提取 | 需 hit-test 层（成本极低） | 免 hit-test（无收益对冲） |
| 载荷 | PDF 9MB + layout 146KB | 146KB |

B 仅在需要 DOM 可选文本或极小载荷时占优，非本项目诉求。

## 3. 现状与设计总览

```text
web 前端
  │ GET /api/v1/documents/{id}/viewer   ← 新增：查看器清单（PDF + layout + 图片资产映射）
  │ GET /api/v1/blobs/{ref}             ← 既有：文件字节（immutable 缓存；PDF 与 jpg、json 共用）
  ▼
drugpaper/documents/  service.viewer_manifest() + api/documents.py 路由
  ▼
persistence（documents 表，零迁移） / storage（BlobStore，零改动）
```

分层归属：全部改动落在 `documents/`（宿主业务层）与 `api/`，不触碰框架层，无迁移、无新表。

`GET /documents/{id}` 的 `parse_result` 不适合直接给前端：69 项全量体积大，且含 `local_path`（`s3://…`）、`doc_out`（解析服务器内部路径）等存储布局信息——因此需要专用轻量清单端点（`blob` 字节通道现成，无需新建）。

`DocumentRow.page_count` 列已存在但从未写入（恒 `null`），见 §7 任务 5。

## 4. API 契约（本功能唯一新增端点）

### `GET /api/v1/documents/{document_id}/viewer`

```json
{
  "document_id": "doc_01J…",
  "status": "parsed",
  "page_count": 17,
  "pdf": {
    "merged": { "blob_ref": "…64hex…", "url": "/api/v1/blobs/…", "bytes": 8962847, "content_type": "application/pdf" },
    "origin": { "blob_ref": "…", "url": "/api/v1/blobs/…", "bytes": 8166295, "content_type": "application/pdf" }
  },
  "layout_json": { "blob_ref": "…", "url": "/api/v1/blobs/…", "bytes": 145813, "content_type": "application/json" },
  "assets": {
    "images/2663a49a….jpg": { "blob_ref": "…", "url": "/api/v1/blobs/…", "bytes": 63217, "content_type": "image/jpeg" },
    "merged_images/1495ea87….jpg": { "blob_ref": "…", "url": "/api/v1/blobs/…", "bytes": 68401, "content_type": "image/jpeg" },
    "…（images/ 与 merged_images/ 全部图片产物，样例 36 项）"
  }
}
```

**字段语义：**

| 字段 | 说明 |
|---|---|
| `pdf.merged` | 带版面标注的 PDF，前端默认渲染项 |
| `pdf.origin` | 原始上传 PDF，「原稿」对照视图；缺失为 `null` 不报错 |
| `layout_json` | `*_layout.json`，**点击提取数据源**；缺失 → 409（见下） |
| `assets` | `merged_images/`（成图，17 项）**与** `images/`（中间产物，8 项被引用）前缀图片的 `path → {blob_ref, url, bytes, content_type}` 映射。前端块弹窗解析顺序：**`merged_img_path` 优先，无则回退 `img_path`**。必须含两个前缀，两种路径才都能解析（只收其一会让 17 块或 8 块解析不到图） |
| `page_count` | 页数；老数据 `null`，前端以 pdf.js `numPages` 为准 |

`content_list` 不进契约：与 layout.json 文本重复、无表格结构，点击提取用 layout.json 已足够；避免双数据源不一致。若后续需要阅读顺序视图再评估。

**收集规则：** `parse_result.files[]` 中——`pdf.merged/origin` 取 `path` 以 `_merged.pdf` / `_origin.pdf` 结尾的首个条目；`layout_json` 取 `*_layout.json` 结尾首个；`assets` 收集全部 `path` 以 `images/` **或** `merged_images/` 开头且 `content_type` 以 `image/` 开头的条目（样例 36 项 ≈ 6 KB）。多项同名后缀取首个（MinerU 单文件任务当前各只有一个，出现多个时更新本约定）。

**错误语义（显式失败，AGENTS.md §2.4）：**

| 状态 | code | 条件 |
|---|---|---|
| 404 | `NOT_FOUND` | 文档不存在或跨用户 |
| 409 | `NOT_PARSED` | `status != "parsed"`（`failed` 时 message 附 `parse_error` 摘要） |
| 409 | `VIEWER_SOURCE_MISSING` | `parsed` 但缺 `_merged.pdf` **或** `*_layout.json`（点击提取的必需数据源） |

**安全约束：** 响应不含 `local_path`、`doc_out`、`task_id`、`source`、`warnings`、`files_count` 全量索引——内部存储布局与解析服务器路径不出 API。文件本体经 `GET /blobs/{ref}` 按用户隔离下载（图片在嗅探白名单内）。

### 图像/表格块 → 会话上下文（复用既有链路，后端零改动）

用户在查看器中右键图像/表格块 →「添加到会话上下文」→ 以待发送附件形式挂到输入框 → 随下一条消息发送 → `doc_qa` 看图针对性问答。本能力**不新增端点、不新增契约字段**，完整复用既有管道（2026-12-01 代码核验，`api/conversations.py`）：

1. `POST /conversations/{id}/messages` 的 `SendMessageRequest.image_blob_refs`（`max_length=16`）已存在；
2. `begin_turn` 将其落 `messages.image_blob_refs`（用户消息可展示图片缩略，前端已有渲染）；
3. API 组装 `user_input = [TextPart, ImagePart(blob_ref)…]` → `runner.run("doc_qa", …, scope_id, thread_id=conversation_id)`；
4. 运行时发请求前经 `BlobStoreImageResolver` 把 `blob_ref` 解析为 `data_b64` 并按实际字节修正 mime；未解析的 blob 显式报错（不会带空图发请求）；
5. `doc_qa` 路由 `text_llm`（`models.yaml` 中 `modalities: [text, image]`）支持图像输入；
6. MinerU 的 `images/` 与 `merged_images/` 产物由 `mineru_parse` 经**同一用户** BlobStore 写入 → viewer 清单 `assets` 中的 `blob_ref` 可直接作为 `image_blob_refs` 传入，**无需重新上传**。

后端任务因此只剩**验证与测试补齐**（§7 任务 4 / §8 第 9–10 项），无生产代码改动。已知边界：图像/表格暂无 OCR/结构化解析结果，针对性问答是模型看图（vision 理解），不是结构化数据查询；后续 MinerU 提供图表结构化输出后再评估提取链路。

### 明确不做的事

- 不做 PDF→图片转换、缩略图、Range 请求（blob 端点整段返回；当前论文场景 8–10 MB 可接受，超大文档边界由前端文档记录）。
- 不做 layout.json 的解析/裁剪端点：146 KB 整体下发，前端自行解析（无按页分片价值；若未来出现数百页文档再评估）。
- 不做 `img_path → blob` 的独立解析端点：`assets` 映射随清单一次下发，内容寻址 blob 永不过期。
- 不改 `GET /documents/{id}` 既有响应结构。

## 5. 服务层改动

`drugpaper/documents/service.py`：

```text
+ def _find_by_suffix(files, suffix) -> dict | None      # 按后缀取首个条目（私有助手）
+ def _viewer_file(entry: dict) -> dict                  # {path…} 条目 → {blob_ref,url,bytes,content_type}
+ async def DocumentService.viewer_manifest(document_id, *, user_id) -> dict[str, Any]
+     # 1. self.get(...) → 404 语义复用
+     # 2. status != parsed → DocumentError(409, "NOT_PARSED", …)
+     # 3. merged / layout 缺失 → DocumentError(409, "VIEWER_SOURCE_MISSING")
+     #    origin 缺失 → None（不报错）；assets = images/ 与 merged_images/ 前缀的 image/* 条目
+     # 4. page_count 取 row.page_count；组装 §4 响应
```

`drugpaper/api/documents.py`：

```text
+ @router.get("/documents/{document_id}/viewer")   # 复用 _translate(DocumentError)
```

`documents/tools.py` 的 `_find_merged_file` 保持不动（检索与查看各自持有查找逻辑，避免跨场景耦合）。

## 6. 附带小任务：`page_count` 回填

`_finish` 成功分支追加：取 `*_layout.json` 的 blob → `json.loads` → `len(pages)` 写入 `row.page_count`。读取/解析失败**只记 warning**，不影响 `parsed` 状态（`page_count` 是辅助展示字段，前端以 `numPages` 为准；错误必须进日志，AGENTS.md §10）。存量已解析文档不回填。

## 7. 分步任务清单与验收

| # | 任务 | 优先级 | 验收标准 |
|---|---|---|---|
| 1 | `viewer_manifest` + 查找助手（service 层） | P0 | parsed 文档返回 §4 结构（含 `assets`）；三种错误语义齐全；响应不含 `local_path`/`doc_out` — **已完成** |
| 2 | `GET /documents/{id}/viewer` 路由 | P0 | OpenAPI 生成正确；错误体格式与既有端点一致 — **已完成** |
| 3 | 单元 + API 测试（§8 第 1–8 项） | P0 | 全部通过；ruff format/check、mypy、全量 pytest 通过 — **已完成（§8 1–8 → `tests/unit/test_document_viewer.py` 9 项）** |
| 4 | 上下文注入链路验证（零生产代码，测试补齐，§8 第 9–10 项） | P0 | doc_qa 会话带 `image_blob_refs`（指向假产物 blob）→ 假模型收到 `ImagePart`；超 16 个 → 422 — **已完成（同文件 2 项）** |
| 5 | `_finish` 回填 `page_count` | P1 | 新解析写入页数；layout.json 损坏时解析仍成功且有 warning 日志 — **已完成** |
| 6 | 文档与 Changelog（§9） | P1 | `CHANGELOG.md` Unreleased、`docs/code-map.md` §7/§9、本文件状态更新 — **已完成** |
| 7 | （可选）`merged_images` 页缩略图 | P2 | 需先建页序映射（middle.json），未定前不实现 — **未做（保留）** |
| 8 | （可选）blob 端点 Range 支持 | P2 | 出现真实大文档性能问题才立项 — **未做（保留）** |

依赖：1 → 2 → 3（前端可先按 §4 契约 mock 并行开发）→ 4 → 5。

## 8. 测试计划

新增 `tests/unit/test_document_viewer.py`（沿用 `test_documents.py` 的「SQLite + 本地 BlobStore + 假 parse_result」夹具风格）：

1. parsed 文档 → 200：`pdf.merged/origin`、`layout_json`、`assets` 各字段与 `files[]` 原始条目一致；`url == f"/api/v1/blobs/{blob_ref}"`；响应无 `local_path`/`doc_out`/`task_id` 键。
2. `assets` 含两个前缀的 image 条目、不含非图片；样例全部块按「`merged_img_path` 优先、无则 `img_path`」解析出的路径（17 条 `merged_images/` + 8 条 `images/`）均可在其中命中。
3. `uploaded`/`parsing` → 409 `NOT_PARSED`；`failed` → 409 且 message 含 `parse_error` 摘要。
4. `parsed` 但缺 `_merged.pdf` → 409 `VIEWER_SOURCE_MISSING`；缺 `*_layout.json` → 同 code（两必需源共用）。
5. 不存在 / 跨用户 → 404。
6. 可选源缺失（无 `_origin.pdf`）：`pdf.origin=null`，仍 200。
7. API 层（TestClient）：路由挂载、`{error:{code,message}}` 错误体一致。
8. `page_count` 回填：正常解析 → 17（样例 layout.json 内容作 fixture）；layout.json 损坏 → 状态仍 `parsed`、`page_count=null`、`caplog` 断言 warning。

**上下文注入链路（右键添加图表 → 会话问答，回归测试）：**

9. doc 绑定会话 `POST /messages` 带 `image_blob_refs`（取假 `parse_result` 中 `images/` 条目的 blob_ref）→ 假模型收到的 `user_input` 含对应 `ImagePart`；`messages` 行记录 refs；沿用 `test_images.py` 的假模型/假 BlobStore 模式断言解析后的 `data_b64` 非空（若 `test_conversations.py` / `test_images.py` 已覆盖此场景则标注复用，不重复写）。
10. `image_blob_refs` 超 16 个 → 422（pydantic `max_length`，标准校验错误体）。

门禁（AGENTS.md §11）：`ruff format --check drugpaper tests skills`、`ruff check drugpaper tests skills`、`mypy`、`pytest tests -q` 全量。

**手动 E2E**（真实样例）：`curl /api/v1/documents/{id}/viewer` → 浏览器打开 `pdf.merged.url` 渲染出带版面框的页面 → 打开 `assets` 中任一图片 URL 可显示 → 下载 `layout_json.url` 与 `data/documents/…/*_layout.json` sha256 一致 → 取一个 `assets` 的 blob_ref 经 `POST /conversations/{id}/messages` 携 `image_blob_refs` 提问「这个表格里活性最高的化合物是什么」，真实模型（`text_llm` vision）回答引用图中内容。

## 9. 文档与 Changelog 更新点（实现时执行）

- `CHANGELOG.md` Unreleased：新增 `GET /documents/{id}/viewer`（渲染 PDF + 点击提取数据源 + 图片资产映射）与 `page_count` 回填；验证段写实际执行结果。右键添加图表到会话上下文复用既有 `POST /messages` 的 `image_blob_refs` 能力，**无独立后端条目**，其验证结果（§8 第 9–10 项）写入前端功能条目的验证段。
- `docs/code-map.md`：§7 `documents/service.py` 行补 `viewer_manifest`；§9 端点表补 viewer 路由。
- 本文档状态头改「已实现」，未完成项（P2 等）保留并标注。

**实现记录（2026-12-01）**：§7 任务 1–6 全部完成；门禁 `ruff format --check` / `ruff check` / `mypy` 通过，全量 184 项测试通过（新增 `tests/unit/test_document_viewer.py` 11 项）。实现与规划的两处有意取舍：① `page_count` 回填在 `_finish` 的数据库事务**外**读 layout.json blob（AGENTS.md §10 事务内不做 IO），再随同一事务写入；② `assets` 条目缺 `blob_ref` 时跳过该条目（数据畸形不算操作失败），必需源（merged/layout）查得条目但缺 `blob_ref` 同样按 `VIEWER_SOURCE_MISSING` 处理。§8 末尾的手动 E2E（真实样例 + 真实 vision 模型）待前端联调时执行。
