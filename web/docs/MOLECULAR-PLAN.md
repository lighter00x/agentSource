# 分子可视化与上下文注入 — 前端规划（web/）

> 状态：**已实现**（2026-12-02，阶段 1 全量；实现裁定与差异见 §8）。阶段 2（子图展示 / 重跑管理 UI / SSE 推送）保留未做。
> 以后端契约 `docs/design/molecular-pipeline-backend.md`（已实现，含 §10 裁定补记）为权威。
> 配套阅读：`web/docs/PDF-VIEWER-PLAN.md`（查看器前端，分子叠加建立在其 BlockPopup / contextPicks 之上）、`web/docs/CODEMAP.md`、`web/docs/EXPLORER-PLAN.md`（子 Agent 探索前端规划——`context_note` 摘要是探索的输入锚点，其 §4.2 在本文件的摘要生成上追加页码括注，规划中）。

## 1. 目标与范围

后端分子流水线（检测→裁剪→识别→树状 JSON）完成后，前端在**既有 PDF 查看器**之上叠加分子层：

1. **分子 bbox 叠加**：图表块弹窗（`BlockPopup`）的图片上叠加红色检测框 + `index` 编号（数据来自分子 JSON，与弹窗图同源 → 坐标零换算）；
2. **分子点击展示**：点击某分子框 → 展示该分子识别结果（smi / esmi / markush / confidence / 状态）；
3. **添加上下文增强**：右键"添加到会话上下文"时，若该图表有分子识别结果，同时采集分子摘要文本作为 `context_note` 随消息发送（图 + 文本双重上下文，agent 辅助回答）。

**范围外（明确不做，写入边界）：**

- 流水线进度实时推送（轮询 document 详情已够用，SSE 推送为后端 P2）
- 分子子图（`crop_blob_ref`）在前端单独展示（弹窗内已有整图 + bbox 叠加，子图展示冗余）
- Markush 替换/拼接结果展示（后端只落 esmi，拼接不在本期）
- 手动重跑入口的完整 UI（后端 API 就绪；前端仅最小入口——`DocumentCard` 一个"重跑分子识别"动作，非本期验收必需）

## 2. 关键事实（2026-12-02）

| 事实 | 数据 |
|---|---|
| 后端契约 | `GET /api/v1/documents/{id}/molecules`（状态 + 树 + progress）；`POST …/molecules/rerun`（重跑） |
| 树结构 | `document → figures[]（img_path / blob_ref / status / molecules[]）→ molecules[]（index / bbox / smi / esmi / markush / confidence / status）` |
| 图表反查 | `figures[].img_path` = layout.json 块的 `merged_img_path`（优先）或 `img_path`（回退）——**与 BlockPopup 显示的图同一张**，bbox 像素坐标直接可用 |
| 弹窗现状 | `BlockPopup` 已显示图表图 + caption/footnote（`PDF-VIEWER-PLAN.md` §5.2，已实现） |
| 消息协议 | `POST /messages` 新增 `context_note`（≤8000 字符，后端并入 user_input；展示保持原文） |
| 添加上下文现状 | `contextPicks` 状态块 + Composer chips + `image_blob_refs` 发送（已实现，`PDF-VIEWER-PLAN.md` §6.1） |
| 摘要格式（用户确认） | "图中红色方框，编号为0的分子，smiles为C[C@H]1…，编号为1的分子，smiles为CN(Cc1nc2cc…" |
| 流水线时序 | 解析完成自动触发（分钟级）；`running` 期间前端打开查看器看不到分子层（`molecular_status` 非 done 时叠加层不渲染、显示状态提示） |

## 3. 后端 API 契约（引用）

```ts
interface MoleculeInfo {
  index: number;
  bbox: [number, number, number, number];  // 像素，对检测图（=弹窗显示图）
  confidence: number;
  status: "recognized" | "detect_only" | "failed";
  error: string | null;
  crop_blob_ref: string | null;
  smi: string | null;
  esmi: string | null;
  markush: boolean | null;
  sru: boolean | null;
  groups: string | null;
}
interface MolecularFigure {
  index: number;
  img_path: string;          // "merged_images/<sha>.jpg" —— 反查 key
  blob_ref: string;
  width: number; height: number;
  status: "processed" | "failed";
  molecule_count: number;
  error: string | null;
  molecules: MoleculeInfo[];
}
interface DocumentMolecules {
  document_id: string;
  molecular_status: "none" | "running" | "done" | "failed";
  molecular_error: string | null;
  progress: { figures_done: number; figures_total: number };
  result: { figure_count: number; molecule_count: number; figures: MolecularFigure[] } | null;
}
// POST /documents/{id}/molecules/rerun → 202 {molecular_status: "running"}
//   409: ALREADY_RUNNING / NOT_PARSED / MOLECULAR_SERVICES_UNCONFIGURED
```

错误（统一体 `{error:{code,message}}` → `ApiError`）：404 `NOT_FOUND`；409 `NOT_PARSED`。

## 4. 组件与数据流设计

```text
src/
├── api/client.ts          + getDocumentMolecules(documentId): Promise<DocumentMolecules>
│                                 + rerunMolecules(documentId)
├── types/index.ts         + MoleculeInfo / MolecularFigure / DocumentMolecules
├── stores/app.ts          + viewer.molecules 状态块（§4.1）
├── lib/molSummary.ts      新增：buildMoleculeContextNote(figures, imgPaths): string | null（§4.2）
└── components/
    ├── BlockPopup.vue     图片上叠加 <MoleculeOverlay>（分子红框+编号）+ <MoleculeDetail>（点击详情）
    ├── MoleculeOverlay.vue  新增：bbox 定位框层（复用 BlockOverlay 的定位换算逻辑）
    └── MoleculeDetail.vue   新增：单分子识别结果卡片（smi/esmi/markush/conf/状态）
```

### 4.1 store `viewer.molecules` 状态块

```ts
molecules: {
  status: "none" | "loading" | "done" | "failed" | "unavailable";
      // unavailable = 后端 molecular_status=none（服务未配置）或文档无分子结果
  error: string | null;
  data: DocumentMolecules | null;
  byImgPath: Map<string, MolecularFigure>;   // img_path → figure 反查索引
}
actions:
  loadMolecules()          // openViewer() 时并行拉取；失败不阻断查看器（分子层独立降级）
  refreshMolecules()       // 重新拉取（重跑后轮询）
  clearMolecules()         // closeViewer / 切换文档时清空
```

- **拉取时机**：`openViewer()` 与 PDF/layout 并行拉（`Promise.allSettled`——分子层失败不影响 PDF 渲染，独立降级显示）；
- **轮询**：`molecular_status === "running"` 时每 5s `refreshMolecules()`（与 `pollDocument` 同模式），至 done/failed 停止；`DocumentCard` 或弹窗顶显示"分子识别中 x/y"；
- **反查**：`BlockPopup` 打开图表块时以 `img_path`（`merged_img_path` 优先回退 `img_path`）查 `byImgPath` 拿该图 molecules。

### 4.2 `buildMoleculeContextNote`（摘要文本生成，用户确认的格式）

```ts
function buildMoleculeContextNote(figures: MolecularFigure[], imgPaths: string[]): string | null {
  // imgPaths = 本次添加到上下文的图表的 img_path 集合（1..N 张图）
  // 对每张图收集 status=recognized 的分子：
  //   "图中红色方框，编号为0的分子，smiles为C[C@H]1c2cccc…"，
  //   "编号为1的分子，smiles为CN(Cc1nc2cc…"
  //   （markush=true 的分子：smiles 之后追加"，esmi为<esmi 原文>"——R 基团标注只在 esmi 里）
  // 多图时每图一段（图间空行），无 recognized 分子 → 返回 null（不加 note）
  // detect_only / failed 分子不入摘要（无结构文本可引）
}
```

拼接示例（单图 2 分子，用户原文格式）：

```text
图中红色方框，编号为0的分子，smiles为C[C@H]1c2cccc(CCC(C)(C)O)c2C[C@H](CO)N1C(=O)Cc1c(Cl)cccc1Cl，编号为1的分子，smiles为CN(Cc1nc2cc(C(F)(F)F)ccc2[nH]1)C(=O)Cn1c(=O)oc2ccc(Cl)cc21
```

### 4.3 `contextPicks` 扩展（store 状态块，对既有结构增量）

```ts
contextPicks: {
  blob_ref: string; name: string; caption?: string; page: number; blockType: string;
  imgPath: string | null;          // 新增：图表的 merged_img_path / img_path（反查分子）
  moleculeCount: number;           // 新增：0 = 无分子（chip 不显示分子徽标）
}[]
// addContextPick 增补：解析 imgPath 并查 byImgPath 填充 moleculeCount
// send() 增补：
//   const noteFigures = picks.filter(p => p.moleculeCount > 0).map(p => p.imgPath!)
//   const contextNote = buildMoleculeContextNote(byImgPath 集合, noteFigures)
//   streamMessages(convId, content, imageBlobRefs, contextNote)   // API 增第 4 参
// 发送成功后清空（与 chips 同生命周期）
```

**API 层**（`api/client.ts` / `api/sse.ts`）：`streamMessages` / `sendMessage` 增可选 `contextNote` 参数，请求体加 `context_note` 字段。

### 4.4 `BlockPopup` 叠加与交互（分子层 UI）

```text
BlockPopup（图表块弹窗，已有）增强：
┌──────────────────────────────────────────────┐
│ 类型徽标 + caption/footnote（已有）            │
│ ┌────────────────────────────────────────┐   │
│ │  <img src=assets[img_path].url>          │   │
│ │  <MoleculeOverlay>                        │   │
│ │    └ 每分子一个 div：bbox×scale 定位      │   │
│ │       红色边框 + 角标"0"/"1"编号          │   │
│ │       click → MoleculeDetail 展示         │   │
│ │  <MoleculeDetail>（选中分子时）            │   │
│ │    └ smi（等宽字体可复制）/ esmi /        │   │
│ │       markush·sru 徽标 / conf / 状态     │   │
│ └────────────────────────────────────────┘   │
│ [复制] [添加到会话上下文]（已有）               │
└──────────────────────────────────────────────┘
```

- **bbox 定位**：与 `BlockOverlay` 同一换算（bbox 像素坐标 × 图片显示缩放比）——`MoleculeOverlay` 复用其定位逻辑，`pointer-events` 只在分子框上激活（不遮挡图表图片本身的交互）；
- **分子层独立于 variant**：分子 bbox 只在弹窗图（=送检图）上叠加，与主 PDF 视图（版面/原稿）无关；
- **status 渲染**：`recognized` 红实线框 + 黑编号角标；`detect_only` 橙虚线框（有框无结构）；`failed` 灰虚线；点击 `detect_only/failed` 时 `MoleculeDetail` 显示错误信息（如实展示，不掩盖）；
- **空态**：`molecular_status` 非 done 时弹窗顶部显示状态条（"分子识别中 (3/17)" / "分子识别失败：原因" / "分子识别未配置"），叠加层不渲染。

## 5. 分阶段任务清单

### 阶段 1（本期验收范围）

| # | 任务 | 验收 |
|---|---|---|
| 1 | types + `api/client.ts`（`getDocumentMolecules` / `rerunMolecules` / streamMessages 增 `context_note`） | `vue-tsc` 通过；错误转 `ApiError` |
| 2 | store `viewer.molecules` 状态块（并行拉取 / running 轮询 / byImgPath 反查 / 独立降级） | 拉取失败不阻断查看器；轮询停止条件正确 |
| 3 | `lib/molSummary.ts` 摘要生成（§4.2 格式 + markush 附 esmi + 多图分段） | 单测式手动核验：2 分子输出与用户示例逐字一致 |
| 4 | `contextPicks` 扩展 + `send` 注入 `context_note` | §6 清单 8–10 |
| 5 | `MoleculeOverlay` + `MoleculeDetail` + `BlockPopup` 集成 | §6 清单 1–7 |
| 6 | `DocumentCard` 最小重跑入口（parsed 且 molecular failed/none 时显示"重跑分子识别"） | 触发 rerun + 轮询恢复 |
| 7 | 构建验收 + 文档（CODEMAP、根 CHANGELOG） | `npm run build` 通过；文档与实现一致 |

### 阶段 2（可选增强，本期不做、不描述为已有）

- `crop_blob_ref` 子图缩略展示于 `MoleculeDetail`；
- 重跑完整管理 UI（进度条 / 批量 / 失败重试列表）；
- 分子层 SSE 实时推送（配合后端 P2）。

## 6. 手动验收清单（真实样例：17 图论文）

1. 打开查看器（`molecular_status=done`）→ 点开 Figure 1 图表块弹窗：图上 2 个红框 + 编号 0/1，位置与实际两个分子结构精确重合（与 demo 标注图一致）。
2. 点击分子框 0 → `MoleculeDetail` 显示 `smi=C[C@H]1c2cccc(CCC(C)(C)O)c2C[C@H](CO)N1C(=O)Cc1c(Cl)cccc1Cl`（LY3154207）、`markush=false`、`conf=0.95`。
3. 点击分子框 1 → ASP4345 的 smi 展示；两分子可复制（smi 文本）。
4. 检索一个 `molecule_count=0` 的图表（如纯示意图）→ 无叠加框、无状态错误（空结果是正常态）。
5. `detect_only` 分子（若样例中有）→ 橙虚线框；点击显示失败原因（识别失败：HTTP …）。
6. 右键 Figure 1 →"添加到会话上下文" → chip 显示"▣ 文档 P1 · 图像 · 2 分子"徽标 → 发送消息"对比图中两个分子的骨架差异"：
   - 请求体 `image_blob_refs` 含图表 blob_ref 且 `context_note` = 用户示例格式文本（Network 确认，逐字含"图中红色方框，编号为0的分子，smiles为…"）；
   - 模型回答**引用两个 SMILES 并对比骨架**（识别信息真实进入了上下文）；
   - 聊天气泡只显示用户原文（"对比图中两个分子的骨架差异"），**不含** context_note 大段文本。
7. 不添加图表直接发消息（纯文本 / 仅本地附件）→ 请求无 `context_note`，行为与现状一致（回归）。
8. 多图添加（2 张有分子图）→ `context_note` 两段（图间空行分隔）；其中一张无分子 → 只输出有分子的那段。
9. 无分子图表添加（`molecule_count=0`）→ 不生成 `context_note`（`image_blob_refs` 照发，仅无文本注入）。
10. 发送失败恢复 → chips 与 note 一并保留可重试（与既有恢复语义一致）。
11. `running` 状态时打开查看器 → 分子层不渲染 + "分子识别中 x/y"状态条；5s 轮询至 done 后叠加层出现。
12. 刷新页面重开查看器 → molecules 重新拉取（不做前端缓存，权威在后端）。
13. `npm run build` 通过。

## 7. 已知边界（写入 CODEMAP §8，不说成已实现）

- 分子层依赖后端流水线结果：`molecular_status=none`（服务未配置）或 `failed` 时叠加层不可用（状态条如实显示原因）——查看器本身不受影响（独立降级）。
- 摘要文本基于 `recognized` 分子（`detect_only`/`failed` 无结构文本不入摘要）。
- `markush` 分子附 `esmi` 原文（含 `<sep>` 标记与 R 基团标注）——不展开为具体分子（Markush 替换是后续能力）。
- 前端无自动化测试（验收靠构建 + §6 清单）。
- 阶段 2 能力（子图展示 / 重跑管理 UI / SSE 推送）未实现。

## 8. 实现记录（2026-12-02，阶段 1 全量落地）

### 交付物

- `src/types/index.ts`：`MolecularStatus` / `MoleculeInfo` / `MolecularFigure` / `MolecularTree` / `DocumentMolecules`；`Document` 与 `WorkspaceDocumentSummary` 补 `molecular_status` / `molecular_error`。
- `src/api/client.ts`：`getDocumentMolecules` / `rerunMolecules` / `sendMessage` 增可选 `contextNote`；`src/api/sse.ts`：`streamMessages` 增可选第 5 参 `contextNote`（请求体条件携带 `context_note`）。
- `src/lib/molSummary.ts`（新建纯函数）：`buildMoleculeContextNote(byImgPath, imgPaths)`——recognized 分子按用户确认格式生成，`smiles` 取 `smi ?? esmi` 兜底，markush 附 esmi，多图段间空行，无 recognized → null。
- `src/stores/app.ts`：`moleculesStatus/Error/Data` 状态族 + `moleculesByImgPath`（computed 反查）+ `pickMoleculeCount`（实时派生）+ 5s 轮询（`running` 时，请求序号防切文档竞态）+ `ContextPick.imgPath` 扩展 + `send()` 内生成并注入 note + `rerunMolecules`（202 后轮询 `GET /documents` 至终态刷新侧边栏）+ `molecularRerunning` 互斥。
- `src/components/MoleculeOverlay.vue`（新建）：bbox **百分比定位**（`bbox / figure.width|height`，不依赖 img 加载时序与 resize）；红实线（recognized）/ 橙虚线（detect_only）/ 灰虚线（failed）+ 黑底白字编号角标；仅框上激活 pointer-events。
- `src/components/MoleculeDetail.vue`（新建）：图片容器底部中央卡片（不跟随框，防小图溢出）；smi 等宽可复制、esmi/markush·sru 徽标/置信度；`detect_only`/`failed` 如实显示失败原因；Esc 优先于弹窗关闭。
- `BlockPopup.vue`：图表图片外包 `mol-figure-wrap` 挂 Overlay+Detail；弹窗头分子状态条（idle/loading/running x/y/failed/none/error 各态文案）。
- `Composer.vue`：chip 追加 ` · N 分子` 徽标（`pickMoleculeCount` 实时派生，0 不显示）。
- `DocumentCard.vue`：分子状态徽标（workspace 摘要快照）+「重跑分子识别」按钮（parsed 且 none/failed 时显示）。
- 后端补丁：`workspace_dict` 文档摘要补 `molecular_status` / `molecular_error`（DocumentCard 数据源，避免 N+1 请求）。

### 实现裁定与规划差异

1. **bbox 百分比定位**替代规划的"复用 BlockOverlay 定位逻辑"（后者是 PDF 点×zoom；弹窗图片是 CSS 自然缩放，百分比不依赖加载时序与 resize，更稳）。
2. **`moleculeCount` 不入 `ContextPick` 存储**：改为 store 实时派生（`pickMoleculeCount`），消除 running 期间快照过期问题。
3. **`smiles` 取 `smi ?? esmi` 兜底**：后端 recognized 只保证 esmi 链非空，`smi` 理论可为 null（规划未写）。
4. **补后端 `workspace_dict`**（规划未覆盖）：否则 DocumentCard 徽标/重跑判断需对每个任务额外 `GET /documents/{id}`。
5. **MoleculeDetail 固定底部中央**（非框旁跟随）：防小图/边缘溢出。
6. **重跑轮询走 `GET /documents/{id}`**（`to_dict` 已含状态）：与查看器的 `GET /molecules` 轮询独立、各取所需。
7. **`ContextPick.imgPath` 存解析出的完整路径**：`images/` 中间产物（不在后端送检集合）自然查不到分子 → 摘要如实不含，无需特判。
8. **null 守卫**：检测失败图 `width/height=null` 且 `molecules=[]` → 叠加层不渲染（后端契约，规划未写）。

### 验证

- `npm run build`（vue-tsc + vite）通过（74 modules → 同量级，pdfjs chunk 警告为既有边界）。
- 后端补丁：ruff/mypy 全绿，全量 pytest 274 项通过（+1 断言：workspace 详情摘要含分子状态）。
- 真实样例手动验收（§6 清单 13 项）待浏览器联调执行：Figure 1 双红框重合、点击分子 smi=LY3154207/ASP4345、`context_note` Network 逐字验证、气泡原文回归、running 状态条轮询。
