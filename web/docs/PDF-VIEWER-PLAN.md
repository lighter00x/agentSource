# PDF 查看器 — 前端规划（web/）

> 状态：**已实现（阶段 1 任务 1–9 全部落地，2026-12-01；`npm run build` 通过 + 真实样例后端冒烟通过）**。阶段 2/3 能力保留未做（§7）；§8 手动清单中 16/18 的「真实模型回答」项待 UI 联调人工执行。本文档 §1–§6 现在同时是现状描述；实现细节以代码为准。
> 以后端契约 `docs/design/pdf-viewer-backend.md` 为权威；实现后同步更新本文件与根 `CHANGELOG.md`。

## 1. 目标与范围

会话绑定文档（任务）且解析完成后，用户可在会话界面**右侧打开 PDF 面板**：

1. **渲染**：pdf.js 渲染 `_merged.pdf`（带版面标注的 PDF，页面直接可见检测框）+「版面 / 原稿」切换；
2. **点击提取（文本块）**：`layout.json` 作为**透明热区层**叠在 PDF 画布上（bbox 同坐标系）——hover 高亮块、点击弹出该块 OCR 文本的 markdown 渲染结果、复制按钮复制原始文本（图像/表格块暂无 OCR/结构化解析结果，不做文本提取，改走 3）；
3. **右键添加上下文（图像/表格块，初版核心交互之二）**：右键图像/表格热区 →「添加到会话上下文」→ 以附件 chip 挂到输入框 → 随下一条消息作为 `image_blob_refs` 发送 → `doc_qa` 看图做针对性问答（**复用既有附件链路，后端零改动**）；
4. 页码导航、缩放、懒渲染、加载/错误态、响应式、会话联动。

**渲染方案决策（与后端文档 §2.3 一致）**：`merged.pdf` 基础层 + `layout.json` 热区叠加，**不做**纯 layout.json 实时渲染（保真差、成本高、点击提取零收益、JSON 缺块整页受损；PDF 层让 bbox 偏移只影响热区，页面永远正确）。

**范围外（明确不做，写入边界）：**

- 框选/批量添加多个块、添加时自动注入来源说明文本（阶段 2，见 §7）；
- 引用联动（模型引用某块时右侧面板定位高亮，阶段 3，见 §7）；
- 引用（`citations.block_id`）点击跳页 → 需后端段落→`page_idx` 映射，后续想法；
- 页缩略图（`merged_images/` 无页序映射，后端不暴露）；
- 版面块类型过滤/色标开关（hover/click 已覆盖提取诉求，列为后续增强）；
- PDF 文字层选择/搜索（v1 为 canvas 位图）。

## 2. 关键事实（2026-12-01 实测，样例 17 页论文）

| 事实 | 数据 |
|---|---|
| 带版面标注 PDF | `*_merged.pdf` 8.96 MB（MediaBox `[0,0,607.408,800.901]`） |
| **坐标系** | `layout.json` `page_size` = merged.pdf MediaBox，**完全同源**；bbox `[x0,y0,x1,y1]` PDF 点、左上原点，叠加换算：`left=x0*scale, top=y0*scale, w=(x1-x0)*scale, h=(y1-y0)*scale` |
| 块数据 | 17 页共 146 块：title 18 / text 96 / list 7（**有 `text`**，OCR + LaTeX 片段）；image_body 21 / table_body 4（**无 `text`**，有 `img_path`/`caption_text`/`footnote_text`/`sub_blocks`） |
| 表格结构 | **不存在 markdown/HTML 表格文本**（content_list 无 `table_body`、middle.json 无 `<table>`）→ 表格块弹窗 = 表格图片 + caption/footnote |
| 图片解析 | **`merged_img_path` 优先，无则回退 `img_path`**。MinerU 流水线：`images/` 中间过程文件 → `merged_images/` 成图（最终使用，`merged.md` 由 layout 渲染并引用它）。实测 25 块：17 块有 `merged_img_path`（成图）、8 块无（`img_path` 停留 `images/` 中间产物）→ 经清单 `assets`（**两个前缀都下发**）映射得 blob URL |
| 后端清单 | `GET /api/v1/documents/{id}/viewer`（§3）；字节走既有 `GET /api/v1/blobs/{ref}`（immutable 缓存，vite 代理同源） |
| **上下文注入链路（已存在，零后端改动）** | `POST /conversations/{id}/messages` 的 `image_blob_refs`（≤16，超限 422）→ `begin_turn` 落 `messages.image_blob_refs` → `ImagePart` 进 `user_input` → 运行时 `BlobStoreImageResolver` 发请求前解析为 `data_b64`；`doc_qa` 路由 `text_llm`（modalities 含 image） |
| **产物图可直接引用** | MinerU `images/` 与 `merged_images/` 产物已写入**同一用户** BlobStore → 清单 `assets` 的 `blob_ref` 无需重新上传即可作为 `image_blob_refs` |
| layout.json 体积 | 146 KB，一次拉取、按 `page_idx` 建索引，纯前端解析 |
| 现有布局 | `App.vue` `.layout` grid `286px minmax(0,1fr)`；入口 `DocumentCard`（chat-header，含 `document.status`） |
| 工程现状 | 无前端测试框架；验收 = `npm run build`（vue-tsc）+ §8 手动清单 |

## 3. 后端 API 契约（引用）

`GET /api/v1/documents/{id}/viewer`：

```ts
interface ViewerFile {
  blob_ref: string;
  url: string;            // "/api/v1/blobs/{ref}"
  bytes: number;
  content_type: string;
}
interface DocumentViewer {
  document_id: string;
  status: "parsed";
  page_count: number | null;      // 老数据可能 null，以 pdf.js numPages 为准
  pdf: { merged: ViewerFile | null; origin: ViewerFile | null };
  layout_json: ViewerFile | null; // 点击提取数据源（后端保证 parsed 时非空）
  assets: Record<string, ViewerFile>;  // "images/<sha>.jpg" 与 "merged_images/<sha>.jpg" → 文件（图/表块弹窗用）
}
```

错误（统一体 `{error:{code,message}}` → `ApiError`）：404 `NOT_FOUND`；409 `NOT_PARSED`（按钮侧已按 `status` 预先禁用，兜底）；409 `VIEWER_SOURCE_MISSING`。

`layout.json` 解析后的前端类型（`lib/layout.ts`，宽松字段，未知块类型容错跳过）：

```ts
interface LayoutBlock {
  type: string;             // title|text|list|image_body|table_body|…
  bbox: [number, number, number, number];
  text?: string;            // 文本类块
  title_level?: number;
  img_path?: string;        // 回退路径（无 merged_img_path 的块用，指向 images/ 中间产物）
  merged_img_path?: string; // 首选路径（成图，指向 merged_images/）
  caption_text?: string;
  footnote_text?: string;
  sub_blocks?: { type: string; text?: string }[];
  page_idx: number;
}
interface LayoutPage { page_idx: number; page_size: [number, number]; para_blocks: LayoutBlock[]; }
```

## 4. 新增依赖

| 包 | 用途 | 说明 |
|---|---|---|
| `pdfjs-dist`（≥4） | PDF 渲染 | Worker 用 Vite 标准 `new URL` 模式（`src/lib/pdf.ts` 集中配置）；`getDocument(url)` + 每页 canvas |
| `markdown-it`（+ `@types/markdown-it`） | 弹窗文本渲染 | `html:false, linkify:false`——OCR 文本按不可信输入处理，杜绝注入 |

**KaTeX（数学渲染）为增强项而非 v1 阻塞项**：块文本的 LaTeX 片段**无 `$` 定界符**（裸 `\mathsf { D } _ { 1 }`），正确渲染需启发式包裹或 span 级数据，有误判风险。v1 弹窗按纯文本渲染（markdown-it 处理可能存在的 markdown 语法），LaTeX 原样显示；KaTeX + 定界符启发式列为 §7 增强 2，先小流量验证再决定。

## 5. 布局与联动

### 5.1 三栏布局（App.vue 条件第三列，`store.viewer.open` 控制）

```css
.layout { grid-template-columns: 286px minmax(0, 1fr); }
.layout.viewer-open { grid-template-columns: 286px minmax(0, 1fr) 7px var(--viewer-w, clamp(360px, 38vw, 640px)); }
/* ≤760px：右栏 var 同前缀（默认 clamp(300px, 42vw, 480px)）；≤560px：右栏 position:fixed 全屏覆盖（侧栏本就隐藏，分栏条隐藏） */
```

**实现补记（2026-12-01，用户追加需求）**：第三列与聊天区之间是可拖拽分栏条 `PanelResizer.vue`（7px 列，hover 高亮）：指针捕获拖拽实时调整 `--viewer-w`（store `viewerWidth`，localStorage 持久化、重开保持），clamp 面板 ≥300px / 聊天区保底 ≥320px，双击恢复默认 38vw；拖拽不触碰 pdf.js zoom。

### 5.2 分层结构（每页，`PdfPage.vue`）

```text
┌──────────────────────────── PdfPage ────────────────────────────┐
│  <canvas>            pdf.js 渲染 merged/origin.pdf（基础层）     │
│  <BlockOverlay>      透明热区层：每块一个 div（bbox×scale 定位）  │
│      ├ hover:  outline 高亮（提示可点击）                         │
│      ├ click:  store.selectBlock(block) → BlockPopup             │
│      └ 图/表块 @contextmenu.prevent: 右键菜单「添加到会话上下文」  │
│  占位高度: page.getViewport({scale:1}).height/width 比例撑容器    │
└──────────────────────────────────────────────────────────────────┘
BlockPopup（浮层，挂在 PdfViewerPanel）: 块类型徽标 + markdown-it 渲染文本
    / 图表块显示 <img src=assets[img_path].url> + caption/footnote
    + [复制] 按钮 → navigator.clipboard.writeText(原始 text)
    + 图/表块追加 [添加到会话上下文] 按钮（与右键同一动作的可见入口）
    + Esc/点击外部关闭
BlockContextMenu（右键菜单，PdfPage 内）: 单项「添加到会话上下文」
    （复用 Sidebar ⋮ 菜单的 document 级 pointerdown 外部关闭模式）
```

- 热区层只拦截块矩形内的指针事件（`pointer-events: auto`，块间空白 `none` 透传给 canvas 滚动），每页约 10 块，DOM 开销可忽略；
- 缩放/翻页重渲染时热区层同步按新 scale 重排（纯 CSS 尺寸换算，不重建 DOM）；
- 热区层仅在「版面」视图生效，「原稿」视图隐藏热区（原稿无对应 bbox 语义——bbox 来自解析页面）。

### 5.3 打开/关闭与联动

| 触发 | 行为 |
|---|---|
| `DocumentCard`「打开文档」 | `status==='parsed'` 才可点 → `openViewer()`：拉清单 + 并行拉 `layout_json` blob（146 KB）→ 建索引 → 加载 merged.pdf |
| 关闭 / Esc | 收起右栏；pdf 实例 `destroy()`，layout 缓存可留（内容寻址，重开秒开） |
| 会话切换 | 同 workspace → 保持；否则自动 `closeViewer()` |
| 重新解析中 | 入口禁用；已开面板显示「重新解析中，内容可能过期」横幅；新结果不自动刷新（blob 内容寻址，重开取新） |
| SSE 流式发送中 | 面板独立于消息流，互不影响 |

## 6. 组件与状态设计

```text
src/
├── api/client.ts            + getDocumentViewer(documentId)
├── types/index.ts           + DocumentViewer / ViewerFile（文件头注释补后端来源）
├── lib/pdf.ts               pdfjs 初始化（worker 配置集中一处）
├── lib/layout.ts            新增：LayoutPage/LayoutBlock 类型 + fetchLayout(url) + 按页索引 + parseLayout 容错
├── lib/markdown.ts          新增：markdown-it 单例（html:false, linkify:false）
├── stores/app.ts            + viewer 状态块（§6.2）
├── components/
│   ├── DocumentCard.vue     + 「打开文档」按钮（parsed 可用）
│   ├── PdfViewerPanel.vue   右栏外壳：工具栏（关闭/版面|原稿/页码/缩放）+ 状态条 + 滚动容器 + BlockPopup 挂载
│   ├── PdfPage.vue          单页：canvas 懒渲染 + BlockOverlay + 占位比例
│   ├── BlockPopup.vue       块详情浮层：类型徽标 + 文本渲染/图片 + 复制 +（图表块）添加到会话
│   └── BlockContextMenu.vue 右键菜单：「添加到会话上下文」（仅图/表块热区注册）
└── App.vue                  三栏布局 + <PdfViewerPanel v-if="store.viewer.open">
```

### 6.1 store `viewer` 状态块

```ts
viewer: {
  open: boolean; loading: boolean; error: string | null;
  manifest: DocumentViewer | null;
  layout: LayoutPage[] | null;        // 按 page_idx 顺序数组
  variant: "merged" | "origin";       // 热区层仅 merged 生效
  pageNum: number; numPages: number; zoom: number;
  selectedBlock: { block: LayoutBlock; page: number } | null;   // 弹窗数据
  stale: boolean;
}
actions: openViewer() / closeViewer() / setVariant(v) / goToPage(n) / setZoom(z)
       / selectBlock(block, page) / closePopup() / copySelectedBlock(): Promise<boolean>
       / addContextPick(block, page) / removeContextPick(blob_ref) / clearContextPicks()
       / markStale()

contextPicks: { blob_ref: string; name: string; caption?: string; page: number; blockType: string }[]
// 待随下一条消息发送的文档图像（仅 image_body / table_body 块产生）：
// - addContextPick 经 manifest.assets[img_path] 解析 blob_ref；查不到则提示失败（不静默）
// - 按 blob_ref 去重；与 Composer 本地附件合计 ≤16（后端 max_length=16，超限 422）
// - 发送成功后清空；发送失败保留（与 Composer 附件恢复语义一致）；切换会话清空（属于当前会话的待发送内容）
// - Composer.submit 合并：imageBlobRefs = [...contextPicks.map(p => p.blob_ref), ...attachments.map(a => a.blob_ref)]
```

- `openViewer()` 幂等；pdf 文档实例为模块级 `Map<documentId, PDFDocumentProxy>`（上限 2 LRU，`closeViewer` 释放）；
- `copySelectedBlock()` 复制**原始 `text` 字符串**（用户要求复制 markdown 格式文本——源文本即 OCR 输出，含 LaTeX 原文，粘贴进 markdown 编辑器语义最完整）；图/表块复制 caption+footnote 拼接文本，复制成功在按钮上给 2s「已复制」反馈；
- pdf.js 命令式 API（getDocument/render）收敛在 `PdfViewerPanel`/`PdfPage` 内，store 只存 UI 状态与数据；
- `contextPicks` 的 chips 由 `Composer.vue` 渲染（复用 `.attach-preview .chip` 样式，chip 标注来源「文档 P{n}」+ 块类型，点击/× 移除）；达到 16 上限时右键菜单项与弹窗按钮禁用并提示；chips 数据在 store（跨组件共享），Composer 本地 `attachments` 维持现状不改归属；
- 编排一律在 store（`web/docs/CODEMAP.md` §6 约定），`documentId` 取 `store.currentWorkspace.document_id`。

### 6.2 `PdfPage.vue` 渲染细节

- 懒渲染：`IntersectionObserver` 可视 ±1 页；离屏释放 canvas；
- 缩放：`page.render({canvasContext, viewport})` 前先 `cancel()` 旧任务（pdf.js 要求，防竞态）；canvas 尺寸乘 `devicePixelRatio`；
- 热区层与 canvas 同容器同尺寸，bbox × 当前 scale 定位（§5.2）；
- 图/表块按 **`merged_img_path` 优先、无则 `img_path`** 取路径后经 `manifest.assets` 解析；查不到（`assets` 缺该 path）时弹窗显示「图片缺失」占位而非空白（显式失败可见）。

## 7. 分阶段任务清单

### 阶段 1（v1 = 本功能验收范围）

| # | 任务 | 验收 |
|---|---|---|
| 1 | 依赖 + `lib/pdf.ts` / `lib/layout.ts` / `lib/markdown.ts` | `npm run build` 通过，dev 无 worker 跨域报错 — **已完成** |
| 2 | types + `getDocumentViewer` | `vue-tsc` 通过；错误转 `ApiError` — **已完成** |
| 3 | store viewer 状态块 + actions + 联动（§5.3） | 幂等/切换/横幅行为符合表 — **已完成** |
| 4 | `PdfViewerPanel` + `PdfPage`（懒渲染/缩放/页码/variant 双缓存/热区层） | §8 清单 1–8 — **已实现（人工验收待 UI 联调）** |
| 5 | `BlockPopup` + 复制（文本块 markdown 渲染、图表块图片+caption、复制反馈、图表块「添加到会话」按钮） | §8 清单 9–12 — **已实现（人工验收待 UI 联调）** |
| 6 | 右键添加上下文：`BlockContextMenu` + store `contextPicks` + Composer chips 渲染/合并/去重/上限/清空 | §8 清单 17–20 — **已实现（人工验收待 UI 联调）** |
| 7 | `App.vue` 三栏 + 响应式（§5.1） | 三档断点正确 — **已完成** |
| 8 | `DocumentCard` 入口 + stale 横幅 | 未 parsed 禁用 — **已完成** |
| 9 | 构建验收 + 文档更新（CODEMAP、根 CHANGELOG） | `npm run build` 通过；文档与实现一致 — **已完成** |

**实现记录（2026-12-01）**：`npm run build`（vue-tsc + vite）通过；真实样例（`doc_01M8M2TG…`，17 页论文）后端冒烟：viewer 清单 200、assets 36 项（19+17）、146 块（18/96/21/4/7）与 §2 实测一致、25 个图表块引用路径全部命中 assets、merged/origin.pdf 与图片字节下载 200 且大小一致、layout.json sha256 与 blob_ref 一致。与规划的两处实现取舍：① pdf.js 实例缓存 key 为 `docId#variant`、上限 4（规划的「上限 2」无法表达同文档双 variant 即时切换，4 = 2 文档 × 双 variant）；② pdfjs-dist 类类型带 `#private` nominal 字段，跨 vue-tsc props 推断边界报结构不兼容，组件统一改用 `lib/pdf.ts` 导出的结构化 duck 类型（`PdfDocLike` 等，与官方类型结构兼容）。§8 清单 16 的「重开走 blob immutable 缓存」与 18 的「真实模型看图回答」待人工 UI 联调执行。

### 阶段 2（增强，v1 不实现、不描述为已有）

- KaTeX 数学渲染 + LaTeX `$` 定界符启发式（风险：无定界符裸片段的误判；小流量验证）；
- 块类型色标/过滤开关、hover tooltip 常显类型；
- 添加上下文时自动注入来源说明（如消息前缀「（附《文件名》第 N 页表格截图）」或结构化 provenance 字段，需评估对用户消息语义的侵入）；
- 框选/批量添加多个块；MinerU 后续提供图表结构化输出后，图表块接入文本提取（与文本块同一弹窗链路）；
- 引用跳页（依赖后端段落→`page_idx` 映射）。

### 阶段 3（后续想法，仅记录，不承诺）

- 引用联动高亮：模型引用 `block_id` 时右侧面板定位并高亮对应版面块（依赖引用→块映射）；
- 页缩略图侧条（依赖后端 `merged_images` 页序映射，后端 P2）。

## 8. 手动验收清单（真实样例：17 页论文任务）

1. 普通会话：入口按钮不出现（无 `DocumentCard`）。
2. 任务会话 `parsing`：按钮禁用；解析完成后可用。
3. 点击「打开文档」：右栏展开，merged.pdf 渲染，页面可见版面检测框。
4. 「原稿」切换：双缓存即时切换，热区层隐藏（不可点击）；切回恢复。
5. 页码输入 17 → 跳末页；连续点击上/下页无渲染竞态。
6. 缩放 −/+/适宽：当前页优先重渲染；热区层随 scale 同步重排（点击位置不漂移——**缩放后点标题块，命中同一标题**）。
7. 快速滚动 17 页：仅可视 ±1 页有 canvas；146 个热区 div 常驻但零视觉开销。
8. ≤560px 视口：面板全屏覆盖；关闭返回聊天。
9. **点击文本块（如首页标题）**：弹窗出现，markdown 渲染该块 OCR 文本（LaTeX 片段原样可见），类型徽标 = title。
10. **弹窗复制**：粘贴得到该块原始 `text`（含 LaTeX 原文）；按钮「已复制」反馈 2s。
11. **点击图片/表格块**：弹窗显示对应图片（`merged_img_path` 成图优先，无成图的块回退 `images/` 中间产物）+ caption/footnote 文本；表格块同（**无表格结构文本——如实显示图片，不伪造 markdown 表格**）。
12. Esc / 点击外部：弹窗关闭；再点其他块正常切换。
13. 热区层与 PDF 对齐抽查：首页标题热区框与 PDF 上肉眼可见的版面框重合（MediaBox = page_size 核验的自然结果；若个别偏差，页级整体偏移可修正，单块偏差如实记录为已知边界）。
14. 断开后端点开：错误态 + 重试。
15. 触发重新解析：按钮禁用 + 横幅出现。
16. `npm run build` 通过；重开面板走 blob immutable 缓存（Network 确认）。
17. **右键表格/图像热区**：浏览器默认菜单被抑制，出现「添加到会话上下文」菜单项；点击后 Composer 上方出现来源 chip（含页码 + 块类型，如「文档 P3 · 表格」）；文本块右键不出现该菜单。
18. **带 chip 提问**：输入「这个表格中活性最高的化合物是哪个」发送 → 请求体 `image_blob_refs` 含该 blob_ref（Network 确认，无需重新上传）→ 回答内容针对表格图像；用户消息气泡显示该图缩略（既有渲染）。
19. 重复添加同一块 → 去重（chip 不重复）；chip 点击/× 可移除；连续添加多块均入列；与本地图片附件混排，合计 16 上限时菜单项禁用并提示。
20. 发送失败（断开后端）→ 文本与 chips 一同恢复可重试；发送成功 → chips 清空；切换会话 → chips 清空（不串到别的会话）。

## 9. 已知边界（写入 CODEMAP §8，不说成已实现）

- 表格无结构化文本（MinerU 输出即如此）：表格块弹窗只有图片 + caption/footnote；复制内容不含表格数据。
- LaTeX 无 `$` 定界符：v1 弹窗按纯文本渲染，数学不排版（KaTeX 为增强项）。
- 块文本为 OCR 结果：可能有识别错误/断词，弹窗如实展示，不做修正。
- blob 端点无 Range：PDF 首次整段下载（论文场景 8–10 MB 可接受；上限 200 MB 的极端文档首开慢）。
- **图像/表格块无 OCR/结构化解析结果**（MinerU 当前输出即如此）：图表块不能提取 markdown 文本；「添加到会话上下文」的针对性问答 = 模型看图（vision 理解），非结构化数据查询；`contextPicks` 与本地附件合计上限 16（后端 422）。
- v1 无文字层选择/搜索；无自动化前端测试（验收靠构建 + §8 清单）；`page_count` 老数据 `null` 以 `numPages` 为准；阶段 2/3 能力未实现。
