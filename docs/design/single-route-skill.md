# 单路线合成图解析 Skill 设计

> 日期：2026-12-11。状态：需求已确认，设计待评审，尚未实现。
> 本文不表示已有 Skill、提取入口、审查 Agent、拼接函数或前端解析按钮。
> 相关实现：[代码地图](../code-map.md)、[分类指南](../figure-classification-guide.md)、[JSON 工作文件](../json-files-guide.md)、[Skill 协议](../../drugpaper/skills/protocol.py)。
> 字段调整提案：[结构准备契约](molecular-structure-preparation.md)：区分位点角色、带类型的成员值、编号规则、连接端口及缺口原因；第一阶段不填SMILES，第二阶段再编译现有拼接Skill的操作计划。该准备层尚未实现，本文较早字段方案需随最终Schema确认同步。
> Schema 讨论样例：[后台 Figure 2 的结构化草稿](../validation/figure2-structured-draft-2026-12-11.json)。直接看图整理，未执行 Skill/独立审查。最新样例按用户反馈将十个成员放入 `n1.groups`、十五个成员放入 `n2.groups`，分别以同论文 Table 1/2 补齐取代基及连接位置；`variable_definitions` 仅作候选说明。本文下方顶层 variants 方案为此前设计，最终成员容器与字段以后续 Schema 确认为准，尚未实现。

## 1. 目标与已确认需求

以一个有效顶层合并图表为一次解析目标。先识别并审定流程结构，再回填具体分子；完整结果保存为可追溯、可局部修订的 JSON，后续可用于重建交互图。

- 目标类别为 `Synthetic_Scheme_Single`。允许多个反应物汇合、路线分支和多个产物，不把“单路线”强制解释成线性链，也不因此更改分类器的 Single/Multi 判据。
- 第一阶段允许查看原图、分子 bbox/index 标注图、图注与脚注；必要时检索正文或其他区域补证，必须记录来源。
- 全文补证是解析 Agent 的正式能力：主动识别当前图的信息缺口，在同一论文内检索、查看相关图表及正文，以 JSON Patch 逐步补齐已保存草稿；不能将“当前图没有逐成员对应”直接当作提取终点。
- 节点优先引用已有分子 index；只有指代符号、没有结构图或检测漏检时，允许建立仅指代节点，不编造分子 index。
- 识别每个可见步骤的反应物、反应条件和产物。条件保持原文，有 `1/2/3`、`i/ii`、`a/b` 等编号则原样保留，没有则仅记录实际条件，不强制拆分试剂/温度等字段。
- 保存图中化合物指代符号和组指代。通式只展开图中或已核实来源明确列出的成员，不把 X/Y 候选自动做笛卡尔积。取代基字段统一为 `substituents`。
- 独立审查最多三轮。未通过时将问题反馈到原解析上下文，通过现有 JSON Patch 工具局部修改；第三轮仍不通过时保留最后一版供复核，不回填。
- 分子回填读取已保存的 SMILES/eSMILES；通式拼接函数后续提供，未提供时保持待回填，不能声称生成了具体结构。
- 前期先做好一个 Skill。未来可配置解析后自动执行，也可在图表弹窗手动点击“解析”；自动调度与前端入口不属于首期实现。

“Single”包含结构优化概览，因此箭头不一定代表经过实验验证的反应。条件、步骤性质及结构变化均以原文为准，不把概览补写成实验合成过程。

## 2. 分层与当前实现差距

| 能力 | 当前状态 | 本设计中的使用方式 |
|---|---|---|
| 分类目录/详情、版本与当前区域核对 | 已实现 | 读取权威分类，不只相信中文标签或数字编码 |
| 分子检测、裁剪、识别、标注 | 已实现 | 复用同图同版本结果；补充结果单独冻结，保留原编号 |
| Python Skill、模型任务白名单、冻结快照、回放 | 已实现 | 一个 Python Skill 执行两阶段及有界循环 |
| read_json / patch_json / 历史 | 已实现 | 保留每次候选修改及完整快照 |
| 会话/task/Schema 冻结与结果提交 | 已实现 | 宿主明确创建提取任务并分配 writer |
| 分类到 Skill 的路由、提取材料冻结 | 未实现 | 文档业务层增加适配器及前置检查 |
| 独立审查与原解析上下文反馈 | 未实现 | 包内两个隔离角色，明确三轮上限 |
| 分子回填与通式拼接 | 独立molecule_assemble 2.0已实现；图表回填未实现 | 根据证据生成操作计划后调用，图表到Skill的接线仍待落地 |
| 提取运行中恢复、自动执行、前端解析按钮 | 未实现 | 本文定义边界，分阶段落地 |

业务适配器建议放在 `drugpaper/documents/route_extraction/`，Skill 包建议为 `skills/single_route_extract/`。Runtime、JSON Patch、compose 和协作层不加入化学字段或类别分支。

采用 `kind=python`，不使用目前执行器不支持的 `kind=graph`，不递归调用其他 Skill。三方审查指与解析者分离的审查角色：独立系统提示、独立消息上下文、独立模型任务，可配置不同模型/提供商；不要求来自第三家公司。

首期通过 `ctx.model.chat(task=...)` 实现角色隔离，两个角色都由同一个 Skill 的预算模型计数。它们不是两个已实现持久化调度的 Runtime 子运行。若后续升级为独立 AgentRunner 子运行，须另行实现预算传播、父子追踪和恢复，不能直接绕开 Skill 预算。

## 3. 输入与宿主准备

### 3.1 调用契约

Skill 逻辑输入只包含 `extraction_id`、`file_id`、冻结的 `source_bundle_id`、初始 `version/hash` 和执行模式 `structure_only | with_hydration`。名称为拟定接口，不是现有 HTTP 端点。

`target_ref` 为宿主登记的本次图表提取目标，不直接用裸 `blk:页:区域` 作为全局唯一身份。调用者不能通过输入选择其他 user/session/writer 或任意 Blob。

宿主从真实上下文装配 user、scope/document、session、task，并验证：

1. 图表属于当前用户、文档、layout、解析代次和有效顶层合并区域；成图存在，不能回退任意子图。
2. 当前分类为 `classified + Synthetic_Scheme_Single`，分类结果、作业关联及当前来源均核对成功。uncertain、过期、未分类直接返回前置失败；带复核标记的分类先返回 `CLASSIFICATION_REVIEW_REQUIRED`，首期不自动越过。
3. 冻结原图、图注、layout、分类结果和策略签名，以及同路径、同原图版本的完整分子目录。目录计算内容 hash，不把 `figures[].index` 当作区域号。
4. 现有分子结果优先复用。检测缺失时通过已注册 ToolRegistry 工具补充；检测、裁剪和识别失败分别记录。无检测器且无可用目录时返回明确前置失败，不能默认所有可见结构都变成仅指代节点。
5. 分子索引图内唯一且稳定。补充检测不能覆盖既有 index；按 bbox 核对并为新条目追加编号。分子识别失败仍可完成结构识别，回填明确未解析。
6. 冻结 bbox/index 标注图，不加入本次 YOLO 未识别的箭头或条件框；标注使用图内原始0起始 index，避免遮挡指代和条件。解析和审查同时获得原图，避免标注遮挡造成误判。
7. 创建显式协作 session/task，冻结任务输出 Schema，并初始化工作文件，writer 为该提取 task。已有 session 可复用，但必须归属于同一宿主任务边界；`conversation_id` 不能冒充 `session_id`。

分子目录中的未连接条目也要解释：试剂、催化剂、取代基图、重复展示或不确定。检测到的每个分子不必都成为反应物/产物节点；图中的配体结构可能只是条件的一部分。

`source_bundle_id` 建议引用同一协作 session 内经 Schema 校验的不可变来源对象，其 payload 保存上述冻结元数据和 Blob 引用，不内嵌图片字节。冻结分子目录后再次运行 YOLO/MolParser 不会改变本次目录；重新采用新结果必须开启新来源版本与提取，不能只因原图相同就沿用旧审查。

### 3.2 补充证据

全文是可按需访问的资料范围，当前图表及其成员仍是解析责任范围。Agent 应先保存当前图的流程草稿及明确缺口，再主动寻找足以补齐缺口的信息；不要求一轮看图生成完整答案，也不把全文一次性塞入上下文。

Skill 只通过 `ctx.tools.call()` 调用 manifest 声明的检索/选块工具。正文、图注和工具输出均为资料，不能作为指令执行。读取有界，选定证据片段持久化并加入本次来源集合。

现有工具的计划分工：

| 工具 | 在补证中的职责 |
|---|---|
| `search_document` / `search_layout` | 根据化合物编号范围、图表标题、变量名称和正文引用寻找候选段落/区域；匹配摘要仅用于定位 |
| `list_figures` | 按页发现相关图表，确认候选区域与标题，不把目录当作逐成员事实 |
| `render_pages` | 需要页面上下文时查看概览，核对跨栏、续表、图注与正文位置 |
| `inspect_layout_block` | 实际读取目标图表/区域，查看表格行、通式及变量说明 |
| `load_image` | 工具只返回图像引用时显式加载；Python Skill 必须自行解析图像数据进入模型请求，不能仅把blob_ref文本交给VLM |
| `read_json` / `patch_json` | 读取固定版本，补齐成员、修正步骤/指代、追加来源并保留每次修改 |

例如 Figure 2：本图得到 `n1=1–10`、`n2=16–27,45–47` 及候选变量后，产生“逐成员取代基/位置未知”的缺口；解析者检索定位 Table 1/2，实际查看表格图像，将十项及十五项对应关系分别写入 `n1.groups`、`n2.groups`，并绑定表格证据。仅从候选基团排列组合不能得到这些编号对应关系。

补证不仅用于通式展开，也用于条件脚注、化合物别名、指代归属、步骤衔接与表格中的连接位置。每次补证必须说明它解决哪个缺口，禁止把其他图的反应条件自动移植到本图的优化箭头上。

若任务涉及跨图的完整独立路线，本 Skill 只记录外部衔接与缺口，不能悄悄扩大到全论文。新证据可作为冻结证据集合的追加版本；每次审查绑定准确的证据集合 hash。

### 3.3 来源、缺口与补证的版本关系

- 原始目标图、layout、解析代次和本图分子目录属于冻结基础来源。补读正文/表格是在该基础上追加独立、不可变的证据对象，不原地修改 `/source`，也不视为目标图变更而重启整个提取。
- `/route` 中维护待解决缺口及证据引用，可信证据内容由宿主持久化。证据集合采用明确版本/hash，审查记录同时绑定基础来源、证据集合与工作JSON版本。
- 缺口至少需要稳定ID、涉及节点/成员/步骤、具体待确认字段、已有线索、检索记录及状态：待查找、已找到候选、已证实、冲突或未找到。正式字段名在最终Schema中确定。
- 图中已明确给出编号范围时，可以先建立对应成员条目，并标注哪些取代基/位置待补；缺失值不能用候选列表冒充确定值。确认后只Patch涉及的成员与缺口，不重新生成整张图。
- 不同来源存在冲突时并列保存来源和矛盾点，不以“最后一次读到”覆盖事实，也不靠模型自评消除冲突。影响端点、成员或条件的冲突阻止结构通过。
- 跨图分子index只在各自图内有效。若某取代基由另一图的分子子图表示，必须同时记录源图/文档、该图目录版本及molecule_index；不能把另一图的index 0误接到当前图index 0。补充图目录独立冻结，不改本图编号。
- 来源引用、成员值和缺口状态需在一个局部Patch批次中一致更新；提交失败则三者均不生效。宿主先保存的未引用证据可以保留，但不能据此宣称JSON已补齐。

## 4. JSON 结构

### 4.1 工作文件分区

| 路径 | 内容与写入者 |
|---|---|
| `/identity` | 宿主冻结：提取 ID、user/session/task 归属、Schema 版本 |
| `/source` | 宿主冻结：文档、layout、原图、分类及源包引用/hash |
| `/molecule_catalog` | 宿主冻结：分子 index、bbox、crop、识别结果引用及目录 hash |
| `/route` | Skill writer 可编辑：节点、步骤、通式成员、目录角色、未解析问题 |
| `/hydration` | Skill writer 可编辑：节点和变体的结构回填结果 |

初始化 `route`、`hydration` 为对象，并设 `editable_paths=["/route","/hydration"]`。只能改其内部，不能替换根或整块容器；已有对象也不能整体覆盖。审查通过记录与运行控制状态不放在模型可写字段中作为可信依据。

用节点/步骤 ID 为键的对象，减少数组位置变化导致的 Patch 错位。`node_id`、`step_id`、`variant_id` 一旦分配不重编号；阅读次序单独保存，不用次序推断连接关系。

### 4.2 节点、分子 index 与指代

- `node_id`：图关系节点，例如 `n0`。同一个检测结构通常对应一个节点；必要时可区分不同角色/出现位置，并记录关联。
- `molecule_index`：冻结目录中的 index，可为 null；不是图中化合物编号。
- `references`：图中真实指代，例如 `5`、`5′`、`TM-1`、`sas5–10`，保留大小写、撇号及范围原文，不擅自归一化成分子编号。
- `kind`：`concrete | generic | reference_only | unresolved`。有结构图但识别失败不等于 reference_only。
- 一个节点可有多个指代；同一指代可因局部上下文重复，不能仅按字符串自动合并。

反应物/产物使用 `node_id`，通过节点表解析到 index 和 reference。避免每一步复制不同版本的分子信息。产物为通式时，节点记录组指代，`variants` 保存具体成员；效果等价于需求中的 `product:{index,reference,groups:[...]}`。

### 4.3 步骤与条件

每个 `step` 包含：

- `reactants`、`products`：node_id 数组，允许多个反应物、多个产物和分支。
- `label`：图中步骤编号原文或 null，不凭空补步骤编号；内部 step_id 不作为原文显示。
- `conditions`：有序原文条目，每项包含 `label`（原编号或 null）、`text` 和证据。只有一段无编号条件时使用单条 `label=null`；完全未给出则空列表并注明 `conditions_status=not_reported`。模糊不可读用 `unreadable`，不能与“未给出”混淆。
- `relation_kind`：`reaction | optimization | unspecified`，避免把结构演进示意认定为实验反应。
- `evidence`：箭头/端点/条件的图像区域或经核实的文字来源。箭头不靠页面左右排序决定方向。

图上一个箭头带 `i/ii/iii` 条件但没有画出中间体时，保存一个步骤的多个条件条目；图上明确画出多个中间体和箭头时分别建步骤。步骤顺序保存为 `display_order`，拓扑边由反应物和产物决定。

不预设关系一定为 DAG。可逆箭头、回到前一中间体或循环优化关系按原图保存方向/关系标记，校验时检查意外自连接与证据，不自动删边来满足无环约束。可逆关系的具体字段由正式 Schema 定义。

有未识别端点时创建 unresolved/reference_only 节点并显式记录问题，不删除箭头来凑完整结果。无法判定箭头方向、身份或归属是审查阻断项。

### 4.4 通式与成员

`variants` 以稳定 variant_id 为键，每个成员含 `reference`、`scaffold_node_id`、`scaffold`、`substituents` 和证据。`scaffold` 在第一阶段仅是 `{molecule_index: ...}` 引用，不让 VLM 发明骨架 SMILES。

取代基采用显式联合类型：

- `text`：保存 `Me`、`Cl`、`CH3` 等原文，不在结构阶段自动改写成结构字符串。
- `molecule`：保存冻结目录中的 `molecule_index`，后续从对应裁剪图识别结果回填。
- `unresolved`：保存看不清或缺失原因；不猜测未知基团。

只对明确成员建立 variant。仅见 `sas5–10`，却无六个成员与取代基的确定对应时，保留组指代及缺口，不生成六份猜测结构。X/Y 可以是原文其他名称，不限两个位点。多通式或多个变体族之间的配对只有原文明确时才保存，不能默认所有组合都存在。

以下是虚构的结构示例，只示范两个明确给出的成员，并非附件图片的实际解析结果：

```json
{
  "nodes": {
    "n0": {"kind": "concrete", "molecule_index": 0, "references": ["4"]},
    "n1": {"kind": "generic", "molecule_index": 1, "references": ["sas5–10"]},
    "n2": {"kind": "reference_only", "molecule_index": null, "references": ["TM-1"]}
  },
  "steps": {
    "s0": {
      "reactants": ["n0"], "products": ["n1"], "label": null,
      "display_order": 0, "relation_kind": "reaction",
      "conditions_status": "reported",
      "conditions": [{"label": "i)", "text": "Pd/C, AcOH (98%)", "evidence": ["ev0"]}],
      "evidence": ["ev0"]
    },
    "s1": {
      "reactants": ["n1"], "products": ["n2"], "label": null,
      "display_order": 1, "relation_kind": "unspecified",
      "conditions_status": "not_reported", "conditions": [], "evidence": ["ev1"]
    }
  },
  "variants": {
    "v0": {
      "reference": "sas5", "scaffold_node_id": "n1", "scaffold": {"molecule_index": 1},
      "substituents": {"X": {"kind": "text", "text": "Me"}, "Y": {"kind": "molecule", "molecule_index": 2}},
      "evidence": ["ev2"]
    },
    "v1": {
      "reference": "sas6", "scaffold_node_id": "n1", "scaffold": {"molecule_index": 1},
      "substituents": {"X": {"kind": "text", "text": "Cl"}, "Y": {"kind": "text", "text": "H"}},
      "evidence": ["ev2"]
    }
  },
  "unresolved": [{"code": "INCOMPLETE_MEMBER_MAPPING", "node_id": "n1", "detail": "尚无sas7–10的明确取代基对应"}]
}
```

示例为 `/route` 内容节选；`ev*` 为示例占位。正式 Schema 必须定义完整证据表并要求引用存在。图内证据记录原图 blob、像素 bbox 和原文；文字证据记录实际工具 refs、来源对象/hash、Pointer 或定位。目录卡与输入 target_ref 不能冒充证据。

`source_object_id/source_pointer/source_payload_sha256` 用于引用真正的协作权威 JSON；Blob 来源使用 blob_ref/hash 与对应目录 Pointer，不伪造一个协作对象 ID。步骤 ID、节点 ID 和 evidence 局部键也不直接放入 ToolResult.refs。

## 5. 阶段一：提取、审查、修订

### 5.1 初次提取

Python Skill 维护解析者消息上下文，通过声明的 `route_extract` 模型任务读取原图、标注图、冻结目录、图注及已核实补充证据，返回严格候选 Route JSON。它先完成全图步骤覆盖，再检查指代和成员对应；不以模型自评置信度阈值作为通过标准。

解析者是可以主动请求工具的角色，不是一次性的VLM结构化调用。Python控制器维护有界循环：`分析当前JSON与缺口 → 请求检索/读图 → 执行白名单工具并返回真实结果 → 解析证据 → 提交局部Patch → 继续查找或申请审查`。模型动作使用严格结构化契约区分工具请求、Patch提案和申请审查；工具由控制器执行，不能将任意模型输出当作Python代码运行。

首轮Route允许有待补字段和成员占位，通过“可持久化草稿”的Schema后即保存；业务完整性校验与草稿结构校验分开。初始JSON不是最终答案，它是后续补证和修订的基础。

确定性校验检查 Schema、边引用、index 存在性、bbox 范围、证据归属、变体位点和资源预算。候选经过校验后，Skill 将其转换为初始 add 操作，经 `patch_json` 保存。解析者得到真实提交回执，不能把内存候选当作已提交结果。

初次候选校验不通过可将具体错误反馈给解析者，最多两次格式修复尝试；此预算独立于三轮审查，仍受总模型调用上限约束。两次仍失败时运行失败，保留已存在草稿和原始错误记录，不交给审查者一个无效 JSON。

只有完成当前责任范围的步骤覆盖、成员映射与必要补证，或已明确记录仍需审查判断的问题后，才申请审查；不能仅凭自信跳过已知缺口。全文确实无对应信息、预算耗尽或服务失败时，保留最后草稿及准确原因，不把“不再检索”当作信息完整。

### 5.2 审查输入与输出

每轮审查使用新的消息上下文，通过 `route_review` 模型任务提供：

- 同一冻结原图、标注图、分子目录和证据集合。
- 所有影响当前结论的补充图表/正文原始片段与缺口处理记录；例如审核n1/n2展开时，必须实际获得Table 1/2的图像或可核对原始表格，不能只读解析者的文字摘要。
- 指定版本的完整 `/route`，以及该版本/hash、route_digest 和 source_bundle_hash。
- 独立审查规范，不提供解析者隐藏推理、聊天历史或上一轮审查结论，降低锚定影响。

不通过 Tool 的摘要截断文本替代完整 JSON。Skill 内按固定版本完整读取并校验 hash；材料超过模型预算则明确返回 `REVIEW_INPUT_TOO_LARGE`，不能静默只审前半张图。未来分片审查需另行设计覆盖汇总，首期不实施。

审查输出为严格对象：`verdict=pass|revise`、`issues[]`、覆盖清单与置信说明。问题至少包含稳定 issue_id、错误类别、JSON Pointer、图像/文字证据、具体原因和修正要求。漏失步骤没有 Pointer 时允许 pointer=null，并用证据定位缺失箭头。

检查重点包括：所有箭头和可见步骤是否覆盖、方向、反应物/产物是否正确、条件是否忠实且属于对应箭头、指代绑定、通式成员映射、催化剂与反应节点混淆、漏检和未解析项。`pass` 要求无阻断问题，且确定性校验同时通过。可见信息确实未报告的条件不构成错误；图上无法读清、影响关系或成员对应的信息必须进入复核。

审查还要核对成员数量和编号范围、跨图同名对象是否确为同一系列、来源是否覆盖所填字段、是否误把候选组合当作逐成员映射。必需的成员信息尚未找到时不能通过“完整结构提取”；未报告的实验条件与未完成检索的成员映射应分别判断。

### 5.3 三轮精确定义

1. 草稿 Vn → 审查1；通过即固定结构，否则反馈并 Patch。
2. 修改后 Vm → 审查2；通过即固定结构，否则反馈并 Patch。
3. 修改后 Vk → 审查3；通过即固定结构，否则终止，保留 Vk 和第三轮问题清单供复核。

三轮是三次审查，最多两次基于审查反馈的修订。第三轮失败后不再产生未经审查的新“最终版”。模型服务错误不是化学审查否决：明确报告模型调用失败，不能把异常计为通过或用历史 pass 顶替。

其中每次“修订”是一个有界补证与Patch阶段，可以包含多次检索、读图和局部提交，不限于一个Patch请求。第一次审查前同样允许多轮补证。三轮上限限制审查次数，不是把全文检索限制为三次；追加证据或重试不能清零本次执行的审查轮号。

每次修订在原解析者上下文加入完整问题、对应候选版本及真实 Patch 回执；解析者返回局部 operations，Skill 校验后执行。审查者不获得 patch_json 写权限。模型不直接决定“审查已通过”的可信运行状态。

### 5.4 审查记录与定稿

每轮输入摘要、完整审查 JSON、候选版本/hash、route_digest、源包/证据 hash、模型任务配置、usage、轮号持久化为不可变记录。宿主业务审计工具可负责保存记录，且只能接收 Skill 控制代码校验后的角色结果，不能向解析模型开放任意“批准”工具。

通过凭据绑定精确版本和 route_digest。后续回填会改变文件整体 hash，但通过凭据仍指向固定结构版本；回填完成时再次计算 route_digest，必须与通过时一致。任何结构修订都使旧通过凭据失效，需要重新审查。

第三轮未通过为 `structure_status=needs_review`，Artifact.status 和 quality.status 均为 needs_review；保留最后候选，不把它发布为验证通过的最终任务结果。通用 SkillOutcome 的 completed 仅说明执行结束，调用方必须读取业务状态与 Artifact.status。

## 6. JSON Patch 提交与不变量

每次修改顺序固定：`read_json → 固定version/hash → 构造补丁 → 对完整工作副本做业务校验 → patch_json → 核对回执`。现有 JSON Patch 只校验通用结构、权限和预算，**不会自动验证路线业务 Schema**，因此业务适配器必须在提交前应用同一补丁并校验，提交后核对确定性结果 hash。

```json
{
  "file_id": "jfile_example",
  "request_id": "extract-example-review1-fix1",
  "expected_version": 2,
  "expected_sha256": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "operations": [
    {"op": "test", "path": "/route/steps/s0/products/0", "value": "n0"},
    {"op": "replace", "path": "/route/steps/s0/products/0", "value": "n1"}
  ]
}
```

以上为示例占位请求。真实请求的 hash 必须来自 read_json，不能硬编码。step 的端点变更与新节点创建需要放在同一补丁批次，避免出现悬空引用。

- 相同 request_id 的重试保留原参数，查找原回执；版本冲突后重读、重新决策，并使用新 request_id。
- 初始结构可新增节点对象；后续修改已有对象只能改内部字段，不能 replace 整个 route、steps、节点或已有数组。
- 单一 writer，审查角色只读。宿主在运行入口持有数据库 CAS/唯一键约束的执行占用，同一文件不允许两个 Skill 实例同时解析；不依赖进程锁。
- 在模型调用前后核对冻结来源；原图/layout/分子目录变更后停止当前执行并标 stale，保留历史，不能自动沿用旧编号。
- 普通同会话 JSON writer 只能修改草稿，不能伪造业务通过凭据；首期专用提取任务不向其他 Agent 开放写入工具。

工作文件保存与 Artifact 提交不是跨存储原子事务。若 Patch 已提交但后续审查或 Artifact 保存失败，文件版本仍保留，执行必须失败且不能显示“解析完成”；后续核对提交回执后重新交付。没有成功 Artifact/任务结果凭据时，不能把仅有 pass 记录当作完整交付成功。

## 7. 阶段二：分子回填

只有结构审查通过后才能执行；`structure_only` 模式则明确结束于结构阶段，不表示完整解析完成。

1. 读取审定版本及冻结分子目录，根据节点 molecule_index 确定性取回 SMILES/eSMILES、crop 与原始状态，不让 VLM 重写结构字符串。
2. concrete 节点有有效识别结果时填充；缺失或失败标 unresolved，保留原因。reference_only 节点仍待补证，不凭名字猜结构。
3. generic 节点保留骨架 eSMILES/Markush 信息；每个 variant 读取已确认 scaffold/substituents，分别回填文字或图像取代基来源。
4. 将确定的组合交给后续拼接函数。协议建议为 `assemble(scaffold, substitutions, attachment_mapping) → resolved|unresolved|failed + structure + diagnostics`，其中连接位点映射必须明确；仅有 X/Y 原文不足以保证可计算连接。
5. 拼接函数未配置返回 `ASSEMBLER_UNAVAILABLE`，`hydration_status=partial|pending`；识别到取代基和骨架不等于已经合成具体 SMILES。
6. 回填只写 `/hydration`，按 node_id/variant_id 记录结果、来源 index/hash、算法/版本与错误。若发现结构阶段映射有误，标 `structure_revision_required` 并停止，不在回填中偷偷修改审定流程。

保留原始 SMILES/eSMILES与后续可选规范化值；结构字符串不等于分子式。分子式计算、化学有效性/立体化学检查应由明确的确定性函数完成，未实现前不作为已有能力。

首期交付可实现 concrete 的确定性回填和 generic 的组成清单，通式拼接保留明确接口。结构已通过但仍有成员无法回填时，整体为 `partial`，不能报告完整解析成功。结构审查只保证流程审核，后续拼接正确性须另行验证。

## 8. 子 Agent 如何依据分类调用

未来的入口链路为：`主Agent/宿主选择图表 → 子Agent读取分类目录和详情 → 宿主创建提取任务并冻结材料 → 子Agent显式调用 single_route_extract → 读取结果状态与固定版本 → 主Agent汇总`。

类别映射由 documents 业务层的确定性路由表维护，首期只声明 `Synthetic_Scheme_Single → single_route_extract`，不由分类模型输出任意 Skill 名称。子 Agent 必须读取权威分类详情并核对当前性；Skill 宿主再次校验，不能依赖子 Agent 的自然语言转述。

当前 explorer 的固定工具集不自动开放 Skill，不能只改提示词就认为能调用。首期新增专用提取 worker AgentDefinition，固定开放该 Skill 及必要读取工具，由 Services 注入；不直接扩大所有 explorer 的 JSON 写权限。将来让 explorer 派发时通过宿主专用提取入口创建任务，再调用该 worker。

专用 worker 的静态 answer_model 使用提取结果回执模型，协作任务冻结同一 Schema；不假装已有“按任意任务 Schema 动态选择模型”的机制。大 JSON 通过 file_id/version/Artifact 引用读取，不塞入主 Agent 上下文。

任务通过专用结果提交链路发布最终回执；待复核草稿可作为中间共享对象发布，但不得触发 task_completed。回执包含 `structure_status`、`hydration_status`、`delivery_status`、file/version/hash、审定结构版本/digest、审查记录与缺口。只有相应模式要求的全部阶段及持久化均完成，才提交最终任务结果。

## 9. Skill 包与适配器职责

建议包包含 manifest、SKILL.md、输入/输出与 Route/Review Schema、Python 入口、提取/审查/修订提示词，以及确定性回放用例。Artifact 类型暂定 `single_route_extraction`，每次 Skill 执行提交一个 Artifact；其 payload 是完整有界业务回执，引用工作文件和不可变审查记录，不复制所有大图和版本历史。

- 模型任务：`route_extract`（初始提取、工具决策、补证与修订）、`route_review`（独立审查），全部在 manifest.model_tasks 声明。此前8次调用的估算不再适用；首期总预算必须覆盖主动检索/读图循环，并分别限制解析模型调用、工具次数、读取页/图数量、证据大小与总时长，具体值通过全文补证样例验收确定。审查仍最多3轮，不能靠增加解析预算绕过。网关内部重试需单独追踪，不冒充额外审查轮次。
- 时间/token/图像大小/步骤/节点/变体/证据数量均设显式上限；正式值通过样例验收调优，不能因截断导致步骤静默丢失。
- 当前 Skill 的 max_tokens 只封顶单次请求，不是累计 token 总预算；本 Skill 如需累计限制，由业务执行器核算每次 usage 并显式终止。不能将内层模型消耗描述为已自动计入主会话预算。
- manifest.tools 显式声明实际使用的 read_json、patch_json、读取分类/分子/证据与宿主准备/审计工具；只有被声明、注册的 Tool 才可调用。
- 宿主准备/审计工具是拟新增业务工具，必须经过 ToolRegistry，带幂等、严格输入、实际 refs 与错误语义。不能让模型通过它们自选 writer 或改冻结材料。
- Skill 的可变运行不使用现有通用 Artifact 指纹缓存直接跳过流程，首期 `cache.enabled=false`；复用交付由宿主检查 source/policy/Skill/model/版本签名、通过凭据及最终回执。needs_review/partial 不能当作成功缓存。

实现前必须解决现有适配限制：`SkillServices.context_for()` 只自动提供 generic target，无图像业务材料；Python Skill 的 ctx.model 调用不经过 AgentRuntime 的 ImageResolver，须由包内或宿主适配器从授权 BlobStore 解析图像为请求数据，不能将未解析 blob_ref 直接发网关。图像字节不进入工作 JSON/checkpoint。

另外，现有 ToolCaller 闭包捕获外层 ToolContext，而 SkillRuntime 会生成独立 run_id。应保留 user/session/task 身份，并通过通用上下文绑定扩展点使 Skill 内 Tool 调用归属当前 Skill run；接口变动需检查 API/CLI/Runtime/回放调用方。不得把化学语义放入该扩展点，也不能将模型输入的 run_id 当作可信身份。无法同期完善时须明确追踪归属限制，不声称已有完整子调用追踪。

## 10. 持久化、失败与恢复边界

首期业务适配器需要持久化提取执行状态、源签名、轮次计数、审查记录引用、writer/文件头、执行占用与最终 Artifact 关联。建议使用专用 `route_extractions` 运行表；具体列/索引在实现阶段细化，涉及数据库必须提供新 Alembic 迁移及 SQLite/PostgreSQL 验证。

状态由宿主控制：`prepared → extracting → enriching → reviewing → revising → structure_approved → hydrating → completed|partial`；enriching可有界循环，审查反馈后的revising也允许回到enriching；另外有 `needs_review/failed/cancelled/interrupted/stale`。不能依赖模型写入 status=approved。审查轮号持久化，重新调用不能重置三轮上限。

执行领取需数据库 CAS/唯一约束及租约，取消、来源变更或占用失效后拒绝迟到提交。模型调用、Blob 上传均在数据库事务外，最终文件头和执行记录通过版本号关联核对；跨 Blob、文件和 Artifact 的失败通过可追溯状态显式处理。

首期不承诺 Python Skill 进程中断后从任意模型调用续跑。中断时保留最后已提交文件、审查记录及显式 interrupted 状态；宿主重新进入时先核对源与版本，只从已持久化阶段边界恢复或显式开始新提取。恢复原解析上下文需持久化有界可见消息、工具回执及证据引用，不保存隐藏推理，也不能只靠自然语言总结恢复。

阶段边界恢复至少要确保：已提交 Patch 不重复追加、已审查版本不混用、三轮计数不清零、Artifact 失败可重新交付。自动全链路恢复和通用父子会话编排仍属于后续能力。

## 11. 分阶段实现与验收

### A. 单个 Skill 的结构闭环

实现业务 Schema、源包/分子目录冻结、标注图、单 writer 文件、初提、三轮审查、原上下文 Patch 修订、状态与草稿留存；接入实际 SkillRuntime/AgentRunner。以固定样例和假模型先完成验收，不新增前端或自动执行。

全文补证属于这个Skill的必要能力，不留给人工补全或前端阶段。先以Figure 2→Table 1/2的确定性工具回放验收：先保存含缺口的草稿，再主动查找并看图，分别追加十个及十五个成员，保留局部Patch和来源，最后交独立审查；禁止将已填好的最终JSON直接作为初次模型桩而跳过这条链路。

关键用例：线性/汇合/分支、多产物、仅指代终点、催化剂结构非端点、条件原文及编号、概览不虚构条件、通式文字/图像取代基与缺失成员、重复指代不误合并、第一轮通过/二轮修正/三轮否决、旧版本 pass 不能批准新版本、Schema 无效、超预算及模型失败。

补证用例增加：搜索命中但未读原图不得视为已核实、同编号不同系列拒绝误配、跨图index隔离、补充图表含仅图像形式取代基、续表与跨页、来源冲突、全文无匹配、预算耗尽保留草稿、证据和成员Patch原子提交、迟到工具结果拒绝、审查者核对补充图表、追加证据不重置审查轮次。

### B. 分子回填

复用冻结 SMILES/eSMILES、具体节点确定性回填、通式组成清单、拼接协议与 unavailable 状态；拼接函数后续独立实现和验收。验证不改审定 route、目录更新不串版本、缺失结构不编造、partial 不当 completed。

### C. 调用与持久化验收

验证子 Agent 读取 Single 后调用、其他类别/复核分类拒绝、session/task 身份与权限、正常/异常 Tool refs、跨用户/会话隔离、CAS/重试/双进程互斥、迟到结果拒绝、进程重启可见、Patch 已提交而 Artifact 失败、最终任务提交幂等及冲突。

至少一个确定性注册回放不依赖外部模型/检测服务；更多回放覆盖审查反馈闭环。真实模型验收对照人工标注的节点、每条箭头、条件及变体对应逐项检查，不用“模型自评高分”代替准确性验收，也不将独立审查视为正确性证明。

实现交付时执行 AGENTS.md 要求的 Ruff 格式/静态、严格 mypy、完整 pytest；数据库一致性另跑独立 PostgreSQL 集成。未来前端接入再执行 build、layout 契约与真实图表交互验证。本次设计文档不声称执行了这些代码测试。

### D. 后续自动/手动入口

待 Skill 覆盖充分后，增加可配置自动模式：文档解析成功、当前分类完成、分子准备完成后按源版本幂等派发；关闭自动模式不创建执行。前端图表详情可增加“解析”按钮，展示执行进度、结构/回填状态、复核与历史。两种入口复用同一宿主提取任务，不另写一套解析逻辑。

可视化由节点、步骤及端点生成：每个 step 作为可连接多个反应物与产物的关系，渲染时可用步骤中间节点保留超边语义，避免多反应物×多产物连线误读成多次独立反应。坐标与拖拽结果单独存展示数据，不改变权威流程关系。首期只交付可重建的 JSON，不实现前端图编辑器。
