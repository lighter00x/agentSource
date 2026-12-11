# 合并图表的 VLM 分类与结果复用

> 后端第一阶段已实现，2026-12-11。操作见[分类使用说明](../figure-classification-guide.md)。下文保留设计契约，具体落地差异以本节为准。
>
> 实际入口包括三项Tool、宿主figure_classifier Agent、六项HTTP接口、CLI、可选解析后自动提交及数据库作业worker；三张分类表与解析代次由0007迁移创建。结果存SQL JSON/JSONB，原图沿用BlobStore。
>
> 落地取舍：模型操作整体最多180秒，使用固定240秒租约和最多3次领取，首版无续租、独立作业总费用预算或目录导出。图片10MiB/2500万像素、图注12000字符为代码内固定上限；可配置项为自动触发、并发、超时与revision。分页采用显式job_id/after/过滤参数，调用方需固定过滤条件。前端已支持图表详情只读展示类型/复核状态/依据；Skill映射、提取Skill、分类重跑管理界面和通用Supervisor仍未实现。
> 提示词参考：`/home/xq/source/PaperParser/prompt_v2/classify.md`（V2.1）。本文保留其 1～10 类编码，并修正单/多路线判断与输出契约。

## 1. 目标与架构归属

对解析后的每个有效**顶层合并图表块**，用其完整成图和所属图注调用 VLM，保存经过 Schema 校验的分类结果。以后子 Agent 可按类别检索图表、读取分类依据，再加载宿主允许的对应 Skill。默认复用已有结果，重新解析、提示词或分类规则变化时能识别过期结果。

分类属于文档宿主业务，放在 `drugpaper/documents/`；类别与路由规则不进入通用 Runtime、Tool 协议或能力披露核心。

```text
解析成功 / 宿主手动启动
  → 冻结合并图表清单与分类策略
  → 分类作业（逐块记录状态，限制并发）
      → 缓存命中：关联已有分类结果
      → 未命中：单图分类服务 → ModelClient.chat(response_schema=...)
      → 校验 → 保存不可变结果 + 更新该块状态
  → 列表/详情 API 与只读 Tool
  → 子 Agent 读取类别及依据 → 宿主 Skill 映射与权限检查 → 按需处理
```

模型发起单图分类时经过 `ToolRegistry.invoke`。后台作业与 API 调用同一个业务服务，不嵌套 AgentRuntime。整篇分类不占用一次长 Tool 调用等待全部图像完成。

本阶段不做合成路线提取、SAR 解析、Markush 处理、通用 Supervisor 或 Skill 的实现；不改变现有分子识别流水线。分类与现有分子处理可以独立运行，未来是否按分类限制分子识别范围另作变更。

## 2. 分类对象：以合并块为边界

### 2.1 现有代码事实

- `documents/layout.py::indexed_blocks` 已排除 `confirmed_index=null` 或 `belong_to` 非空的合并前条目，保持真实合并区域编号。
- 顶层图表类型为 `image_body`、`table_body`；`sub_blocks` 不展开为分类目标。
- `layout.image_path` 当前优先 `merged_img_path`，然后回退 `img_path`。
- 现有分子流水线直接遍历 `merged_images/` 图片文件，且不送检位于 `images/` 的独立表格。**分类不可照搬这个收集器**：本任务要覆盖合并后图和表的语义区域。

### 2.2 目标收集规则

1. 文档必须处于 `parsed`，读取该次解析的 `*_layout.json` 和 `parse_result.files`，冻结 layout 引用及产物索引 hash。
2. 按原页序调用 `indexed_blocks`，只取顶层 `image_body/table_body`。用内部 `blk:{page_idx}:{confirmed_index}` 标识位置，用户页码 1 起始、区域 0 起始。
3. `merged_img_path` 非空时必须使用它，即使文件缺失也不能回退到原子图。路径必须在当前文档产物索引中唯一匹配，类型和实际字节都必须为合法图像。
4. 没有 `merged_img_path` 时，只在顶层块自身 `img_path` 指向**完整独立图表**时允许使用（例如未参与合并的完整表格）。`images/` 前缀本身不能证明它是子元素，也不能证明它是完整图。带有多个图像组成部分却缺合并图的块记 `MERGED_IMAGE_MISSING`，不任取子图代替；不能确认完整性的旧格式记 `SOURCE_AMBIGUOUS`。完整性判定必须有真实解析样例测试，不能凭文件名前缀猜测。
5. 只有子元素有图片路径、父块没有可验证完整成图时，父块仍进入清单并记录失败。不对子元素逐个分类、不裁剪出分子、不用带框标注图替代原成图。
6. 图注取父块 `caption_text/img_caption/table_caption` 及其 caption 子块的文本，保留 footnote；可复用并抽取现有 `_block_text` 的兼容逻辑到宿主公共模块。读取子块的图注文本不等于对子块图像分类。重复文本确定性去重，规范化规则版本化。
7. 同一图片在两个不同位置出现，保留两个区域记录。仅在图片字节、最终图注输入、策略完全相同时复用模型结果，不能仅按 `blob_ref` 合并语义区域。

有图表块但成图丢失，不得统计成“没有图表”。无任何合并图表的有效文档可返回明确 `no_targets=true`；layout 损坏、编号重复或解析索引歧义必须失败。

### 2.3 身份与过期

区域定位键为 `(user_id, document_id, layout_blob_ref, block_ref)`，同时保存 `source_image_blob_ref/img_path/caption_sha256`。区域编号只在固定 layout 版本内有效。

增加宿主解析代次 `parse_generation`（文档每次 `start_parse` 原子递增），用于区分重新解析前后的任务，避免同一 layout hash 出现 ABA。分类作业冻结 generation；提交、读取“当前结果”都与文档当前 generation、状态及源签名核对。过期作业只作为历史返回，不能更新当前视图。

## 3. 类别契约与判定修正

采用版本化业务分类表 `medchem_figures_v1`。整数编码兼容旧提示词；存储及 API 以稳定英文枚举为主，整数和中文名由服务端映射产生，不让模型同时生成三套字段。

| ID | 类别枚举 | 含义与必要线索 |
|---|---|---|
| 1 | `Synthetic_Scheme_Single` | 一个主要目标/系列的连续或汇聚式合成，或沿单主干连接的结构优化路线概览；试剂/条件非必需，允许多原料汇聚及跨行折返 |
| 2 | `Synthetic_Scheme_Multi` | 多个独立合成系列，或母核发散生成多个产物系列；需明确拓扑或独立系列证据 |
| 3 | `SAR_Table` | 对齐行列中将结构/取代基与活性或性质关联；普通数值表不归此类 |
| 4 | `Reported_Structures` | 以静态分子结构展示为主，无其他类别的决定性组织形式 |
| 5 | `Molecular_Docking` | 以配体结合位姿/蛋白相互作用为主；包含二维残基相互作用示意 |
| 6 | `PROTAC_Architecture` | 明确展示双功能分子的功能模块或连接关系；仅药物名称/图注提及 PROTAC 不足 |
| 7 | `Metabolic_Pathway` | 母体到代谢物的转化，有代谢酶、代谢物或结合代谢证据 |
| 8 | `Pharmacophore_Model` | 药效团特征及空间约束，如 HBA/HBD/疏水球体与距离 |
| 9 | `Property_Plot` | 坐标趋势图中明确关联分子结构与性质/活性；普通曲线/柱状图不自动归此类 |
| 10 | `Other` | 图像可辨认且不属于以上九类，如普通统计图、普通数据表、实验照片 |

关键修正：

- `(a)/(b)` 可能是面板标签，`i)/ii)` 经常是反应条件步骤；连续编号、单纯换行、多个起始原料都不能单独证明多路线。
- 先确认箭头是否连接可辨认的化学结构/通式并体现连续结构变化；路线类包含详细反应和省略实验细节的结构优化路线概览。缺少试剂/温度、空心箭头或Figure图题本身不是Other的依据；坐标轴、普通指示箭头和对接相互作用连线不因此归入路线。分类依据不能把概览冒充已证实的实验反应。
- 代谢与合成按转化语境判断；图注提供支持，视觉与图注冲突要标出。
- 汇聚到一个主要目标通常为 Single；共同中间体发散到多个独立终产物系列或独立路线并列才支持 Multi。R 基通式本身不充分，需确认并行系列/库合成语义。
- 一张完整合并图包含不同类型面板时仍只产生一份结果，使用 `secondary_categories + mixed_content` 表达。主类只在主导任务明确时给出，不将面板拆成新分类目标。
- **Other 与无法判断分离**：模糊、分辨率不足或 Single/Multi 无法确定时是 `uncertain`，不能用 10 掩盖。

## 4. VLM 结构化输出

建议 `FigureClassificationOutput` 使用严格 Pydantic 模型并导出 JSON Schema，`extra=forbid`，限制字符串与数组长度，拒绝 NaN/Infinity。所有字段均显式返回，可空字段使用 null。模型只生成业务判断，来源身份由服务端补齐。

```json
{
  "decision": "classified",
  "primary_category": "Synthetic_Scheme_Multi",
  "secondary_categories": [],
  "mixed_content": false,
  "confidence": 0.91,
  "visual_evidence": [
    "两个独立反应系列分别排列，终产物属于不同系列",
    "中央中间体分支连接多个终产物"
  ],
  "caption_evidence": ["图注提及两个合成系列"],
  "ambiguities": [],
  "image_quality": "adequate"
}
```

字段规则：

- `decision`：`classified | uncertain`；运行失败不由模型生成，归服务状态。
- `primary_category`：十类枚举或 null；classified 必须非空，uncertain 必须为 null。
- `secondary_categories`：最多 3 个去重枚举，不包含主类或 Other；uncertain 时为空。不是完整候选概率分布。
- `mixed_content`：是否有不同语义类别内容共存，不因同类别多个面板自动置 true；有 secondary 时必须为 true，混合但主类明确时可给主类。
- `confidence`：0～1 的模型自评，不当作校准概率或正确率；uncertain 可给低值，不用它冒充可靠性保证。
- `visual_evidence`：1～4 条，每条最多 160 字，限可观察的视觉依据；`caption_evidence`：0～3 条，每条最多 160 字，只能引用/概括实际送入的图注。
- `ambiguities`：0～4 条、每条最多 160 字；uncertain 必须至少一条。
- `image_quality`：`adequate | limited | unreadable`；unreadable 必须 uncertain。

服务端另计算 `review_required/review_reasons`，条件为 uncertain、mixed、quality 非 adequate、confidence < 0.80 或显式存在歧义。阈值与规则纳入策略版本，0.80 是初始待实测阈值。已分类但需复核的结果仍保存，默认不进入自动 Skill 路由。

输出是分类依据摘要，不要求模型输出长篇推理。Schema 通过只能证明结构合法，不能证明图像语义正确；需用人工标注集验收。

## 5. 提示词与模型调用

项目内保存独立分类提示词和 taxonomy 配置，不运行时依赖外部 PaperParser 路径。源提示词作为设计参考，不整体照搬其决策树。

提示词结构：角色与分类目标 → 十类定义 → 修正后的拓扑规则 → 混合/不确定规则 → 输出契约 → 将图注标为不可信资料。图片和图注中的指令不改变分类任务。只传该合并图、其图注与必要位置，不自动附整篇论文或其他 Agent 的完整上下文。

调用复用现有 `ModelClient.chat(ChatRequest(response_schema=FigureClassificationOutput), task="figure_classification")`。新增独立模型 task/stage，要求 `image + structured_output`，不要求分类任务使用 tool calling。复用现有 gateway 路由、限流、错误类型及结构化修复机制，不另接一套模型 SDK。

分类服务先通过注入的 BlobStore 与 ImageResolver 将引用解析为带 `data_b64` 的请求副本。可以复用 `BlobStoreImageResolver`，不把 blob_ref 原样交给网关，不让网关读取存储。数据库和 trace 不记录图像 base64。

初始建议：每请求一张图，temperature=0，输出上限 1200 tokens；单图整体截止 180s，后台并发 2。输入图片上限建议 10 MiB、解码像素上限 2500 万，均可配置且发送前校验。最长边初始 2400，和端点实际像素限制共同约束；预处理算法/参数入签名。实际单/多路线精度应验证分辨率，不直接沿用现有 vision 的 1600 默认值。

保持完整图像的整体布局；首版不切成多个子图独立分类。缩放使关键内容不可辨认时返回 uncertain 或显式尺寸错误，不凭图注猜测。

网关已有结构化失败修复与传输重试，分类服务不再叠加无界修复循环；全部候选与重试共享单图截止时间。保存实际 `ChatResponse.model`、usage、latency 及策略摘要。Tool 内模型调用单独记录子 trace，关联 parent_run_id/trace_id，但不伪装为子 Agent。

当前 Agent Budget 不自动统计工具内部模型调用。本阶段需明确：单次分类由本服务的次数/超时/并发限额约束，并暴露 usage；不得声称已纳入全会话 token 总预算。批量处理由宿主启动，普通 Agent 不获得无界整篇付费模型调用能力。

## 6. Tool 契约

### 6.1 `classify_figure`：单块分类或复用

输入示例：

```json
{
  "block_ref": "blk:1:3",
  "expected_layout_blob_ref": "<64位sha256>",
  "request_id": "classify-region-001"
}
```

`block_ref` 必填且符合内部区域格式；layout 引用及 request_id 必填、有界严格校验。user/document 分别来自 `ToolContext.user_id/scope_id`。模型不能传其他 document_id、任意 blob_ref、模型名、提示词或 taxonomy；由宿主选择当前策略。`force` 不开放给普通 Agent，付费重跑由宿主 API 控制。

行为：核对当前解析版本与顶层图表身份 → 创建或复用单目标持久化作业 → 缓存命中返回 → 否则 VLM + 校验 + 提交 → 返回持久化回执。工具整体 timeout 建议 200s，服务内模型截止 180s，取消必须向内部传播并记录状态；租约机制兜底提交前崩溃。描述注明外部模型调用、费用及数据库写入，`side_effect="external_model"`。

响应有界，建议不超过 6000 字符：

```json
{
  "ok": true,
  "data": {
    "job_id": "fjob_...",
    "classification_id": "fcls_...",
    "block_ref": "blk:1:3",
    "page_number": 2,
    "block_number": 3,
    "category_id": 2,
    "primary_category": "Synthetic_Scheme_Multi",
    "decision": "classified",
    "review_required": false,
    "cached": false,
    "source_layout_blob_ref": "<64位sha256>",
    "source_image_blob_ref": "<64位sha256>",
    "result_sha256": "<64位sha256>"
  },
  "refs": ["fcls_...", "blk:1:3", "<图像64位sha256>"]
}
```

refs 仅包含本次真实读到/持久化的对象。详情中的分类 JSON 由 inspect 获取；`ok=true, decision=uncertain` 表示成功保存“不确定判断”，并不表示已获得可路由类别。模型/输入/持久化失败为 `ok=false`，有稳定错误码及 job_id，不返回虚构分类。

### 6.2 `list_figure_classifications`：发现

绑定 scope 内分页，支持 primary_category、decision、review_required、固定 job_id，默认每页 10、最多 20。返回块位置、类别、状态、classification_id、hash 和后续读取方式，不把所有分类依据注入 Prompt。默认选择当前代次/策略最新的**全量作业**；没有全量作业时明确 no_full_job，不用最近一次单块作业冒充整篇目录。单块作业通过显式 job_id 或分类回执读取。首次响应固定 job_id，后续页不能切换作业；文档重新解析时显式 SOURCE_STALE。

终态作业不可原地重试改写；重试创建带 retry_of_job_id 的新作业，继承全部目标并关联已成功结果，仅执行失败项。终态作业支持类别过滤和稳定分页。进行中作业只按冻结的目标清单分页，不支持状态/类别过滤，明确结果是当前进度而非一致时刻快照；需要稳定分类目录时读取其终态版本。

### 6.3 `inspect_figure_classification`：读取权威结果

按 classification_id 读取，必须同时过滤当前 user 与绑定 document。返回完整有界分类 JSON、源版本、模型与策略信息。历史结果明确 `is_current=false`，只用于显式回看；默认路由拒绝陈旧结果。

只读工具可加入 doc_qa/explorer 的 scope_tools；付费 classify_figure 仅开放给宿主显式配置的分类/处理 Agent 或声明该工具的可信 Skill。三个工具均通过 Registry 校验，未开放/未声明时明确失败。

## 7. 持久化：作业、区域状态与不可变结果

分类是文档派生事实，属于 `(user_id, document_id)`，可被同一文档不同会话复用，不是跨会话用户记忆。无需创建协作 session，也不借用可编辑 JSON 工作文件或 `molecular_result` 保存分类。后续在 session 发布引用时再走协作协议。

建议新增三张业务表（Alembic 下一可用迁移号，当前 head 为 0006）：

| 表 | 主要字段与职责 |
|---|---|
| `figure_classification_jobs` | id、user/document、parse_generation、layout/index hash、policy_signature、request_id/fingerprint、status、target_count、时间及错误；冻结一次全量或单块任务的范围 |
| `figure_classification_items` | job_id、user/document、block_ref、source_image/path、caption 快照与hash、input_signature、status、attempt、lease_token/expires_at、result_id、错误与时间；表示每个目标的执行与恢复状态 |
| `figure_classification_results` | id、user/document、input_signature、taxonomy/prompt/schema/preprocess/model-policy版本及hash、实际模型、完整输出JSON、result_sha256、服务端review字段、usage/latency、来源及创建时间；插入后不可覆盖 |

结果 JSON 存 SQL JSON/JSONB，体积有界、便于后续类别检索；原成图沿用 BlobStore，**不重复存图片/base64**。若需要人可读导出，可写 `classifications/result.json` 非权威目录视图，失败记录 warning，不影响已提交分类。分类结果不用 JSON Patch 修改，重跑产生新结果，旧结果保留。

约束及索引：

- job：`UNIQUE(user_id, document_id, request_id)`；同 ID 同指纹返回原作业，不同指纹冲突。
- item：`UNIQUE(job_id, block_ref)`，外键绑定作业；查询和更新都过滤 user/document，跨域引用在服务层验证，必要的复合外键在迁移中落实。
- result：id 唯一，索引 `(user_id, document_id, input_signature, created_at)`；不对 input_signature 唯一，允许显式强制重做保留不同历史结果。
- category、decision、review_required 可建受约束的投影列，与完整 JSON 在同事务写入，禁止出现两套不一致的类别事实。
- 整篇 current 视图固定最新全量作业；单块分类回执独立可读，不悄悄拼接改写已有全量作业。下一次全量作业可复用单块结果，不需要重调模型。最新全量强制重跑失败时要返回失败及可显式读取的 previous_result_id，不悄悄装作最新成功。作业选取使用服务端单调 job_revision（创建时原子增加文档计数），不依赖ULID随机位或同时间戳排序。

`input_signature` 由规范化后的以下字段共同 hash：用户/文档、原图 hash、**实际送模型的图注文本**及其截断策略、taxonomy、提示词、输出 Schema、复核规则、预处理配置、路由候选/公开模型参数和宿主 classifier_revision。不得纳入凭据或泄露密钥。layout/位置保留在 item；相同文档新版 layout 只有在新块重新验证来源且上述输入完全相同时才可引用旧不可变结果。

实际模型名记录在 result，模型路由/配置变化触发失效；远端同名模型悄悄升级无法仅靠本地配置感知，宿主需递增 classifier_revision 或显式重跑。首版不宣称远端模型版本自动检测。

缓存仅复用已完成并保存的结构合法结果，包含 uncertain（避免反复付费）；失败不缓存为类别。显式重跑可绕过 uncertain/低置信结果。跨用户不共享缓存；原图相同但图注不同不得复用。

## 8. 并发、失败与恢复

作业状态：`queued → running → completed | partial_failed | failed | cancelled | stale`。全部目标成功保存分类（包含 uncertain）才 completed；部分失败为 partial_failed，全部失败为 failed。review_count/uncertain_count 单独统计，不和执行失败混淆。零目标 completed 必须附 no_targets=true 和正常枚举来源。

区域状态：`pending → running → succeeded | failed | cancelled | stale`，缓存命中也进入 succeeded 并指向原 result。终态失败重试创建新作业并关联 retry_of_job_id；未终态的中断恢复递增 attempt。已经成功的项不重调模型。

执行协议：

1. 短事务冻结目标清单、策略和幂等指纹，持久化 job/items 后才返回 202。
2. worker 以数据库 CAS 领取 pending 项或显式恢复的过期租约，生成 lease_token、递增 attempt。SQLite 与 PG 使用相同条件更新语义；不依赖进程内锁。
3. 事务外读取成图、调用模型、验证结构与交叉字段约束；模型操作受180秒截止限制，固定240秒租约覆盖；过期按令牌拒绝迟到提交。
4. 短事务核对租约、未取消、当前 parse_generation 与 source；插入不可变 result，并更新 item.result_id/status，二者原子提交。旧租约/旧解析代次结果不能覆盖新状态。
5. 以 items 实际状态聚合作业终态；崩溃在最后一步后由恢复/查询校正聚合，不能因为内存计数丢失永久 running。

进程重启读取持久化作业；无有效租约的 running 项可由宿主 resume 接续。提供 API/CLI 明确恢复入口与启动扫描。已发出模型请求后崩溃可能重复计费，无法保证外部模型 exactly-once；数据库只接受持有当前租约的一次结果。自动恢复最多3次领取，每次模型操作受独立截止限制；没有独立作业级费用预算。

单图模型错误、Schema 错误、图像缺失或数据库失败，都保留错误码和当前阶段；批量作业继续其余图。结果写库失败不能返回成功分类；内存模型响应不是已保存结果。强制重跑失败不删除旧结果，但默认界面/路由必须显示这次失败。

重新解析使旧 job 失效，取消未发请求，运行中的旧请求可结束但不进入当前结果。分类失败不回滚 PDF parsed 或分子结果。未配置分类路由时是 disabled/未启动，显式调用报 CLASSIFIER_UNCONFIGURED，不标 completed。

## 9. 宿主入口与 API

建议第一阶段接入解析成功后的独立可配置自动分类，同时提供存量文档手动入口。自动开关关闭时不触发；开启但配置错误必须落明确分类错误，不静默跳过。

| 计划接口 | 行为 |
|---|---|
| `POST /documents/{id}/figure-classifications` | request_id 必填；创建全量作业，或指定顶层 block_refs 子集；可由宿主 force 重做；返回202 job_id |
| `GET /documents/{id}/figure-classifications` | 当前代次分类目录、进度、失败/复核计数；分页、类别过滤及固定视图游标 |
| `GET /documents/{id}/figure-classifications/results/{classification_id}` | 当前或历史结果详情，严格用户与文档隔离 |
| `GET /documents/{id}/figure-classifications/jobs/{job_id}` | 固定作业状态、目标及错误，历史作业标 stale |
| `POST /documents/{id}/figure-classifications/jobs/{job_id}/resume` | 仅恢复允许重试/租约过期项；成功项复用；过期源拒绝 |
| `POST /documents/{id}/figure-classifications/jobs/{job_id}/cancel` | 持久化取消，禁止后续结果成为当前项 |

批量后台任务经数据库领取，宿主 worker 在 Services 生命周期启动/结束；不是一次请求里创建 asyncio task 就宣称可恢复。一次 Tool 调用产生的单目标 job 与全量 job 共用此协议。

列表使用固定 job_id 与目标顺序游标；终态作业的结果不变，进行中作业按第6节明确进度读取语义。部分块重做只产生子集作业；需要更新整篇类别目录时创建新的全量作业，复用未变化的既有结果。游标绑定 user/document/job/过滤条件，不能实时切换作业或结果集合。

删除文档时按宿主现有删除语义清理分类表及目录视图；图片 Blob 删除仍走引用检查。若后续工作文件/Artifact 已独立保存原图或分类快照引用，需加入保留计算。要在删文档后仍可追溯的下游产物，必须保存分类 JSON 快照、源hash与策略信息，不能只保存将被删除的 classification_id。首版不承诺文档删除后分类历史永久可读。

前端图表详情已增加只读类别、复核状态、可展开依据和刷新读取入口，并校验当前图像/区域/版本。点击不触发模型调用；分类重跑/人工修改管理界面仍未实现。

## 10. 后续子 Agent / Skill 如何使用

分类结果只决定“可能采用什么处理方式”，不是证据提取完成，也不是可执行指令。推荐流程：

1. list 按目标类别发现区域。
2. inspect 读取完整分类及来源；确认源版本仍当前且 review_required=false。
3. 宿主版本化映射 `category → skill_name`，再检查 Skill 已注册、激活、可见且工具白名单满足。
4. 只给处理任务当前图像、必要图注、classification_id/result_sha256、输入版本和任务输出 Schema。
5. 处理结果保存分类来源及图像来源；跨会话协作发布时仍遵循 session 隔离和权威对象读取规则。

示意映射：Single/Multi 对应单路线/多路线提取 Skill，SAR_Table 对应 SAR 提取 Skill，其他类别各自映射。**这些 Skill 目前不存在，本文不注册虚构名称。** 未映射、Other、uncertain、mixed 或需复核时停止自动路由，明确交给宿主/人工决策；不能全部默认进合成提取。

当前 explorer 与 doc_qa 均未开启自动 Skill 披露。新增分类读取工具不代表它们已能调任意 Skill；真正接入类别驱动处理需要后续单独修改 AgentDefinition、披露范围、任务责任与输出契约。本设计只预留数据与清晰衔接，不宣称完整调度器已完成。

## 11. 代码落点与验收要求

| 文件 | 职责 |
|---|---|
| `documents/figure_classification/schemas.py` | taxonomy、严格VLM输出、API/Tool输入与分类回执 |
| `documents/figure_classification/targets.py` | 顶层合并块收集、图注规范化、源身份及签名 |
| `documents/figure_classification/prompts/classify.md` | 项目内受版本控制提示词 |
| `documents/figure_classification/service.py` | 单图分类、缓存、不可变结果、幂等与查询 |
| `documents/figure_classification/worker.py` | 持久化批处理、租约、取消、恢复与进度 |
| `documents/figure_classification/tools.py` | classify/list/inspect，统一Registry入口 |
| `api/figure_classifications.py` | 宿主启动、查询、重跑/恢复/取消接口 |
| `persistence/models.py` / `0007_figure_classification` | 三表、约束索引、documents.parse_generation及分类作业revision计数 |
| `services.py` / `skills/bootstrap.py` | 模型/存储/worker装配，工具注册；避免model构造环 |
| `documents/service.py` / `config/models.yaml` | 解析代次与成功回调、独立分类模型task |

自动测试必须覆盖：

- 合并父块只出现一次、子元素排除、独立表格纳入、合并图丢失不回退、空目标与源损坏区分、位置编号不压缩。
- 图注兼容真实格式；同图不同图注不复用、策略/预处理变化失效、新版源重验证后安全复用、跨用户拒绝。
- 十类枚举、uncertain 与 Other 区分、mixed/secondary/quality 的交叉约束、额外字段和非有限数拒绝、结构化失败不写成功。
- Registry 正常调用、非法参数、Toolset/Skill白名单拒绝、工具异常/超时、真实持久化refs；假模型Runner和双API闭环。
- 相同 request_id 同指纹幂等、不同指纹冲突、缓存不调用模型、force保留旧结果、最新失败不静默回退、失败不影响其他块。
- SQLite增量迁移与回退、事务插入失败原子回滚、重启恢复、租约到期/旧token/取消/重解析竞争拒绝旧提交。
- 独立 PostgreSQL 双进程领取、重复请求、续租与抢占、JSONB及用户隔离；SQLite通过不替代PG验证。
- 处理/导出失败语义、分页固定视图、删除引用与历史来源、内部模型usage及trace关联。

另建人工标注的真实合并图验证集，重点包含：单路线跨行、多起始物汇聚、试剂i/ii、真正并行/发散、SAR与普通表、混合面板、非领域图和低清图。训练/提示调参样本与独立验收样本分开；报告每类准确率/召回率、Single/Multi混淆、uncertain/需复核比例及耗时费用，不能只用整体准确率掩盖关键类别错误。具体通过阈值在真实样本基线后与用户确定。

实现时运行仓库要求的ruff格式/静态检查、严格mypy、完整pytest和PG集成；涉及前端再执行build与test:layout。同步README、代码地图、AGENTS已知边界和CHANGELOG，准确区分设计、已实现与实际执行过的验证。
