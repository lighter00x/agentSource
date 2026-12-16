## [Unreleased] - 2026-12-15 · SAR 表 Markdown 预览

### 新增

- 图表弹窗按当前 `SAR_Table` 分类提供“解析结果”，展开后读取已导入的 OXR Markdown，渲染 Markdown 表格和经过安全重建的内嵌 HTML 表格，并显示初步解析待复核状态。
- 通过图表分类 API 导入和读取与当前分类及原图绑定的 SAR 表预览，沿用 Artifact 版本存储。见 [导入示例](docs/figure-classification-guide.md#sar-表解析预览)。
- 每份 PDF 使用通用 `figure_results/` 保存图表解析产物。SAR 表导入已接入该目录，按图像区域和版本保存 Markdown 与统一编号的 JSON。
- 单路线与多路线 Skill 提交后按冻结页码、区域和产物 ID 写出 `route_result.json`。可用 `export-route-results` 补写已有版本。
- 已配置的本地文档目录和 MinIO 共享相同的 `figure_results/` 路径。使用 `export-figure-results` 可补写两端的表格、单路线及多路线版本。

### 修复

- 图表弹窗仅对当前分类为单路线或多路线合成图的区域显示“流程解析”。
- 导入 SAR 解析结果时保存统一编号的 `content_list`。化学结构块按位置匹配后采用 PDF 分子编号和 bbox，其余块在最大分子编号后续编，保留表格内容和阅读顺序。

### 验证

- 后端全量 556 passed、4 skipped（未配置 PostgreSQL 集成测试连接），Ruff 格式与静态检查、严格 mypy 通过。前端 build、test:layout、test:route 通过。
- Chromium 使用真实 OXR Markdown 核对两表的行列渲染与 HTML 过滤，并通过隔离 API 模拟验证图表弹窗按点击读取、切换区域和暂无结果状态。
- 在实际 5174 前端验证单路线和多路线合成图显示“流程解析”，两张 SAR 表和普通图隐藏此区块，两张 SAR 表仍可展开 Markdown。
- 重导入两张真实 SAR 表后，OXR 结构块 1 均匹配到各自原图的 PDF 分子 0。实际 5174 前端每张表各显示一个分子框，后端接口仍返回同一份 PDF 分子目录。
- 两张真实样表的 `content_list` 中，母核块使用 PDF 分子编号 0，非结构块按原顺序编号 1 至 4。专项测试覆盖有未被 OXR 匹配的 PDF 分子时仍从最大 PDF 编号续编。
- 在服务器上验证两张现有 SAR 表按区域写入通用 `figure_results/` 目录，镜像文件内容与预览接口结果一致。专项测试覆盖落盘失败后的幂等重试。
- 已补写服务器既有 16 份流程图产物，无失败。当前单路线和多路线的本地文件均与线上结果一致。后端全量 557 项通过、4 项跳过，另分别验证两类流程图提交后均自动落盘。
- 已向 MinIO 补写 22 份表格和流程图产物版本，逐个读回 24 个文件并核对两端字节一致。重启后的 SAR 导入接口重试沿用原产物 ID，并验证 MinIO 与本地同时写入。

## [Unreleased] - 2026-12-15 · 流程图独立结构审查上限调整

### 变更

- single_route_extract 0.3.5 将单任务独立结构审查扩为最多五次有效结论，并同步产物 Schema。既有审查意见和已用轮次保留，格式检查独立计数。
- 已审查的取代基键在同一成员内按原意见改名时，核对冻结的审查快照后记录指针迁移。逐项答复和后续独立审查仍须满足新键的精确值及旧键已删除的要求。

### 验证

- 原第三页区域 1 任务从 V10 续跑，第 2 轮独立审查通过。V30 保存完成产物，15/15 成员有真实拼接报告；核对发现其中 4、8 的最终位点仍与原图有差异。[续跑记录](docs/validation/route-extraction-cost-2026-12-15.md#同任务续跑与五轮审查上限)。
- 全量 555 passed、4 skipped，Ruff 格式、静态检查及严格 mypy 通过。

## [Unreleased] - 2026-12-15 · 流程图 0.3.3 单次执行与按节点回填

### 变更

- 同一Skill执行完成拓扑、独立审查、按需补证与回填。GPT 消息先发送可复用的稳定指导、批准拓扑和原图，再发送当前节点、缺口和相关的图文材料。
- 带明确位点的冻结节点可由宿主提前准备确定性原子图。命中同一证据方案的待完成文字成员按节点自动组批，沿用工具与报告校验。
- 审查显式核对变量取值与真实枚举成员。完整工作JSON、历史报告、Schema 2.1、独立审查和兜底待复核语义继续适用。

### 验证

- 同一 GPT 端点从空白重跑第三页区域 1，草稿 V10 的拓扑与 V26 一致，15 个编号成员全部识别。首轮拓扑审查提出一项修订，后续请求被 GPT 端点策略拦截，未进入论文回填。两版前 17 次有效回执的输入 token 为 315,990 → 258,389。[复测记录](docs/validation/route-extraction-cost-2026-12-15.md#033-从空白重跑第三页区域-1)。
- 本地真实 worker 验证一份方案一次处理两个批准成员及中断恢复。全量 554 passed、4 skipped，Ruff 与严格 mypy 通过。

## [Unreleased] - 2026-12-15 · 流程图提取 0.3.2 模型成本精简

### 变更

- 解析模型可在最后一批结构 Patch 同时显式申请送审。保存后沿用独立审查和逐项问题门槛。常规回填满足原有来源、完整性和格式检查条件时由控制器自动完成提交。
- 回填主动按当前节点组装紧凑材料，保留全图轨迹、原始证据、最新结果和当前映射，旧工具结果按引用读取。减少提示词和工具结果重复，并保持原有 Schema 2.1 和 staged 策略。
- 不同路线共享原始骨架时按节点绑定保留各自映射。优先展开未尝试成员所在节点，避免先前失败使后续分支的细节持续被折叠。

### 验证

- 合成单路线和多路线真实模型 A/B 均交付匹配的图结构，并通过 1 次独立结构审查和 1 次格式检查。单路线调用 4 → 2、输入 token 18,559 → 6,137，多路线调用 6 → 3、输入 token 31,344 → 11,724。历史多路线状态本地对照的材料 JSON 字符 77,772 → 39,057。[验证记录](docs/validation/route-extraction-cost-2026-12-15.md)。
- 新版另以真实模型与本地 worker 完成合成图 2/2 成员回填并核对报告来源。全量 554 passed、4 skipped（未配置 `TEST_DATABASE_URL`）。Ruff 格式、静态检查和严格 mypy 通过。

## [Unreleased] - 2026-12-14 · VLM 最后兜底与三字段拼接备注

### 新增

- single_route_extract 0.3.1增加begin_assembly_fallback / infer_assembly动作。控制器核对全图常规处理、真实同源失败、调用计划错误和失败后的实际补证，最后才授权残留分子的知识推理；不以手写诊断跳过其他成员的常规尝试。
- 采用方案必须由真实拼接工具产出唯一具体且通过图验证的候选。兜底阶段读取报告只供查看，不能自动导入来绕过备注；已解决授权目标必须有匹配采用记录。结果与assembly_note（issue/reason/evidence_refs）原子写入hydration，恢复重放不重复执行成功worker；批准route和原始识别结构只读。
- 独立Schema2.1回填与导出适配保留2.0契约。推理结果始终needs_review；读取API及前端支持只读查看、节点/成员备注和无直接证据提示，show_route_graph仍拒绝冒充最终完成。

### 变更

- 新包auto_activate=false，通过注册回放后为staged。只读确认共享服务仍active 0.2.7，新候选0.3.1 staged且三项回放通过；未重启共享服务或激活新版本，旧冻结包与历史结果不变。宿主加载新依赖后显式激活，非通用跨run迁移。

### 文档

- 同步流程/字段/可视化设计、指南、README、AGENTS及前后端代码地图。[实施、启用方式与边界](docs/validation/route-vlm-fallback-2026-12-14.md)。字段保持最小三项，未新增独立化学审查或人工确认接口。

### 验证

- 最终全量552 passed、4 skipped（TEST_DATABASE_URL未设置）；Ruff格式/静态及严格mypy通过。前端build、test:layout、test:route和隔离浏览器检查通过。
- 确定性模型响应+真实本地worker验证正常失败、兜底成功、原子备注保存与中断幂等恢复，并拒绝绕过授权、伪造证据/成功和畸形参数。本次没有真实VLM/论文重跑，不宣称化学推理准确率。

## [Unreleased] - 2026-12-13 · 流程图 Skill 全流程汇总与 VLM 最后兜底设计

### 文档

- 汇总前阶段已经实现的单路线/多路线提取、全文补证、JSON Patch、独立审查、按 index 回填、确定性拼接、版本化产物与前端展示，并关联现有验收记录。
- 确认新增设计：先完成现有 Skill 可确定的回填/拼接及参数修正、常规补证，最后才对残留无法确定的分子使用 VLM 知识推理；方案仍需真实工具执行验证。
- 确认最小可选备注 `assembly_note: {issue, reason, evidence_refs}`；计划在 hydration 对应节点/成员保存，最终导出到该分子下，不直接改写批准的 route。同步后端/前端代码地图中的现状、待实现入口和复核边界。
- 新增[全流程与兜底设计](docs/design/route-extraction-workflow-and-vlm-fallback.md)。当时仅更新文档；该扩展现已在上方0.3.1条目实现，旧冻结包和历史产物未修改。当时的542 passed/4 skipped为前阶段验收，不是该次文档变更的新结论。

### 验证

- 检查本次新增的 20 个本地文档链接；备注示例 JSON 可解析且仅含已确认三字段；核对当前 Hydrated 尚无 assembly_note，Skill 版本仍为 0.2.7 / 2.0.1。文档变更未重跑代码测试或真实模型。

## [Unreleased] - 2026-12-13 · 第三页区域1真实回填完成

### 修复

- single_route_extract 0.2.7统一结构审查及最终完成的成员要求：已批准not_required的未枚举通式可保留原文变量域，编号系列仍要求完整展开，避免所有已要求成员成功后仍错误标记partial。
- 相同动作、参数和错误连续三次时明确停止为needs_review并保存工作，不再反复消耗整批动作额度；缺request的拼接调用提示显式request={}或request.adaptation。
- molecule_assemble 2.0.1支持通用单端口卤代甲基缩合式、Unicode下标及既有O/S前缀组合，按H及卤素数验证价态，未知/非法写法明确拒绝。非特定图表逻辑，历史冻结版本不覆盖。

### 验证

- 真实Agent/Skill回填第三页区域1：11节点、5步骤、15/15编号成员拼接成功，最终V26及Artifact completed；1轮结构审查、2轮格式检查。原V17和论文/识别/Figure2数据不变，未声称第二阶段独立化学审查通过。
- 后端542 passed、4 skipped（未配置PostgreSQL集成环境）；Ruff格式/静态、严格mypy和前端test:route通过。实际5174弹窗及独立链接显示最终图、成员8结构正常。

### 文档

- [完整运行、修复与最终结果](docs/validation/scheme1-backfill-completed-2026-12-13.md)，同步指南及已知边界。同owner人工续跑/显式兼容版本迁移不代表通用跨run接管已实现。

## [Unreleased] - 2026-12-13 · 单图多路线流程与工作结构预览

### 变更

- single_route_extract 0.2.5统一单路线/多路线中间流程：覆盖全图独立路线、分支和共享中间体，结构审查通过后逐节点、逐成员回填；回填前坚持真实index占位，之后按冻结目录读取已保存的SMILES。
- 回填输入超过既有上限时按当前节点投影，保留全图连接和工作队列，通过read_json/read_route_material按需取权威片段；只影响模型输入，不修改原始JSON、审查摘要或历史产物，仍超限明确失败。

### 修复

- 图表详情可读取最新绑定工作头的index结构预览及阶段/批准/中断状态，不再因尚无最终Artifact而隐藏已保存流程。校验用户/会话/任务、冻结来源及版本；不以旧成功结果掩盖最新工作。
- 前端复用通用节点图渲染预览、展开成员与条件，明确标注非最终交付；终止状态停止轮询。show_route_graph及独立产物链接仍只接受严格校验的最终Artifact，无Figure编号分支。

### 文档

- 同步Skill/解析提示、设计、指南、代码地图、README及AGENTS边界；新增[实际前端与工作结构验收](docs/validation/route-workflow-preview-2026-12-13.md)。0.2.5冻结快照与磁盘hash一致，历史版本不覆盖。

### 验证

- Ruff格式/静态、严格mypy通过；全量pytest 533 passed、4 skipped（未设置TEST_DATABASE_URL），冻结后确定性回放与预览边界5项再次通过。前端构建、test:layout、test:route通过。
- 实际5174前端第三页区域1显示V17的11节点/5步骤及成员/index详情，拖拽不改JSON；Figure2原有最终图和独立链接回归通过。原始文档/分子/Figure2数据hash不变。本次无真实模型调用，不宣称多路线化学回填端到端通过。

## [Unreleased] - 2026-12-13 · Skill调用契约、审查一致性与GPT请求亲和

### 修复

- 通用SkillTool保留必填参数/Artifact供值的Schema选择并前置校验，错误有界且保持Schema失败语义。流程准备返回skill_call模板；0.2.4在任何业务读取/模型调用前拒绝target_ref与inputs.file_id错绑，不生成错位Artifact。
- 新版ConsistentReview用精确expected_value/expected_exists、历轮要求账本及带新原始证据的显式撤回，拒绝无变化意见、无依据反向要求与pass静默放弃旧要求；无效回执不扣正式三轮额度，仍受调用/动作/时间预算约束。旧Review及历史包兼容保留。
- 亲和开关不进入业务缓存身份，避免默认新字段使既有分类任务误判失效；未重写旧分类或hash。

### 新增

- GPT限定会话亲和：实际选中openai族gpt-*且request_affinity=auto时，发送稳定session-id/thread-id及prompt_cache_key；支持none关闭，其他模型及回退候选不自动发送。身份按用户/会话/线程隔离，不修改共享客户端全局头。
- Usage增加真实cached_tokens及reported标志，Responses记录实际SDK发送的身份字段；Agent trace、Skill metrics/检查点保存每次模型耗时、身份与缓存观测。不新增整次模型调用硬截止时间。

### 文档

- 新增[机制设计](docs/design/model-request-affinity.md)、[实际复测记录](docs/validation/scheme1-route-contract-affinity-retest-2026-12-13.md)与真实V17；同步指南、设计、代码地图、README和已知边界。0.2.4完整冻结hash已比对，0.2.3提前冻结的开发快照不覆盖。

### 验证

- 全量pytest 527 passed、4 skipped（未设置TEST_DATABASE_URL）；Ruff格式/静态及严格mypy通过，无数据库Schema迁移。
- 真实GPT重复小请求：第二次2048/2115输入token命中，9.30秒→2.52秒。0.2.4真实复测目标绑定正确、1轮结构审查通过，进入回填；随后因85000字符输入门槛中断，保留V17，无最终Artifact，未冒充端到端成功。原始文档/分子/Figure2数据hash未变。0.2.5增加回填上下文按需投影及前端工作进度；历史失败口头回执不改写。

## [Unreleased] - 2026-12-13 · 多路线流程图入口与真实运行测试

### 修复

- 真实测试第三页区域1时，Agent在prepare_route_extraction收到CLASSIFICATION_NOT_ELIGIBLE，未进入Skill。修复准备工具与Skill仅接受单路线的限制，均接受已核实的Synthetic_Scheme_Single/Synthetic_Scheme_Multi，不改写原分类。

### 变更

- single_route_extract冻结发布0.2.2，解析/独立审查须覆盖目标图全部独立路线、分支与共享节点；不强制连通、不将b or c等条件当成同时发生。保留既有Skill/Artifact名称、Schema、索引占位和宿主回填协议，历史冻结版本不变。

### 验证

- 流程提取专项46 passed，完整pytest 501 passed、4 skipped（未设置TEST_DATABASE_URL）；多路线准备、不支持分类拒绝、不连通子图和确定性回放通过。Ruff格式/静态及严格mypy通过。真实Scheme1运行见[验收记录](docs/validation/scheme1-multi-route-2026-12-13.md)：11节点/5步骤/17成员，三轮审查冲突后保留V7为needs_review，未回填；Agent误用图表target_ref导致已保存产物不可关联，未隐藏为成功。原文/分子/Figure2数据hash未变。

## [Unreleased] - 2026-12-13 · 探索 Agent 复用图表最终解析

### 新增

- explorer新增只读lookup_route_result和inspect_route_result：按选图位置发现最新单路线最终产物，按artifact_id和JSON Pointer有界读取节点、步骤、条件、展开成员及保存结构，缺口再查全文/看图。不自动注入完整JSON，不启动提取或生成SMILES。
- route finding保留产物ID、JSON Pointer与payload hash；主Agent交接指导、前端探索步骤中文名称与回看类型同步更新。读取复用已有用户/文档/会话限制、来源版本/hash及格式校验，未完成、过期、越权明确失败。探索缓存按用户/会话隔离；尚未实现独立子task的显式协作会话交接明确拒绝，普通文档对话不受影响。

### 文档

- 同步探索Agent设计、解析指南、README、前后端代码地图与已知边界。无数据库Schema变更；其他图表的通用结构提取仍未实现。

### 验证

- 完整pytest 498 passed、4 skipped（未设置TEST_DATABASE_URL）；Ruff格式/静态、严格mypy及前端build/test:layout/test:route通过。最终专项30 passed，包含来源约束与协作会话边界，见[验收记录](docs/validation/explorer-route-reading-2026-12-13.md)。
- 真实ToolRegistry只读访问Figure 2，成功读取已保存成员结构；空闲确认后重载8000后台，5174代理与现有可视化正常，原Artifact/文档/分子/工作头hash未变，无模型调用。


## [Unreleased] - 2026-12-13 · Agent可视化工具与实际前端入口修复

### 新增

- show_route_graph只接收artifact_id，经ToolRegistry校验权限并返回固定产物链接、renderer、版本/hash及摘要；普通助手、文档助手和route_extractor由宿主装配该能力，Skill产物保存后再请求展示，不在Runtime默认能力中增加业务分支。
- 新增 `GET /route-graphs/{artifact_id}` 与前端 `/graphs/routes/:artifactId` 独立页，复用最终JSON渲染器。精确产物不跳到最近结果，历史产物核对保存版本并标注；未完成、过期、越权和不支持格式明确失败，不以其他图兜底。

### 修复

- 用户实际8000后台仍运行旧路由，导致5174点击Figure 2请求404。确认无活动会话/分类任务后保留环境优雅重载；现有5174已实测点击Figure 2显示图、工具URL独立打开、悬浮成员详情及返回会话。原解析/分子/Artifact/工作头数据hash不变，无重新解析或模型调用。

### 文档

- 新增[Agent可视化能力设计](docs/design/route-visualization.md)及[实际入口验收](docs/validation/show-route-graph-2026-12-13.md)，同步解析设计、指南、前后端代码地图、Skill目录、README和已知边界；字段映射按Schema版本处理，不针对Figure 2特殊适配。

### 验证

- 23项API/工具/假模型Agent专项通过；完整pytest 491 passed、4 skipped（未设置TEST_DATABASE_URL）。Ruff格式/静态及严格mypy、前端build/test:layout/test:route通过。无数据库Schema变更。
- 真实ToolRegistry读取持久化产物返回链接；实际5174 Chromium确认5节点/4步骤、25成员、图表和独立页共用入口、数据未变。另以不同ID的独立3节点可逆分支验证通用渲染，缺失产物明确报错，无运行异常。

## [Unreleased] - 2026-12-13 · 最终解析JSON驱动的流程节点图

### 新增

- 图表详情增加只读流程节点图：自由拖拽、本地布局保存/重置、空白平移、缩放、展开及键盘移动；悬浮/聚焦查看分子SMILES/eSMILES，选择通式成员查看取代基、位置、完整结构和诊断，支持下载最终JSON。
- 新增只读 `GET /documents/{id}/route-result?block_ref=...`，核对用户/文档/会话文件、工作版本/hash及原图/layout/解析代次，仅展示已完成的Schema 2.0 inline_smiles产物；待复核、仅结构完成、过期、缺失及损坏明确反馈，不回退旧成功结果，不启动模型或解析。
- 节点、端点、方向及条件只来自最终route；步骤连接点保留多反应物/产物语义，支持可逆/未知方向及循环/孤立节点。拖拽不修改工作JSON、Artifact或源分子数据，切图/关闭取消请求并丢弃迟到响应。

### 文档

- 同步README、解析指南、前后端代码地图与设计现状；新增[节点图验收记录](docs/validation/route-visualization-2026-12-13.md)。解析启动按钮、统一进度和事实编辑不在本次范围。

### 验证

- 前端build、test:layout及新增test:route通过；Ruff format/check和严格mypy通过。完整pytest：481 passed、4 skipped（未设置TEST_DATABASE_URL的既有PostgreSQL模块），含新增13项只读API用例。无数据库Schema变更。
- 独立Chromium通过临时后端/前端只读实测Figure 2：5分子/4步骤、10+15成员、悬浮详情/成员结构、拖拽与本地保存、Esc及切图正确；前后GET的最终JSON完全相同。响应桩覆盖条件/可逆箭头、待复核、错图和迟到请求，无未处理运行异常。未新增模型调用或重启共享服务；临时验收实例结束后关闭。

## [Unreleased] - 2026-12-13 · 明确分子索引占位与回填来源

### 变更

- single_route_extract升级0.2.1，将分子索引阶段规则写入route_extractor系统提示、Skill说明及解析/审查/拼接提示：回填前节点、通式骨架及图像型取代基/候选仅保存带目录来源的index，结构通过后由宿主确定性读取已存smi/esmi；模型不生成或手抄已有结构，完整成员及规范化结构采用可核对的真实工具结果。
- 同步解析指南、Schema设计、Skill目录、README及代码地图，明确文字基团保留原文、未知值留缺口、内部批准route保持索引，以及新指导需重新加载版本后生效；未修改既有Figure 2结果或后台数据。

### 验证

- Ruff format/check、严格mypy通过；完整pytest：468 passed、4 skipped（未设置TEST_DATABASE_URL的PostgreSQL集成测试）。新版本注册回放另行1 passed，沙箱内无进展尝试已中止，使用完整测试同一环境通过。文档本地链接、围栏及git diff --check通过；未新增模型调用、迁移或后台重载。

## [Unreleased] - 2026-12-12 · 节点内SMILES与完整成员交付

### 变更

- single_route_extract升级0.2.0，Artifact Schema升级2.0：直接返回route；第一阶段保留索引，第二阶段在对应节点、骨架和分子型取代基/变量域中回填smiles，通式展开成员增加complete_smiles、拼接状态、诊断和真实报告引用。未知/失败成员保留null，通式esmiles注释保留。
- 内部索引route/hydration继续用于JSON Patch、批准摘要和恢复；交付转换不改工作JSON、不重置或消耗审查次数。实际报告来源/候选不匹配的成员不能在交付中标成成功。

### 验证

- 实际SkillRuntime完成Figure 2新版Artifact生成：25/25成员完整SMILES与真实报告及原图核实控制匹配；工作文件仍为15版、结构审查1次、格式检查3次，模型调用0次。此次复用已有真实拼接结果，未再次拼接或审查。详见[节点内输出验收](docs/validation/route-inline-smiles-2026-12-12.md)。
- 全量pytest 466 passed、4 skipped（未设置TEST_DATABASE_URL的PostgreSQL集成测试）；节点内输出专项13 passed；Ruff format/check、框架及Skill严格mypy通过。

## [Unreleased] - 2026-12-12 · 二阶段真实拼接与自动回填

### 新增

- single_route_extract 0.1.10接入二阶段拼接指导、逐成员待处理记录和真实worker报告的确定性JSON Patch回填，续跑可恢复已有成功结果，旧失败报告不降级成功成员。
- 新增prepare_molecule_graph业务工具：稳定原子映射、环/邻接/环锚点图事实及派生图；结构准备和拼接均可按会话文件/节点读取冻结原始结构，文字成员可从批准groups自动生成，保留作用域与来源校验。

### 修复

- 模型上下文明示真实file_id/版本/预算；折叠已成功结果、重复报告与过时派生图，保留按Pointer读取的权威数据，避免手抄字符串、重复报告循环和本次暴露的上下文超限。
- 阻止遗漏/pending或可修正的未消费变量错误提前结束格式检查；成功成员必须与当前任务真实报告及候选一致。正式格式检查仍不进行化学内容审查，两个阶段次数独立累计。
- 按论文Scheme 4独立纠正旧46号验收控制的错环位置；旧记录不覆盖，当前回归采用v3输入与来源纠正说明，生产代码无图号/成员特判。

### 验证

- Figure 2同一任务完成25成员真实拼接并回填至JSON第15版，原图核实控制25/25匹配；原始识别与已批准route未变。结构审查累计1次、格式检查3次，历史消耗未重置。详见[二阶段验收](docs/validation/route-hydration-2026-12-12.md)。
- 全量pytest 455 passed、4 skipped；本功能PostgreSQL独立测试1 passed；Ruff format/check、框架及Skill严格mypy通过。

## [Unreleased] - 2026-12-12 · 证据绑定审查闭环

### 变更

- single_route_extract升级0.1.4：审查问题绑定当前JSON Pointer、实际值、具体修正要求和已读证据；错误指针/观察值/引用等无效回执单独记录，不扣正式次数。
- 新增address_review_issues动作，逐项记录修正、异议或受阻及其证据；修正需改变被指出的字段，异议需保存新的原始来源/区域证据。送审前核对全量答复，拒绝同一route内容重复送审、仅改无关字段或恢复旧值，拦截不调用审查模型。
- 实际重跑发现节点references混入证据ID，新增指代/证据命名空间门槛与逐节点原图审查规则，保留失败后验记录。
- 明确substituents/positions/source_row分别保存基团、骨架位点与逐字原文，送审门槛检查位置混入基团及重复位点；保留基团名称内部编号，不自动改写撇号或猜测位点。Runtime核心和第二阶段独立格式计数不变。

### 验证

- 相关单元测试31 passed；全量pytest 435 passed、4 skipped；本功能PostgreSQL独立测试1 passed。Ruff format/check、框架mypy及Skill入口严格mypy通过。

- Figure 2独立重跑：5节点4关系、25成员字段与基准逐项一致，第一阶段1次正式审查通过；保留unspecified关系与近似证据框限制。上一尝试的后验失败未覆盖。详见[闭环验收](docs/validation/route-review-loop-2026-12-12.md)。

### 文档

- 更新解析指南、Schema/审查设计、代码地图及入口说明，区分确定性契约验证与模型事实判断。

## [Unreleased] - 2026-12-12 · 单路线解析 Agent 与 Skill 首版

### 新增

- 接入route_extractor Agent、single_route_extract 0.1.2 Skill与route_extract/route_review模型任务；以Figure 2的节点内groups、substituents、positions、source_row和evidence实现严格核心Schema及确定性回放。
- 自主读图、全文补证、探索交接及局部JSON Patch后显式申请结构审查；结构审查最多三次有效结论。回填阶段确定性读取目录结构并保护原始值只读，支持真实拼接worker交互、严格参数披露与新计划来源hash计算及独立格式检查（上限需显式传入，不审查字段具体内容）。发现流程事实错误可退回第一阶段，原计数不清零。
- 新增来源冻结准备、任务内分子材料快照/标注与按需识别、真实拼接报告分页工具；保持原文档目录不变，远端能力缺失及部分失败显式表达。拼接调用确定性worker，不递归调用SkillRuntime。
- 新增route_extractions控制状态及0008迁移，CAS/用户会话writer隔离、批准digest、独立计数、工具证据与Patch幂等恢复；控制状态工具不向解析模型开放。输入与材料预算显式失败，partial/needs_review不冒充完整成功。

### 验证

- Ruff格式/静态、框架mypy及Skill入口mypy通过；全量pytest 424 passed、4 skipped，本功能PostgreSQL独立测试1 passed，SQLite迁移升级/降级/再升级通过。
- 独立图真实两阶段完成（6节点5步骤，3次结构审查+1次格式检查）；Figure 2逐成员提取10+15项但三次后仍needs_review，未强制回填；新工具实际拼接25成员并匹配既有独立预期。真实HTTP Agent对话返回200/answered。详见[验收记录](docs/validation/route-extraction-2026-12-12.md)。

### 文档

- 新增[使用指南](docs/route-extraction-guide.md)，同步README、代码地图、Skill目录、设计现状与AGENTS已知边界。自动详细解析、上传进度/前端按钮及通用并发调度不在本次实现中。

## [Unreleased] - 2026-12-12 · 流程图设计统一

### 文档

- 以原Figure 2草稿为字段基准，统一节点内groups数组、variant_id、scaffold、substituents、positions、source_row及evidence；移除多份设计中平行的顶层variants、成员字典和assignments替代方案，Schema候选集中维护，位点/跨图来源等通用扩展继续待确认。
- 对齐自主修订/补证后主动申请审查、两个阶段独立计数和第二阶段仅格式检查规则；修正独立拼接能力的现状说明。原Figure 2数据未修改，未冻结正式Schema或实现解析链路。

### 验证

- 四份设计的本地链接、JSON示例、围栏及空白检查通过；Figure 2文件与HEAD逐字节一致，10+15个成员ID唯一、步骤节点引用有效。本次未运行代码测试或远端模型识别。

## [Unreleased] - 2026-12-12 · 自主解析与双阶段检查设计

### 文档

- 新增[流程图自主解析与Schema候选](docs/design/route-schema-and-review.md)：解析者自主看图、自查、探索补证及多次Patch后显式申请审查，普通修改不消耗正式次数；第一阶段最多三次有效内容审查，第二阶段仅确定性字段格式检查、独立计数且上限待确认。
- 列出工作文件、节点内groups/位点/成员/步骤/条件/证据/缺口及回填结果的字段类型候选和待确认项；补充版本绑定、幂等计数、异常预算及回退规则。仅设计，未冻结可执行Schema或实现检查链路。

## [Unreleased] - 2026-12-12 · 文献处理生命周期与进度设计

### 文档

- 新增[文献处理总体设计](docs/design/document-processing-progress.md)：上传升级任务后的MinerU、分子检测/裁剪/识别及图表分类为基础环节，详细解析默认关闭，自动/手动入口复用链路，新增详细解析前期串行执行。
- 定义按实际执行步骤生成前端进度条、可变步骤/工作量、持久化快照与事件、Agent按需生命周期、审查/补证/拼接交付及失败恢复边界；关联现有单路线与结构准备设计。仅文档，未修改自动分类配置、worker数量或运行入口。

## [Unreleased] - 2026-12-11 · 补证读图的分子材料协议

### 文档

- 补充两个解析阶段共用的读图规则：已有同图同版本分子结果时提供bbox/index标注图与有界结构参考；缺失时由Agent按需检测、裁剪、识别，再冻结临时目录并组装新图像材料。
- 明确原图使用、跨图/版本/编号隔离、部分失败、工具条件可用性及Python Skill内显式图像输入；现有选块标注能力与尚未实现的临时材料组装/固定快照链路分别说明，按需结果不自动覆盖文档权威数据。

### 验证

- 已核对选块/分子参考及explorer工具开放代码；设计链接、围栏与空白检查通过。本次仅设计更新，未运行代码测试或远端检测识别。

## [Unreleased] - 2026-12-11 · 图表结构准备契约设计

### 文档

- 新增 `docs/design/molecular-structure-preparation.md`，将图表语义提取与可执行结构准备分层：拟增加位点角色、类型化成员赋值、编号规则、视觉锚点、连接端口、特殊结构与缺口分类，保持第一阶段不输出具体结构字符串。
- 明确缺文献、识别存疑、待映射、能力不支持和来源冲突的不同处理动作；设计准备产物的版本绑定、现有拼接Skill输入编译与JSON Patch/审查衔接。当前仅设计，未修改运行代码或现有样例Schema。

### 验证

- 本次设计的JSON示例、围栏、本地链接与文档空白检查通过；未重复运行代码测试或模型调用。

## [Unreleased] - 2026-12-11 · 分子拼接 Skill 2.0 结构适配与25成员验收

### 新增

- molecule_assemble升级2.0.0，输出Schema升级2.0；在原E-SMILES模式之外增加通用声明式adaptation：绑定源hash与证据、带atom-map骨架、宿主任意位置标签映射、片段/受限元素模板连接、环内元素/氢数/电荷替换。保留原始识别字符串、调整原因、逐成员位置与逐候选操作轨迹，不按论文/图像/成员编号分支。
- 增加Unicode下标标准化、常见缩合前缀及亚胺支链的片段构建；缺失或未消费字段、过期映射、位点占用、非法价态和组合超限明确诊断。源立体/同位素/重复/虚拟注解尚无适配迁移协议时拒绝，防止静默丢失信息；原始模式继续保留已有处理能力。
- 新增通用适配注册回放及不同骨架/位点命名、缺映射、多候选、模板安全、同位素氢、错误hash、注解迁移与25成员独立结构对照测试。修复工作进程模块重复加载导致异常类型不一致的问题，跨进程失败改为带稳定错误码的诊断。

### 文档

- 更新Skill使用规则、协议、指南、README、代码地图及图表解析设计中的接入边界；新增25成员的证据化验收输入、实际Artifact结果及对照报告。位点计划是人工核对后的输入，不代表已实现自动图像理解或图表到拼接Skill的自动接线。

### 验证

- 经真实SkillRegistry→ToolRegistry→SkillRuntime及隔离SQLite持久化调用，n1十项、n2十五项全部resolved，25种结构与独立编写的预期SMILES一致，化合物3/26另与已有单独识别结果一致；原始识别数据未修改，无模型调用。该结果是给定证据化操作计划下的一致性验收，不是独立盲测准确率或化学真实性证明。
- 完整pytest：404 passed、3 skipped（未配置TEST_DATABASE_URL）；Ruff格式/静态、框架及Skill严格mypy、Schema/文档检查、离线锁文件与git diff --check通过。没有数据库Schema变更，未额外运行PostgreSQL集成。

## [Unreleased] - 2026-12-11 · 可复用分子拼接 Skill

### 新增

- 新增业务Skill `skills/molecule_assemble/`：严格输入/输出Schema、逐成员Markush定义替换、显式片段连接点、环位置与有限重复结构枚举；通过现有Skill注册/冻结/回放、ToolRegistry、渐进式披露及AgentRunner/API调用，结果保存为molecule_assembly Artifact，不修改通用Runtime或数据库Schema。
- 新增可选 `molecule-assembly` 安装项，固定MolParser提交380367c87d8b5fbbaed492cc8cab0c605908aa6b；锁定后处理依赖，保留已有依赖版本与锁记录，不下载识别模型或调用LLM。报告记录真实引擎提交、RDKit版本、逐成员结果与来源引用。
- 明确区分resolved、ambiguous、needs_input、unsupported与failed；残留/多候选保留needs_review Artifact，全部执行失败明确失败并在可用BlobStore保留诊断报告。限制输入、原子数、候选与重复规模，45秒进程超时及取消会终止工作进程；该边界不是安全沙盒。

### 文档

- 新增分子拼接使用指南和包内协议，更新README、Skill目录及后端代码地图。明确首次扫描前需安装extra、同hash无效包不会自动重测、论文位置/检测index不等于原子索引，以及尚未接入图表解析、全文补证、JSON Patch回填或前端。

### 验证

- 实际安装固定依赖；新增9项真实引擎及框架测试通过，涵盖单端口/显式原子连接、多候选/去重/缺定义、重复/不支持结构、限额/分支失败、依赖及提交错误、超时/取消、注册回放/白名单/参数/Artifact与标准Agent HTTP入口。
- Ruff格式/静态检查、严格mypy（框架及新增Skill代码）、离线锁文件检查与git diff --check通过；完整pytest：397 passed、3 skipped（未配置TEST_DATABASE_URL）。未改变数据库Schema，未执行额外PostgreSQL集成、外部模型或真实论文重识别。

## [Unreleased] - 2026-12-11 · 解析 Skill 全文补证设计

### 文档

- 将主动检索全文、查看其他图表/正文、定位缺口并逐步JSON Patch补全列为单路线解析Skill的必要设计能力；明确初始草稿与最终完整性分离、成员映射和位置的来源绑定、跨图index隔离、冲突及预算终止行为。
- 独立审查须获得补充原始证据；三轮限制审查次数，审查间可有多次有界检索和局部提交。更新执行状态、预算及Figure 2→Table 1/2的回放验收要求；目前仍为设计，尚未实现运行能力。

### 验证

- 文档本地链接、JSON示例、代码围栏及git diff --check通过；未运行代码测试或模型调用。

## [Unreleased] - 2026-12-11 · Figure 2 结构化输出讨论样例

### 文档

- 从现有后台只读取得 Figure 2 原图、当前分类和分子目录，新增结构化草稿 `docs/validation/figure2-structured-draft-2026-12-11.json`：5个节点、4个优化关系及2组通式变量候选；按用户确认仅保留第一阶段流程结构、实际分子index、bbox及裁剪图引用，移除具体分子结构识别和回填数据，并说明节点ID与分子index的对应关系。
- 明确图中未提供反应条件和逐成员取代基对应，不虚构组合；`variable_definitions` 为待讨论字段，未冻结Schema、未运行Skill或独立审查、未修改后台结果。
- 按后续反馈只读核对同论文Table 1/2，将1-10的十个成员展开到n1.groups、16-27及45-47的十五个成员展开到n2.groups，分别保留编号、通式index、取代基与连接位置；明确46/47的氯取代位置差异，表内对照化合物3不计入n2成员。候选集合仅作辅助，记录外部表格证据，不将其冒充Figure 2单图信息。

### 验证

- 草稿JSON解析、来源图像SHA-256、分子index、步骤端点、证据引用与区域范围检查通过；精简后额外核对目录hash、具体识别字段已移除、流程内容保持一致。未运行代码测试或新增外部模型调用。
- 成员调整核对两张表格图像hash、n1十项及n2十五项编号完整、位置/基团组合唯一及来源引用，流程步骤保持一致；JSON与文档空白检查通过。

## [Unreleased] - 2026-12-11 · 单路线合成图 Skill 设计

### 文档

- 新增 `docs/design/single-route-skill.md`：记录已确认的分支、指代节点、条件原文、通式成员与取代基需求；设计分类到单个 Skill 的调用、独立审查最多三轮、原解析上下文 JSON Patch 修订、版本绑定与分子回填协议。
- 明确当前适配差距、单 writer/session/task 约束、失败与草稿留存、分阶段验收；自动模式与前端解析按钮列为后续范围。同步 README 和后端代码地图入口，尚未实现 Skill 或新增运行接口。

### 验证

- 本次仅修改设计与导读文档；已检查新增设计的 JSON 示例、本地链接、代码围栏及本次新增行的空白。未运行代码测试、模型调用或数据库迁移。

## [Unreleased] - 2026-12-11 · 单路线概览误判修正

### 修复

- 分类提示词取消将设计优化/结构演进统一排除路线类的限制：连续化学结构/通式沿单一主干指向主要目标可判Single，试剂、温度、空心箭头与Figure图题不再成为Other的否决条件；依据明确描述概览，不虚构实验反应。独立平行链仍判Multi，图形摘要混合内容保留复核。
- 新提示词通过策略hash自然版本化；真实重分类写入新不可变结果，旧历史保留，没有按页码/图像ID硬编码或直接修改分类字段。

### 文档

- 将分类工具、不可变结果与作业恢复、前端类型展示及提示词纠错记录统一到本文件和前后端代码地图；补齐模型任务、类别编码映射、数据库表、API参数、组件及测试入口。
- 当前测试论文17个合并图表：Single 2、Multi 4、SAR 2、已知结构1、对接1、结构性质图1、Other 6，仅图形摘要保留需复核。下方较早条目的分类数量与复核数为对应阶段的验收快照，当前结果以[纠错复测记录](docs/validation/figure-classification-route-correction-2026-12-11.md)为准。

### 验证

- 目标第3页区域0独立强制模型调用3次，均为Single（自评0.98/0.97/0.98）；整批17张完成，新主类别仅该图由Other改为Single，其余16张不变，4张Multi保持，图形摘要仍需复核。17项复用均cached。
- 最终模型作业fjob_01M9HKHMAE5WADRAM9BZJ9ZCTE，当前复用作业fjob_01M9HKKKKDZ89RFSA925VQ3NRS；现有前端实测显示“单路线合成图（1）”。详见docs/validation/figure-classification-route-correction-2026-12-11.md。重复一致性不等于独立盲测准确率。
- 提示词修正阶段已执行：ruff format/check、严格mypy、git diff --check通过；完整pytest 388 passed、3 skipped。无SQL或接口变更，未重复运行PG集成。本次仅整理三份文档，检查本地链接、代码路径、代码围栏和行尾空白，不重复执行模型或代码测试。

## [Unreleased] - 2026-12-11 · 点击图表显示持久化分类

### 新增

- 图表详情弹窗增加只读“图像类型”：中文类别、后端数字编码、需复核标记；展开可读模型自评置信度、视觉/图注依据及歧义。Other与uncertain分别显示，刷新分类只重新GET，不调用模型。
- 前端类型/API封装与FigureClassification组件，按当前layout、合并区域、原图blob及作业关联匹配；切图/关弹窗/切文档时取消旧请求并丢弃迟到响应。未分类、处理中、失败、取消、过期及网络错误均有明确提示，进行中每5秒重读，离开后停止。

### 变更

- 分类目录增加block_ref过滤；按单区域查询时选择该区域最新作业，包含独立单图作业，默认全量目录语义保持。详情支持成对job_id/block_ref核对区域当前性，避免旧全量结果遮盖新单图分类。
- 同步前后端代码地图、设计、指南、README与AGENTS。没有新增分类启动、重跑或人工修改管理操作。

### 验证

- 前端build（vue-tsc+Vite）、test:layout、ruff format/check、严格mypy及git diff --check通过。完整pytest：388 passed、3 skipped；另在独立临时PostgreSQL库集成测试5 passed，测试库已删除。
- 真实Chromium逐一点击既有论文17个合并图表，类型与持久化结果一致、2项复核标记正确、依据可展开、刷新可恢复；浏览器响应桩覆盖未分类/失败/uncertain/过期/网络错误及延迟请求下切图/关闭，无运行异常。本次仅GET读取，没有新增模型调用或改动论文/分类数据。
- 后端8000已重载，现有5174前端实测点击第3页区域1显示“多路线合成图（2）”；临时18096后端及4179预览已关闭。记录见docs/validation/figure-classification-popup-2026-12-11.md。

## [Unreleased] - 2026-12-11 · 合并图表分类工具、持久化与真实论文验收

### 新增

- 合并图表分类三项工具：classify_figure、list_figure_classifications、inspect_figure_classification，经ToolRegistry调用；宿主注入figure_classifier Agent，doc_qa/explorer只增加分类读取权限。
- 独立figure_classification视觉结构化模型任务与项目内提示词，沿用1～10类编码；保存视觉依据、自评置信度、uncertain及复核状态。分类仅处理有效顶层合并图表，合并图缺失不回退子图，支持独立完整表格。
- 三张分类表（作业/区域状态/不可变结果）、0007迁移、文档解析代次与单调作业revision；支持图像/图注/策略签名复用、幂等请求、强制重做历史、数据库CAS领取、240秒租约、最多3次领取、取消及重启接续。
- 六项宿主HTTP接口、classify-figures CLI与可选解析后自动提交，默认关闭自动分类。内部模型调用单独追踪usage，未纳入全会话token总预算。后续已增加前端详情只读展示；尚无分类管理界面或类别驱动的提取Skill。

### 修复

- 文档开始重新解析时原子递增代次并以数据库条件更新防止并发重复启动；过期分类不能提交为当前结果。文档删除引用保护覆盖其他文档分类历史的原图和layout。
- 分类重试复用已成功项，失败项重新请求模型，不悄悄回退旧成功；复用跨layout结果时保留原始来源，并通过current_sources返回重新验证的当前区域位置。

### 文档

- 新增分类使用指南、实际逐图验收报告及JSON快照；同步设计、README、AGENTS、环境模板、工作流程和前后端代码地图，明确已实现边界。

### 验证

- ruff format --check、ruff check、严格mypy通过；完整pytest：387 passed、3 skipped（默认未配置TEST_DATABASE_URL）。额外独立临时PostgreSQL测试5 passed（含新增双进程创建/领取、幂等、重启读取与JSONB/隔离，及已有集成回归），测试库已删除。
- 经用户明确授权，将现有17页测试论文的17个合并图表送配置的gpt-6-luna分类；两轮均17/17成功，保留首轮历史。针对首轮Single/Multi及SAR混合标记问题补强通用提示词后复测：最终多路线4、单路线1、SAR表2、已知结构1、对接1、结构性质图1、Other7；2项保留复核，不声称独立盲测准确率。
- 最终新建复用作业17/17 cached，无新增模型调用。实际HTTP验证目录17项、Multi过滤4项、详情与当前来源、分类Agent可见及不存在文档404；开发库已迁移0007，8000后端重载后查询同一结果成功，临时18095验收实例已停止。
- 最终模型作业fjob_01M9GF217R6N4MRG7VGVP88GWV，当前复用作业fjob_01M9GF4FDJQS8N943KZP97DRJ8；逐图结果见docs/validation/figure-classification-2026-12-11.md。原论文、layout和分子结果未修改。

## [Unreleased] - 2026-12-11 · 合并图表 VLM 分类设计

### 文档

- 新增 `docs/design/figure-classification.md`：以有效顶层合并图表为目标，保留既有1～10类编码，修正单/多路线判据，定义严格结构化输出、Other/uncertain/混合图语义、分类Tool与API、版本化复用、结果持久化、批处理恢复和后续Skill衔接。设计已由本日的后端实现落地；后续已增加前端详情只读展示，分类管理界面与提取Skill仍未实现。

### 验证

- 已核对现有layout过滤、图表来源、模型结构化输出和工具注册入口；3个JSON示例解析、代码围栏配对、本地链接及git diff --check通过。本次仅设计文档变更，未运行模型分类或代码测试。

## [Unreleased] - 2026-12-10 · JSON Patch 与逐版本工作文件基础设施

### 新增

- 会话内逻辑JSON文件：宿主初始化内容、冻结可编辑容器及单writer task；以稳定file_id逐版本演进，配置S3时完整JSON与补丁保存到MinIO，本地开发复用LocalFsBlobStore。所有成功版本保留，无自动清理或删除接口。
- `read_json`、`patch_json`、`list_json_versions`、`list_json_files` 四个工具，经ToolRegistry调用；新增固定工具集 `json_editor` Agent，支持标准AgentRunner及HTTP入口。普通doc_qa/explorer未自动开放JSON写入权限。
- `/agent-sessions/{session_id}/json-files` API：初始化、目录、局部读取、补丁、历史及宿主reset。重置恢复V1为新版本，可重新指定本会话writer，旧历史不删；不代表调度器自动恢复。
- Alembic `0006_json_files`：json_files / json_file_versions，用户/会话隔离，版本/请求唯一约束；原子CAS更新文件头并插入版本，相同请求重试返回原回执，不重复追加元素。

### 变更

- 显式锁定jsonpatch 1.33并更新uv.lock，沿用现有依赖版本；适配层支持六种标准操作，严格区分test中的布尔/数字，拒绝重复键/非有限数/非法UTF-8。JSON字节、深度、补丁和累计变更预算可配置。
- 可编辑容器本身及根不可整体覆盖，只改其内部路径；已有对象/数组不允许整块替换，操作失败整批不提交，保护区值及结构保持不变。按需读取有界目录和固定版本分页，长键值组合也保证游标推进。
- 来源文档删除时把已有JSON版本快照/补丁加入引用保留检查，避免删除留存内容；本阶段不引入版本清理、业务Schema、解析Skill、审查或沙盒。

### 文档

- 新增 `docs/json-files-guide.md`，更新设计、Agent说明书、README、前后端代码地图及.env.example，明确初始化/重置由宿主控制、实际权限与当前无前端JSON编辑面板的边界。
- 项目记录同步补齐后端API/Agent/工具/数据表/迁移/测试地图及17表总览；前端代码地图明确目前未新增请求封装、工作JSON类型或编辑UI，不与聊天文本附件混淆。

### 验证

- ruff format --check、ruff check、严格mypy、uv lock --check --offline、git diff --check通过。完整pytest：374 passed、2 skipped（未设置TEST_DATABASE_URL）；额外独立临时PostgreSQL集成4 passed，其中新工具覆盖真实双进程CAS、相同请求竞争、隔离及重启后历史可见性，测试库已删除。
- 单元/API/假模型AgentRunner覆盖局部编辑、输入与权限拒绝、引用、幂等、版本冲突、失败不改原文、SQL插入失败回滚文件头、分页/大值/游标、reset留存、SQLite增量迁移和源文档删除保留快照。
- 当前PostgreSQL已应用0006并加载新后端；实际API+MinIO合成数据验收V1～V5，全部JSON与补丁可下载并核对SHA-256；9个独立MinIO对象经stat核对（相同快照去重）。重复请求无新版本、失败批次无提交、旧版本冲突及只允许writer写入均通过。
- 实测session：`sess_01M9FCNADFX9ZEC3KBRC9SVBKZ`，file：`jfile_01M9FCNAPFEKF3W2H6TJKEVYB8`；记录 `/tmp/json-files-live-_7f7dxhx/`。未调用外部模型或修改已有论文内容。

## [Unreleased] - 2026-12-10 · JSON Patch 工具设计

### 文档

- 新增 `docs/design/json-patch-tool.md`：基于开源python-json-patch与RFC 6902/6901，设计局部读取、补丁提交、文件CAS/原子保存、Blob新版本、权限隔离及验收规范。设计现已由第一阶段JSON工作文件实现落地，文件系统路径适配等扩展仍未接入。

### 验证

- 核对当前环境jsonpatch 1.33；内存验证六种标准操作、转义路径和失败后输入不变。确认test的布尔/数字比较兼容性问题，后续第一阶段适配层已补充类型感知比较。选型阶段未改动源JSON或安装依赖。

## [Unreleased] - 2026-12-10 · Agent 工作流程说明书

### 文档

- 新增 `docs/agent-workflow-guide.md`，记录主子Agent工作线路、图像与文本上下文、追问交接、工具权限与参数、Skill目录及激活、分子复用/重做、持久化/恢复和已知边界；补充README及前后端代码地图入口。

### 验证

- 已对照当前Agent定义、工具注册与参数Schema、Skill Manifest核对；说明书本地链接、代码围栏、行尾空白及git diff --check通过。本次仅修改文档，未重复运行代码测试。

## [Unreleased] - 2026-12-10 · 文本块加入会话上下文与补充探索

### 新增

- 文本块详情提供“添加到会话上下文”；跨页/跨栏空块使用已匹配的完整合并文本，同时保留点击位置与文本起始位置。同一合并段落按文档、layout版本和来源块去重，可移除，失败/取消保留，发送成功清空。
- `POST /conversations/{id}/messages` 新增可选 `text_contexts`，包含完整文本快照、文档/layout版本及点击/来源位置；支持非流式和SSE。最多16段，总计32000字符，超限/空白/文档不符明确拒绝；不将文本冒充图片引用。
- Alembic `0005_text_contexts` 为 messages 增加JSON/JSONB列，旧消息默认空数组。聊天记录可展开查看文本与来源，刷新后仍保留，用户正文不变；输入快照按用户资料处理，不授予可信指令或引用资格。

### 变更

- doc_qa 优先理解选中文本与追问指代，按需读取工具核对来源；信息不足时交接文本摘要、来源引用、页码和具体缺口到现有探索子Agent，汇总真实工具证据作答。通用Runtime和源layout字段不变。

### 验证

- ruff格式/静态检查、严格mypy、前端build、test:layout通过。完整pytest：348 passed、1 skipped（未设置TEST_DATABASE_URL）；额外在独立临时PostgreSQL库执行集成测试：2 passed，涵盖迁移/checkpointer、JSONB快照持久化与用户隔离，测试库已删除。
- SQLite增量迁移验证旧消息保留并获得空附件列表；假模型API验证SSE/非流式、主子任务交接、追问、文档隔离与输入预算。
- 经用户授权真实Chromium选取第12页区域0的3556字符合并段落（来源第11页区域6），去重、发送、刷新及展开全文通过。首轮主Agent解释选文；刷新后追问实际派发子Agent，检索并读取多个区域补充证据，主Agent引用汇总，浏览器无运行异常。
- 线上PostgreSQL已迁移并重新加载后端；测试会话 `conv_01M9DVYDF69PHK9CGTQ9ME079Q`，记录与截图 `/tmp/text-context-live-0shnvtsd/`。

## [Unreleased] - 2026-12-10 · 空文本区域展示完整合并段落

### 修复

- 点击跨页或同页合并后留下的空 `text` 区域时，前端按该 bbox 从原稿提取文字，与同页前序及前一页已有合并文本比较；至少两个不重叠24字符锚点、覆盖40%、且候选唯一时，展示来源块的完整文本并标明起始页/区域。源 layout.json、区域编号与权威数据不变。
- 完整文本可复制；加载、无可靠匹配、原稿缺失或读取失败有明确提示。切块/切文档/关闭后丢弃旧请求，避免内容串入；保留普通非空块及图表行为。

### 文档

- 同步 README、前后端代码地图和区域探索设计；该功能是前端按需解析，不增加源字段、不重做OCR、不修改后端检索引用。

### 验证

- Node契约检查与前端构建通过；真实论文抽取样例覆盖跨页/同页匹配、歧义/短片段/无关文本拒绝、坐标映射及源数据不变。
- 真实Chromium逐一检查示例全部16个空正文区域均成功关联，完整渲染与来源块一致、复制正确；包括第13页含LaTeX格式差异的续接段。重点样例：第2页区域0→第1页区域13（597字符）、第12页区域0→第11页区域6（3556字符）、第1页区域9→区域7（1252字符）、第14页区域0→第13页区域13（1306字符），渲染完整内容与来源块一致，复制正确；快速切换无旧响应覆盖，无浏览器运行异常。

- ruff format --check、ruff check、严格mypy、git diff --check通过；完整pytest：344 passed、1 skipped（TEST_DATABASE_URL未设置），47.67秒。浏览器截图及报告：`/tmp/merged-text-ui-ya7_cmxy/`。

## [Unreleased] - 2026-12-09 · 上下文提示语通用化

### 变更

- 区域详情提示改为“将所选内容加入会话上下文，即可围绕相关内容提问或继续讨论。”，适用于文本、图像及表格，去除特定分子示例与内部引用说明。

## [Unreleased] - 2026-12-09 · 已有分子识别复用与按需重做

### 修复

- 主 Agent、explorer 及选块工具说明明确允许直接使用已有同图同版本识别结果，简要注明来源，避免将未重新识别当作拒绝使用结构的理由。用户要求不重做时仍遵守；已有选图锚点不必重复页面概览。
- explorer 开放已注册的 `crop_image_regions`，补齐缺失结果或用户明确要求重做时的检测→裁剪→识别工具链。新检测使用原图，按 bbox 对齐旧框号，工具缺失/失败明确报告；按需结果不自动覆盖文档权威 JSON。

### 文档

- 同步前后端代码地图，区分已有结果复用、按需重做与持久化界面结果。

### 验证

- 用户修复检测服务后再次真实复测：同一会话新增运行 `run_01M9CS0KPN3EDKJHQMGYHCWE5P`，子 Agent 对原图实际执行 detect_molecules→crop_image_regions→recognize_molecules，三步均成功；检出2框，按右侧 bbox 对应原框1，裁剪328×167 PNG。最终新SMILES与已有值一致，权威分子JSON未改变。此前检测连接失败的阻塞已解除；本轮未修改实现代码。

- ruff 格式/静态检查、严格 mypy、git diff --check 通过。沙箱内测试无进展后中止，在沙箱外运行完整 pytest：344 passed、1 skipped（未配置 TEST_DATABASE_URL），44.69 秒。
- 嵌套 explorer 运行测试确认裁剪工具实际开放，并保留远程分子服务未配置时的条件工具语义。
- 经用户授权后重启线上后端（PID 3407358），接口健康检查通过；真实前端代理测试会话 `conv_01M9CK9BWP8ACP9NJC62FY486F` 保留4轮记录：默认直接复用；明确重做时派发子 Agent，检测服务连接失败且如实报告；明确要求子 Agent 复用时仅调用 inspect_layout_block 读取已有标注图/结构；保留旧 bbox 时实际 crop_image_regions→recognize_molecules 成功，生成328×167 PNG，最终回答的 SMILES 与旧值一致。首轮虽要求探索助手，模型直接作答，未派发子任务；复用功能通过，显式派发并非每轮保证。
- 完整重新检测链路未通过：`10.154.24.41:8015` 返回 ConnectError；已有框裁剪→`10.154.24.43:8003` 识别路径通过。两组测试前后的权威分子JSON一致，未覆盖已有结果。
- 独立真实 Chromium 检查新测试会话：聊天框0、1、点击框1详情、关闭查看器及刷新均正常，无浏览器运行异常。

## [Unreleased] - 2026-12-09 · 选图追问、统一编号与聊天图表分子框

### 新增

- 聊天记录通过 `ChatFigure.vue` 复用右侧的 `MoleculeOverlay` / `MoleculeDetail`：缩略图及放大图显示分子 bbox 和编号，点击框查看结构详情、复制 SMILES。
- 聊天区独立按当前文档读取分子结果，关闭右侧查看器或刷新历史记录后仍可显示；处理中每 5 秒轮询，失败明确提示，切换文档与卸载时防止过期响应串入。
- `inspect_layout_block` 支持 `page_number`（1 起始）与 `block_number`（0 起始）成对定位，兼容内部 `blk` 引用，同时提供时拒绝冲突位置；引用和过程位置可点击打开右侧对应区域。

### 变更

- 统一编号契约：区域取 `layout.json` 的 `confirmed_index`；旧格式缺少该字段时回退原始 `para_blocks` 索引，不压缩后续编号。分子框及 `annotation_label` 直接使用 `molecules[].index`（0、1、2），不再拼区域前缀；页码保持 1 起始。
- 选图自动上下文包含页码、区域、图像身份及全部已有分子框号/状态映射。用户只需问“分子框 0/1”；主 Agent 根据历史和信息缺口确定探索任务，子 Agent 无须用户手工提供 `blk`。
- 分子权威数据来自 `documents.molecular_result`：`figures[].index` 是图表处理序号，`figures[].molecules[].index` 才是分子框编号。聊天按唯一精确 `blob_ref` 匹配，歧义不猜配；读取当前权威结果，不冻结历史快照，不改变消息原图引用或数据库 Schema。

### 修复

- 前后端统一排除 `confirmed_index=null` 或 `belong_to` 非空的合并前条目，不递归绘制内部子元素；保留合法空文本合并区域，避免重复框和编号错位。弹窗子图注/脚注与主字段去重。
- 单页渲染和右侧版面均使用干净 `origin.pdf`，叠加合并块框及编号，避免使用已有旧框的 PDF；按各页实际尺寸校验坐标映射。
- 选块后复用已存 bbox/index/结构生成标注图，不重复检测识别；通过显式 `context_image` 契约自动进入下一轮模型上下文。无效图像声明明确失败。
- 过程预览识别实际裸 64 位图像引用及旧前缀格式，从选块结果提取自动附图；工具追踪保留参数对象，回看接口安全兼容历史 repr，避免字符串二次编码。修复查看器真实 DOM 引用及异步滚动时机。

### 文档

- 同步后端 `docs/code-map.md`、前端 `web/docs/CODEMAP.md` 的代码入口、数据流、编号及权威 JSON 契约，清理旧编号说明；相关设计与使用说明已随实现更新。

### 验证

- 本轮实现阶段实际运行：ruff format --check、ruff check、严格 mypy、前端 build 和 test:layout 通过；完整 pytest 为 **344 passed、1 skipped**（未配置 `TEST_DATABASE_URL`，PostgreSQL 集成未执行）。
- 真实 Chromium 逐页核对论文 17 页：合并区域数量及编号一致，第 2 页区域为 0～7；图表分子框为 0、1，点击框 1 显示对应结构，无浏览器运行异常。
- 真实前端对话仅输入“分子框0和1分别是什么”，追问“再检查分子框1”：自动上下文定位第 2 页区域 3，子 Agent 查看已有标注图并补充分子参考，过程卡片显示原图和 673×320 标注图。测试会话：`conv_01M9B6T5ACZSMXC2PXSY35RG7R`。模型自然语言转写结构仍可能出错，本项验证不代表化学结构准确性保证。
- 聊天图表实检：关闭右侧查看器时仍显示框 0、1；点击框 1 放大并打开详情，刷新后框号保留，无浏览器运行异常。此次文档归档只核对记录与代码，不重复执行全量测试。

## [Unreleased] - 2026-12-08 · 选块后显示分子 bbox 与结构对应编号

### 变更

- inspect_layout_block 选定图表后，复用预处理保存的 bbox/index/结构结果生成分子标注图，blob_ref 指向带框号 PNG，source_blob_ref 保留原图；不重新检测或识别。
- 图中编号与分子参考 annotation_label 一一对应，直接使用已存 `molecules[].index`（0、1、2）；分页只切换结构条目，图像保留全部框且编号稳定。前端框号与选图摘要同步。

### 修复

- 已有分子结果时，子 Agent 不再只收到无标注图而无法将结构对应到具体分子。没有同图结果时明确未标注；尺寸不一致、bbox非法或索引重复时明确失败。

### 文档

- 明确预处理实际保存的是原图与 JSON 检测/识别结果，标注图按需重建；更新区域探索设计、README 和代码地图。

### 验证

- ruff format --check、ruff check、严格 mypy、前端 npm run build 和 npm run test:layout 通过。
- 本次定向测试30项通过，覆盖框线像素坐标、图像尺寸、来源保留、分页标注图/编号稳定、分子结构与框号对应、失败条目保留及非法数据拒绝。
- 全量 pytest：339 passed、1 failed、1 skipped；失败为本次未修改的文档解析路径 test_reparse_after_done_is_allowed（预期202，实际409），单独复跑仍失败；PostgreSQL 因 TEST_DATABASE_URL 未配置跳过。未进行真实模型或浏览器端到端验收。

## [Unreleased] - 2026-12-08 · 单页合并块编号与分子参考关联

### 新增

- render_pages(single) 使用干净 origin.pdf 按 layout 合并块绘制红框与0起始合并区域编号，返回有界块目录；inspect_layout_block 按块引用加载原图或无标注裁剪块，分页读取同图已有分子参考，已接入 doc_qa/explorer。
- 区域身份使用页内合并块编号，分子框编号使用块内已存检测索引；分子数据按完整图像路径与 blob_ref 版本匹配，缺失/处理中/失败/版本不符明确返回。
- 前后端共享编号 fixture 与 Node 纯函数检查脚本（npm run test:layout）。

### 修复

- 后端块编号过滤与前端统一，纯图片、脚注或子块文本块不再导致后续编号错位。
- 前端版面模式使用干净原稿叠加热区，避免 MinerU merged.pdf 内嵌旧编号与新编号混淆；按各页实际尺寸映射，比例错误显示提示。
- 选图上下文即使无成功分子识别也保留页码、块号及图像引用；弹窗/摘要拒绝附加陈旧图像版本的分子结果。

### 文档

- 新增页面区域探索设计，更新 README、探索设计及前后端代码地图；按需完整分子识别流水线仍未接入 Agent。

### 验证

- ruff format --check、ruff check、严格 mypy 通过；完整 pytest：334 passed、1 skipped（未设置 TEST_DATABASE_URL，PostgreSQL 集成未执行）。
- npm run build、npm run test:layout 通过；两图分子隔离/分页/旧图版本拒绝、坐标校验/旋转/无标注裁剪及嵌套探索工具链均有确定性测试。
- 仓库真实论文 origin.pdf + layout.json 的17页标注渲染通过，并目视核对第2页框选；未进行真实模型或浏览器端到端验收。

## [Unreleased] - 2026-12-08 · 追问探索任务交接

### 新增

- explore_document 支持有界结构化 task：明确对象、区分来源的历史背景、待确认问题和完成标准；主 Agent 根据相关历史派发，新子 Agent 不继承整段对话。历史引用必须重新取证，不自动授予引用资格。
- 完整输入参与探索缓存键；成功探索任务与 findings 一起保存在子 run.outputs，便于追溯。

### 变更

- 保留 query 与可选锚点、兼容旧调用；task 暂为可选，新调用由提示词引导填写。无额外规划模型调用；模型交接的语义完整性尚无自动保证。

### 验证

- ruff format --check、ruff check、严格 mypy 通过；全量 pytest：329 passed、1 skipped（未设置 TEST_DATABASE_URL，PostgreSQL 集成未执行）。沙箱内 SQLite 异步测试等待停滞后，改在沙箱外完成验证。
- 新增跨轮追问交接与上下文隔离、参数/白名单拒绝、任务变化缓存隔离和成功任务归档测试；未进行真实模型端到端验收。

## [Unreleased] - 2026-12-08 · 每轮 LLM 判断展示（ReAct 三要素补全）

### 新增

- **每轮完整三要素展示**（判断 → 工具请求 → 结果）：主流程模型轮与探索轮次卡的模型响应文本改为显式「LLM 判断」分区（`ChatMessages.vue` 主流程 + `ExplorationBlock.vue` 探索轮次卡，浅底分区样式），模型响应有文本时与工具调用请求/结果并列展示——此前响应文本无标签裸贴、且工具调用轮常无文本。
- **判断要求注入提示词（数据层根因）**：doc_qa 与 explorer 系统提示加「每轮发起工具调用前，先用一句话写明本轮判断——要确认什么、为何走这条路」；探索任务文本（子 agent 首轮输入）末尾显式重复该要求（首轮 user 消息近因强化——实测仅系统提示时 explorer 判断文本仍全空，加任务文本后 5/5 轮全部输出）。

### 验证

- ruff format/check、mypy 通过；`npm run build`（vue-tsc + vite）通过；后端已重启。
- **真实端到端两轮验证**（真实 GPT vision）：①主 run（doc_qa）模型轮判断文本出现（「我会先检索…确认检索到的段落是否包含完整实验条件」「检索结果指出 26 的不对称路线在 Scheme 5…我将继续查原文核实」）；②explorer 5 轮判断文本全部出现（「本轮先定位 Scheme 5…」「本轮已定位 Scheme 5 在第9页；现需细读 Scheme 图示」「本轮将视觉核对 Scheme 5 的图中条件脚注」…），且探索链路走完整渐进下钻（search 定位 → render_pages 渲染细读 → load_image 视觉核对 → submit_answer）；提交轮（submit_answer）无判断文本属预期（答案本身即产出）。

## [Unreleased] - 2026-12-08 · render_pages 调用引导补强与探索预算调参

### 变更

- **视觉链路引导补强**（真实运行数据显示 `render_pages` 三次探索零调用——引导网络全部汇入 `lookup_figure→load_image`，`render_pages` 只有出口没有入口，"需要视觉确认"无判断标准）：`render_pages` 工具描述补适用场景（已定位相关页、需查看版面/跨页上下文/图中 caption 之外内容时；渲染后立即 `load_image` 查看）；`search_layout` notice 增加视觉分支（命中页涉及图表内容本身时用命中 `page_idx` 渲染查看）；`list_figures` notice 增加整页版面分支；explorer 系统提示明确"图表内容本身（结构式/数据点/趋势/表格数值）必须视觉确认"的判断标准与降级要求（仅凭 caption 的图形结论 confidence 降级并写入 gaps）。
- **渐进式视觉下钻策略**（用户确认的探索路径）：`search_layout` 效果不佳时 → `render_pages(style=grid)` 渲染锚点页/命中页的**临近页拼图概览参考** → 需进一步信息时 `render_pages(style=single)` **细读具体某一页**，每次渲染后立即 `load_image` 查看。落地于 explorer 系统提示、探索任务文本（锚点页存在时提示"优先锚点附近检索 + 检索不佳先 grid 概览"）与 `render_pages` 描述（grid=概览 / single=细读的探索深度语义）。
- **探索预算调参**（引导期先保证功能正常性，成本优化后续）：explorer 预算 8 步/8 模型/12 工具/240s → **16 步/16 模型/24 工具/480s**；`explore_document` 外层超时 360s→600s（覆盖内部 480s 留余量）；doc_qa wall time 600s→900s（容纳提升后的探索内部预算）。

### 验证

- ruff format --check、ruff check、mypy 通过；全量 pytest 通过（`test_explorer.py` 预算断言同步 480s，工具契约测试不依赖描述文案，无回归）。
- **真实端到端已验证**（临时后端 18092 + 真实 GPT vision + 17 页论文会话，带 Figure 1 图像提问合成路线）：主 agent `search_document` → `explore_document`（query 含充分信息需求描述）→ explorer 子 agent 完整渐进下钻——`search_layout` → 并行 `search_document`×2+`search_layout`×2+`list_figures` → **`render_pages(pages=[0,1], style=grid)` → `load_image`（渲染拼图 blob，渲染后立即查看）** → `search_document` 复核 → `submit_answer`；findings（confidence=high）的 gaps 明确记录"图中化学结构已在页 1 视觉确认"——视觉证据进入探索结论；最终答案如实回答论文未给出该两个化合物的合成路线（引用 seg_11）。对比补强前三次探索 `render_pages` 零调用，引导生效。

### 修复

- **并行工具轮次错乱**（「第 1 轮」卡停在「进行中…」、后续轮次错位）：一轮模型响应可并行发起多个工具调用（如 search_layout + search_document + list_figures 同时），各 tool_call 子行按**完成时间**排序——先完成的排前面，轮次合并逻辑假设「model 后紧跟唯一同名工具」从而失配（发起者卡无工具数据、状态永远「进行中…」）。修复：轮次渲染改为**按模型轮分组**——model 步骤开新轮，其后全部 tool 步骤归入同一轮（容忍任意完成顺序），轮头显示发起的全部工具名，卡内每个工具一个小节（参数/结果/失败原因/缩略图）；轮状态 = 全部完成/任一失败/进行中。

### 验证

- `npm run build` 通过；真实会话浏览器验证（并行轮）：「第 1 轮 · search_layout、search_document、list_figures」完成态，卡内三个工具小节各带参数与结果，后接第 2 轮与提交卡——与 children 端点数据（MODEL tool_calls 三元 → 三个 TOOL 子行）严格对应。

## [Unreleased] - 2026-12-07 · md 检索质量改进（停用词 + 词干归一 + REFERENCES 降权）

> 本节下方编号展示及浏览器记录保留当时实测结果；当前区域与分子编号以 2026-12-09 条目为准。

### 变更

- `search_document` 检索打分改进（`documents/tools.py`，无协议改动）：**停用词过滤**（~70 个高频虚词不参与打分，消密度噪音）；**轻量词干归一**（剥 -ies/-es/-s/-ing/-ed/-ion/-al/-ly 后缀，剥后长度 ≥3；含数字的代号类 token 不动——LY3154207/D1 截断即失配）——modulator/modulation、clinical/clinically 变体互认提升召回；**REFERENCES 章节降权 0.2**（heading_path 判定，人名堆吸词撞车的检索价值极低；降权不删除，score 带权重）。query 改写仍由主 agent 自主完成（用户确认不做语义向量）。

### 验证

- 新增 2 项测试（`test_doc_qa.py`：变体互认命中正文段、REFERENCES 段降权且正文段排前）+ 既有 28 项检索相关测试全过；ruff format/check、mypy 全绿；后端已重启。
- 真实文档实测（此前产生 `seg_117` 人名噪音的同一条 query）：前 5 命中全部变为正文段（seg_11/12 INTRODUCTION、seg_64/40/55 RESULTS），第 1 名即含「II 期临床」论据的 seg_11；REFERENCES 段退出前 5。

### 变更

- **空壳块不渲染不占编号**：MinerU layout 产物含无内容块（本样例 146 块中 23 个无 text/caption/footnote/子块/图片路径）——前端 `parseLayout` 过滤后热区/角标只含**有内容的合并块**（146→123），后端 `search_layout` 编号改为内容计数器（跳过空壳块，同口径）。两边编号体系对齐：`blk:{page}:{i}` ↔ 悬停角标 `i+1`，逐块实证一致（第 2 页 6 个内容块：`blk:1:2` ↔ 角标 3 = image_body Figure 1）。
- 引用展示链路不变：`blk:X:Y` → 「第 X+1 页 · 块 Y+1」（formatRef/humanizeRefs 全量文本适用），与角标对应可人工定位。

### 验证

- `test_explorer.py` + `test_document_viewer.py` 29 项通过（fixture 块均有内容，编号语义不变）；ruff/mypy 全绿；前端 build 通过；后端已重启。
- 真实样例逐块对齐脚本验证：前端过滤块序 ≡ 后端可检索块序（数量与顺序完全一致）；浏览器实测热区 123 个（空壳块不再渲染）。

### 变更

- **块编号展示最终形态（用户确认保留）**：查看器热区块角标（页内合并块编号，1-based）与引用展示的「第 X 页 · 块 N」保持对应；`blk:{page}:{i}` 的 i 即 `para_blocks` 合并块页内索引（后端 search_layout enumerate 与前端热区层 v-for 同一数组同源）。

### 修复

- **模型引用错位根因**：`search_layout` 的 `refs` 只进协议层（`ToolResult.refs` → seen_refs → 校验），`data.hits` 里没有每条的块编号——模型拿 notice「可用 blk:{page}:{i} 引用」却不知道 i 是几，**自行拼造编号**（如把第 2 页 text 块写成 `blk:1:1` 冒充 Figure 1 图注），前端按编号定位时对不上。修复：每条命中自带 `ref` 字段（与 refs 同源生成）；notice 明确「引用结论时必须使用该 ref，不要自行拼造编号」。
- 前端编号体系核实无误：`blk:{page}:{i}` 的 i = `para_blocks`（合并块）页内索引，与查看器热区层 v-for 同一数组（悬停角标一致）；`_block_text` 已兼容 text/caption_text/img_caption 数组/sub_blocks caption 四种形态，caption 可被检索。

### 验证

- `test_explorer.py` 18 项通过（新增断言：hits 每条 `ref` 以 `blk:0:` 前缀且均在 `result.refs` 中；caption 形态命中同样带 ref）；ruff/mypy 全绿；后端已重启。
- 真实 layout 数据核对：第 2 页 `para_blocks[1]` 确为 text 块、Figure 1 图注在 `para_blocks[3].sub_blocks`——旧探索记录里 `blk:1:1` 指向 text 块属模型历史错误引用（findings 已固化，新探索不再发生）。

### 新增

- **引用 ref 人类可读化**：`lib/layout.ts` 新增 `formatRef`/`refHasPage`——`blk:{page}:{i}` → 「第 {page+1} 页 · 块 {i+1}」（i 是 para_blocks **合并块**页内索引，与后端 `tools.py:436` 的 enumerate 同源）、`page:{n}` → 「第 n+1 页」、`seg_n` → 「检索段落 n+1」（切段在 merged.md 文本层，结构上无页码——如实不虚构定位）、`sha256:…` → 「图像 …」截短。展示统一 1-based；悬停保留原始 ref。
- **查看器块编号角标**：`PdfPage` 热区层每块左上角显示页内编号（1-based，与引用展示一致；淡显、hover 加深）——引用的「第 X 页 · 块 N」可直接人工定位。citations 与探索 findings 引用、submit 答案卡的引用列表均经格式化；findings 的 `pageIdx` 仅在 ref 不含页码时补充。
- **内联引用普适可读化**（`lib/layout.ts` `humanizeRefs`，幂等替换）：模型在**所有输出文本**里写的机器引用统一转为可读——组合括注「（blk:1:1，PDF第2页/0起始页1）」整段替换为「[第 2 页 · 块 2]」（不保留括号与冗余页码注释）；散置 `blk:X:Y` → `[第 X+1 页 · 块 Y+1]`、`page:N` → `[第 N+1 页]`、`seg_N` → `[检索段落 N+1]`、`PDF第N页/0起始页M` → `PDF第N页`。应用面：MarkdownContent（主回答正文/流式）、探索折叠头摘要（query/conclusion/error）、思考流、模型轮文本（主流程与子 agent）、relevance/gaps、任务行、submit 答案摘录。**不转换**：findings 的 quote（论文原文摘录，改动即失真）与工具结果 JSON（工具原始输出如实展示）。

### 验证

- `npm run build` 通过；Node 冒烟断言 8 例（中英文括号组合括注整段替换 / 散置 blk / page: / seg_ / 冗余页码注释 / 幂等不重复转换 / 无引用文本不动）全过；真实会话浏览器验证：citations「检索段落 12 / 第 2 页 · 块 2」、探索折叠头摘要内联引用全部转换（`（blk:1:1，PDF第2页/0起始页1）` → `[第 2 页 · 块 2]`，无 `blk:`/`0起始` 残留）、查看器第 1 页块角标 1/2/3 正常。

## [Unreleased] - 2026-12-07 · 主流程每步参数与提交内容展示

### 新增

- **主 agent 每一步的内容展示**（回看过程轨迹）：工具条目徽标下渲染**参数键值行**（`search_document` 的 query/limit、`explore_document` 的 query/锚点——与子 agent 轮次卡同一 `parseToolArgs` 模式，参数中的 blob 引用渲染缩略）；`submit_answer` 条目显示**「提交最终答案」卡**：答案摘录（消息正文前 400 字）+ 引用列表；新增 **`validation` 校验步骤**（children 端点 `_step_dict` 新分支：runs 表 validation 子行的 status ok/failed）——「✓ 答案校验通过/✗ 未通过」。参数解析抽 `lib/exploration.ts` `parseToolArgs` 共用（ExplorationBlock 轮次卡同源）。

### 验证

- `npm run build` 通过；`ruff format/check` + `mypy` 全绿；`test_explorer.py` 18 项通过；后端已重启，实测 children 响应：tool 条目含 args（`{"query": "Figure 1 LY3154207 ASP4345 …", "limit": 5}`）、explore_document 参数完整、VALIDATION ok=True。
- 真实会话浏览器验证：search_document 参数、explore_document 参数（完整 query）、嵌套探索区块、「提交最终答案」卡（摘录+引用 seg_11、blk:1:1）、「✓ 答案校验通过」全部渲染。

## [Unreleased] - 2026-12-07 · 探索过程层级叙事（主/子 agent 流程重组）

### 新增

- **两层过程叙事**（用户确认的结构：主 agent 问了什么/调了什么工具 → explore_document 下嵌套子 agent 全过程（用什么工具、得到什么回答、返回什么）→ 主 agent 拿到结果继续作答）：
  - 后端 `GET /runs/{run_id}/children` 响应新增 `agent_steps`（主 run 的模型轮与工具调用序列，含 explore_document；explorer 子 run 行不混入）；步骤行转换抽 `_step_dict`/`_child_steps` 复用；
  - 前端 `lib/exploration.ts` 重构：`AgentFlowStep` 主流程条目——`explore_document` 按出现顺序与 `explorations` 配对挂接（缓存命中的调用跳过配对）；`ExplorationState` 增 `findings`（返回给主 agent 的引用列表/缺口/置信度）与 `hostCallId`（实时态关联宿主）；
  - 流式气泡：主 agent 工具徽标按时间线渲染，`explore_document` 徽标（标注「派生子 agent 探索」）下方**缩进嵌套**探索区块（`explore.start` 时按最近进行中的宿主调用关联）；
  - 历史回看「过程轨迹」：完整主流程时间线（模型轮 → 发起 X / 工具卡 + 结果）+ 嵌套探索区块；空态提示改「无过程记录或已清理（7 天）」。

### 变更

- `ExplorationBlock` 内部重组：回看时**模型轮与其发起的工具调用合并为「第 N 轮 · 工具」单卡**（原先两条卡重复表达同一件事）；卡片顺序 = 任务 → 轮次卡 → 提交最终答案 → **「返回给主 agent」区**（conclusion + `[kind] ref · 第 N 页` + 摘录 + 相关性 + 信息缺口 + 置信度）；实时态仍为工具卡序列 + 思考流（findings 完整版仅回看有——SSE explore.end 有界）。

### 验证

- `npm run build` 通过；`ruff format/check` + `mypy` 全绿；`test_explorer.py` 18 项通过；后端已重启，实测 children 响应 `agent_steps` 5 条（search_document → explore_document → submit_answer）+ explorations 1 条。
- **真实会话浏览器验证**（Playwright 打开会话页 → 点「🔍 过程轨迹」）：主流程时间线 → explore_document 徽标下缩进嵌套探索区块（折叠头完整 conclusion）→ 展开后轮次卡（第 1/2 轮 · search_layout 参数+结果）→ 「返回给主 AGENT」区（findings 三条 [figure]/[text] 引用含页码摘录相关性、信息缺口、置信度 medium）→ 模型轮 → 发起 submit_answer。

## [Unreleased] - 2026-12-07 · 探索工具执行结果展示（回看）

### 新增

- **工具卡执行结果区**（回看态）：children 端点 tool_call 步骤已有 `outputs.output`（工具结果文本，追踪层 200 字摘要）、`refs`（数量）、`truncated` 落库，但未透出 `error` 且前端未展示。后端补透出 `error`（工具失败原因，`r.error.message`）；前端工具卡在参数之后展示**执行结果**：JSON 可解析则美化缩进显示（截断 JSON 解析失败 → 原文如实展示），附元信息行（引用数、截断标注），工具失败原因红色显示——「调用了什么、返回了什么」每一步闭环。实时态 `explore.tool.end` 事件按协议不含结果（事件有界），结果经 `message.end` 后回看可见。

### 验证

- `npm run build` 通过；`ruff format/check` + `mypy` 全绿；`test_explorer.py` 18 项通过；后端已重启，实测 children 响应含 `output/refs/truncated/error` 字段。

## [Unreleased] - 2026-12-07 · 探索过程模型轮步骤还原（"5 步只展示一点点"根因）

### 修复

- **模型轮步骤空壳展示**：explorer 的模型响应是纯 tool call（`outputs.content` 为空、回看 `text` 全空），模型轮卡只显示「模型轮响应」空标签——「已探索 5 步」却只看到 2 个工具卡。根因：runs 表 model_call 子行的 `outputs.tool_calls`（该轮发起的工具名，含 `submit_answer`）一直落库但 children 端点未透出。
  - 后端 `api/agents.py`：model_call 步骤新增 `tool_calls` 字段（`outputs.tool_calls` 透出）；
  - 前端模型轮卡三态渲染：`submit_answer` → 「提交最终答案」强调卡（绿色实线）；其他 → 「模型轮 → 发起 search_layout」；`text` 非空时附响应文本。回看展开后每一步可见：模型轮（发起 X）→ 工具执行卡（参数+缩略）→ … → 提交最终答案。
- `submit_answer` 的 tool_call 子行不落库（不经过 `_execute_tools`）——实时态有该步骤徽标、回看由模型轮 `tool_calls` 承载，两端一致展示。

### 验证

- `npm run build` 通过；`ruff format/check` + `mypy` 全绿；`test_explorer.py` 18 项通过（children 断言按 `.get("name")` 匹配，新增字段无回归）；后端已重启，实测 children 响应含 `tool_calls: ['search_layout'] / ['submit_answer']`。

## [Unreleased] - 2026-12-07 · 探索过程展示修复（每步完整可见 + 强制换行）

### 修复

- **步骤完成后参数消失**：`ExplorationBlock` 工具徽标沿用主级「进行中显示 args、完成后只剩 完成/失败」模式，导致已执行步骤的参数不可见（过程不全主因）。改为步骤卡：工具名+状态行 + **参数详情键值行持久显示**（`args_summary` 解析 JSON 逐行，解析失败原文显示，完成后不消失）。
- **长文本不换行**：探索区块思考流/参数/模型轮文本/conclusion/error 及主级 `.tool-badge .args` 缺 `overflow-wrap: anywhere`——长 token（SMILES / blob_ref / URL）撑破容器宽度，后续内容不可见。全部文本容器补强制换行。
- **`load_image` 看图不可见**：后端 `explorer.py _args_summary` 120 字截断把 `{"blob_ref":"sha256:…"}` 截成残缺 JSON（无法解析）。截断放宽至 500 字（blob_ref 完整到达），前端把参数中 `sha256:` 引用渲染为 84px 图像缩略（`blobUrl`）——「看了哪张图」直接可视化（`render_pages` 渲染产物同理）。主 agent 徽标的 120 字截断不受影响（`api/conversations.py` 独立实现）。
- **回看只有工具步骤**：children 回看转换丢弃 model_call 步骤，回看时模型轮全无。改为保持后端 `started_at` 时序穿插映射——「模型轮响应」摘要文本（dim 虚线卡）与工具步骤交替展示，「每一步」完整还原（实时态由 token 思考流承载，不受影响）。

- **折叠头单行省略观感**：折叠头摘要原为 `nowrap + ellipsis` 单行截断 + JS 120 字截断（「内容不完整」的另一来源）。改为**完整显示不截断**（可换行、无省略号，conclusion/error 全文）；思考流可视高度 180→240px。

### 验证

- `npm run build`（vue-tsc + vite）通过；后端 `ruff format --check` / `ruff check` / `mypy` 全绿；`tests/unit/test_explorer.py` + `test_streaming.py` 26 项通过（事件断言不含 args_summary 长度，放宽无回归）。
- **真实浏览器回归**（Playwright + 构建产物 CSS + 与组件同构 DOM 的静态复现页，含超长 SMILES / 72 位 hex blob_ref / 无空格长 token）：正常布局宽度下思考流、参数行、blob_ref、conclusion、error、模型轮摘要、主级徽标 args 全部正确换行；布局宽度链（grid `minmax(0,1fr)` / `.chat min-width:0` / `.msg max-width` / `.explore-block max-width:100%`）实测无撑破。
- **注意**：`args_summary` 500 字是后端 Python 改动，**必须重启后端进程**才生效（旧进程仍 120 字截断 → `load_image` 的 blob_ref 残缺 → 参数不完整且缩略图无法渲染）；前端旧产物同理需重新构建/强刷。
- 浏览器验收待真实论文联调：步骤卡参数持久显示、`load_image` 缩略图、回看模型轮穿插、长 SMILES/conclusion 换行。

## [Unreleased] - 2026-12-03 · 子 Agent 探索过程展示前端（web/）

### 新增

- **探索过程实时区块**（`web/src/components/ExplorationBlock.vue`）：SSE `explore.*` 事件驱动（`stores/app.ts` `handleSse` 新增 5 分支、`StreamingState.explorations` 按 `explore_id` 区分多轮探索），在流式气泡的工具徽标与正文之间渲染子 agent 思考文本流（`explore.token` 累积、区内自动滚动）+ 步骤徽标（复用 `.tool-badge` 状态机）；`explore.end` 后自动折叠为「🔍 已探索 N 步 · conclusion」摘要行，点击展开/收起（折叠本地 ref 不进 store）；失败态红色「🔍 探索失败 · 原因」并如实展示已执行步骤与完整失败原因。
- **历史回看「探索轨迹」**：历史 assistant 消息（`run_id` 非空）尾部按钮 → 懒加载 `GET /api/v1/runs/{run_id}/children`（`api/client.ts` 新增 `getRunChildren`）→ `lib/exploration.ts`（新建纯函数库）转换回 `ExplorationState` 形状复用同一区块组件渲染（默认折叠）；`explorations: []` 灰字提示「探索记录已清理（7 天）或本次回答无探索」；加载失败显式 alert 不静默；会话内缓存按 `run_id` 键控、切会话即弃（权威在后端）。
- **类型契约**（`src/types/index.ts`，与后端实现逐项对齐）：`SseExplore*` 五事件（`explore.end.error` 为条件键、失败时 `conclusion` 为空串，前端归一 null）；children 端点 `RunChildToolStep`/`RunChildModelStep` 判别联合（两种 `run_type` 键集不同）、`ExploreFindings` 系、`RunExploration`/`RunChildren`（`status` 为 stop_reason 原文，放宽 string）；`SseEvent` 联合扩展 5 成员。
- **`context_note` 页码锚点**：`lib/molSummary.ts` `buildMoleculeContextNote` 签名扩展为携带页码的 picks，每图段尾括注「（该图位于文档第 N 页）」（page 0-based 显示 +1，与 Composer chips 同源），主 agent 发探索 query 时天然带页码锚点。

### 变更

- `stores/app.ts` `send()` 的两处 `streaming` 重置点同步携带 `explorations: []`（`message.end`/取消/错误的权威替换语义不变：流式区块随重置消失、回看入口接管）；分子摘要调用处改传全量 `contextPicks`（含 page）。

### 验证

- `npm run build`（vue-tsc -b + vite）通过；IDE 无新增诊断。
- Node 冒烟（esbuild 打包 `molSummary.ts` 为 ESM 后断言，跑完即删）：两图段尾分别括注「（该图位于文档第 1 页）/（该图位于文档第 3 页）」、markush esmi 追加、`detect_only` 不入摘要、空 picks/未知图返回 null。
- 真实论文手动验收（`web/docs/EXPLORER-PLAN.md` §7 十二项：实时区块/折叠/多轮/失败态/message.end 权威替换/回看懒加载/刷新后重看/`context_note` 页码逐字/7 天清理提示）待浏览器联调执行。

## [Unreleased] - 2026-12-03 · 子 Agent 自主探索后端（explorer 嵌套 Runtime）

### 新增

- **explorer 探索子 agent**（`drugpaper/documents/explorer.py`，设计见 `docs/design/explorer-subagent.md`）：主 agent（doc_qa）上下文不足时调用 `explore_document` 工具，在一次工具调用内派生独立 explorer 子 Runtime（独立 thread / 独立预算 8 步 8 次模型调用 / `parent_run_id` 挂主 run、共享 `trace_id`）到论文原文自主检索，以 `ExploreFindings`（Schema 校验：query/findings[ref+页码+摘录+相关性]/conclusion/gaps/confidence）结构化回填主上下文。工具内嵌套 Runtime 的形态零 Runtime 核心语义改动；探索结束（成功/失败）即删子 thread checkpoint（回看走 runs 表）；同 `(run, scope, query, 锚点)` 幂等缓存；runner 经惰性 provider 注入绕开构造环。
- **探索工具链**（`documents/tools.py`，scope_id=document_id，均前置校验绑定与 parsed 状态）：`search_layout`（layout.json 块级检索，兼容 `text`/`caption_text`/`img_caption`/`sub_blocks` caption 形态，块引用 `blk:{page}:{i}` 进 `ToolResult.refs` 走引用闭环）；`list_figures`（按页列图表块 caption+路径，refs 为空——需 `lookup_figure` 解析后才可引用）；`render_pages`（origin.pdf 渲染整页 JPEG / 2×2 拼图，0 起始页码 1–4 页，产物写回 BlobStore 以 blob_ref 作引用）。渲染共享实现 `tools/pdf_render.py` 从 `skills/pdf_pages` 移植（Skill 冻结快照不动，P1 统一共源）。
- **`explore.*` SSE 事件**（`api/conversations.py`）：`explore.start / explore.token / explore.tool.start / explore.tool.end / explore.end`，`explore_id` 贯穿一轮内的多次探索；发射链路为 `ToolContext.stream` 执行副本（`_execute_tools` 内 `model_copy` 注入，`exclude=True` 保证回调对象不进 checkpoint）→ 工具内代理回调包装子 agent 事件直达外层 SSE 队列。非流式请求路径探索照常执行、不发射事件。
- **`GET /api/v1/runs/{run_id}/children`**（`api/agents.py`）：主 run 的探索子运行树（explorations[]：query/status/steps[tool_call+model_call 摘要]/findings 原文）供前端回看折叠卡渲染；无探索返回空列表；跨用户与不存在统一 404。
- **7 天清理**：`Services.purge_expired_explorations`（删 explorer 行 + 其子行 + 对应 `runs/<run_id>.jsonl`；`ended_at` 为空不清理、非 explorer 不动），`app.py` lifespan 周期任务每 24h 一轮；结论不受影响（最终回答与引用在 messages/blob，ref 均不指向子 run）。

### 变更

- `AgentDefinition` 新增可选 `answer_model`（业务 Agent 声明自己的最终答案 Schema，默认 `AgentAnswer`）与 `optional_scope_tools`（条件注册工具未注册时**静默不开放**，不触发装配失败——显式失败语义保留给必选工具缺失）；`AgentRunner` 构造新增 `agents` 注入合并（宿主层定义业务 Agent，框架零业务 import——explorer 由 `Services.runner()` 注入）；`run/resume` 新增 `parent_run_id`/`trace_id` 透传（`ToolContext` 字段与 tracer 链路已有）。
- doc_qa 开放 `explore_document` 并调整预算为 600s/12 次模型调用（原 180s 会被内部 240s 探索拖垮），系统指引明确"上下文不足时发起探索、探索失败如实基于有限信息作答"。
- findings 原文不经 tracer 落库（DbTracer payload 恒过 summarize 截断且 run_end 不写答案）：`explore_document` 成功后直接 UPDATE explorer 子 run 行 `outputs.findings/explore_id`（子 run 已 flush，无写竞态；失败仅告警不阻断回填）。
- `StreamCallback` 协议新增 5 个 `on_explore_*` 方法（默认空体，显式继承即得默认行为）；`_QueueStreamCallback` 转发五事件；`AgentRunner` 的 agents 字典在构造时快照合并（运行中改 `DEFAULT_AGENTS` 不再生效，对应测试已改注入语义）。

### 验证

- `ruff format --check drugpaper tests skills`、`ruff check drugpaper tests skills`、`mypy` 全绿；全量 pytest 325 passed、1 skipped（未设置 TEST_DATABASE_URL）。
- `tests/unit/test_explorer.py` 18 项覆盖设计 §12 全部计划：三工具契约与显式失败（命中/空结果/越界/重复页/>4 页/origin 缺失/未解析/未绑定）、嵌套往返（主 thread 无探索消息断言 / 子 thread checkpoint 已删 / 子 run 挂 parent+共享 trace / findings 落库 / 可选分子工具静默降级 / 无递归）、幂等缓存（同参数命中、不同锚点不命中）、预算耗尽与子 runtime 异常的显式 ok=false、探索失败主轮不中断（端到端）、SSE 事件序列与多轮 explore_id 递增、children 端点（含跨用户 404）、7 天清理（行+子行+jsonl、运行中与 7 天内保留、非 explorer 不动）。`test_pdf_render.py` 5 项覆盖渲染/拼接底层（JPEG 魔数、2×2 网格、页码校验、非 PDF 拒绝、>4 页拒绝）。

## [Unreleased] - 2026-12-03 · 原生 Skill Creator 与编写指导

### 变更

- `skills/skill_creator/` 生成项目原生格式：Manifest、SKILL.md、输入输出 Schema、prompt/Python 入口与确定性回放。采用项目下划线命名，可限制 available_tools/model_tasks；官方 Codex 原包及来源 hash 完整保留在 upstream/ 和 upstream.json。
- 丰富 SKILL.md 的需求拆解、实现选择、资源组织、修改流程与自检，新增框架契约、Prompt 编写、Python 编写及质量验收四份参考资料。运行时把相关指导实际注入生成模型；详细说明不挤占发现卡预算。
- 生成包检查采用真实框架加载器，覆盖声明、Schema、Python 语法、路径、回放输入与工具桩；prompt 回放必须提供模型桩并与 Schema/expect 一致。Schema 限制为本地引用，避免静态检查解析外部资源。
- 生成代码与 Jinja 不自动执行，结果仍为 needs_review、static_validated、replay_status=pending；可信代码通过既有注册回放后才能激活。README 明确静态检查、回放与真实语义质量的区别。

### 验证

- `ruff format --check drugpaper tests skills`、`ruff check drugpaper tests skills`、`mypy` 和生成器入口 strict mypy 通过；Skill Creator 加载无错误/警告，L0/L1 为 28/199 tokens。
- 全量 pytest：302 passed、1 skipped（未设置 TEST_DATABASE_URL）。25 项 Skill Creator 测试覆盖原包 hash、实际指导注入、加载/发现、参数和白名单、无效声明/Schema/入口/回放拒绝、Artifact 保存与失败记录，以及生成包保存→注册双用例回放→Agent 工具调用的完整链路。

## [Unreleased] - 2026-12-02 · 分子可视化前端（弹窗叠加 / 点击详情 / context_note 注入）

### 新增

- `web/` 图表块弹窗（`BlockPopup`）图片上新增**分子 bbox 叠加层**（`MoleculeOverlay.vue`）：`bbox / figure.width|height` 百分比定位（与弹窗图同源零换算，不依赖图片加载时序与 resize）；红实线（`recognized`，含黑底编号角标）/ 橙虚线（`detect_only`）/ 灰虚线（`failed`）三态样式；仅分子框激活 pointer-events，不遮挡图片交互。
- 点击分子框弹出**单分子识别结果卡**（`MoleculeDetail.vue`）：图片容器底部中央定位（防小图溢出）；SMILES 等宽展示可复制（`smi ?? esmi` 兜底）、markush 分子附 E-SMILES 原文与 markush/SRU 徽标、置信度；`detect_only`/`failed` 如实显示失败原因；Esc 优先于弹窗关闭。
- 弹窗头新增**分子状态条**：`molecular_status` 非 done 时显示（"分子识别中 (x/y)" 轮询进度 / "未配置" / 失败原因），不阻断既有图片与 caption 展示（`Promise.allSettled` 语义：分子层失败独立降级）。
- **`context_note` 注入**：`send()` 对待发送 chips 中带图表来源的，经 `lib/molSummary.ts`（新建纯函数）按用户确认格式生成分子摘要（"图中红色方框，编号为0的分子，smiles为…"，markush 附 esmi，多图分段），随消息作为 `context_note` 发送（`sendMessage`/`streamMessages` 增可选参数，无 recognized 分子不携带）；气泡展示保持用户原文（后端契约）。Composer chip 追加 ` · N 分子` 徽标（store 实时派生，running 期间不过期）。
- `DocumentCard` 新增分子状态徽标与**「重跑分子识别」入口**（parsed 且 none/failed 时显示）→ `POST /molecules/rerun`（409 透传提示）→ 5s 轮询 `GET /documents` 至终态刷新侧边栏；查看器同开时分子层立即进轮询。
- 查看器 `openViewer()` 与清单/layout **并行拉取**分子数据（`GET /documents/{id}/molecules`）；`running` 时 5s 轮询（请求序号防切文档竞态）；关闭/切换清空（不缓存，权威在后端）。
- `src/types/index.ts` 新增 `MolecularStatus`/`MoleculeInfo`/`MolecularFigure`/`MolecularTree`/`DocumentMolecules`（与后端 `documents/molecular.py` 契约一一对应，失败字段为 null 不省键）。

### 变更

- 后端 `workspace_dict` 文档摘要补 `molecular_status` / `molecular_error` 两键（`conversations/service.py`）：`DocumentCard` 徽标与重跑判断的数据源是 workspace 摘要快照，不补则需对每个任务额外 `GET /documents/{id}`（N+1）。

### 验证

- `npm run build`（vue-tsc + vite）通过；后端 ruff format/check、mypy 全绿，全量 pytest 274 项通过（`test_conversations.py` +1 断言：workspace 详情摘要含分子状态）。
- 实现裁定（记入 `web/docs/MOLECULAR-PLAN.md` §8）：bbox 百分比定位替代 PDF 点换算（弹窗图是 CSS 自然缩放）；`ContextPick` 只存 `imgPath` 不存 `moleculeCount`（实时派生防 running 期间过期）；`images/` 中间产物查不到分子属正常降级（后端送检集合只含 `merged_images/`）。
- 真实样例手动验收（`MOLECULAR-PLAN.md` §6 十三项）待浏览器联调：Figure 1 双红框重合、点击分子 smi=LY3154207/ASP4345、`context_note` Network 逐字验证、气泡原文回归、失败恢复 chips 保留、running 状态条轮询至 done。

## [Unreleased] - 2026-12-03 · 分子子图写入目录视图（molecules/ 子目录）

### 新增

- 分子流水线的裁剪子图现在同步写入**目录视图**：`documents/{user_id}/{pdf_sha256[:16]}/molecules/{图表文件名}_mol{分子index}.{jpg|png}`——与 MinerU 解析产物同层级、同文档目录；文件名即所属图（去目录的 `merged_images/` 文件名 stem）+ 分子编号，与树里 (figure, molecule index) 定位约定一致。字节从 BlobStore 内容寻址对象读回写入（同一份字节，视图非权威）；扩展名按字节嗅探。
- `index.json` 追加 `kind=molecular` 账本记录（`figure_index` / `img_path` / `files: [{path, blob_ref, local_path}]`），与解析记录共存于同一追加式账本。
- **终态快照 `molecules/result.json`**：流水线结束（done 或 failed——部分结果同样有调试价值）时把完整树写一份本地可读 JSON（orjson 缩进），内容与 `GET /documents/{id}/molecules` 响应同构（`document_id` / `molecular_status` / `molecular_error` / `result` 自包含）；重跑覆盖；非权威，写失败只记 warning。
- `MolecularService` 构造新增可选 `documents_for` 注入（`Services.molecular()` 传入，与 `DocumentService` 共用同一视图根）；**视图写入失败只记 warning 不阻断流水线**（非权威，AGENTS.md §2.4 辅助降级可见）；删除文档时 `delete_doc` 整目录删除自动覆盖 `molecules/`；未配置 `DOCUMENTS_ROOT`/S3 视图时不写任何文件。

### 变更

- 重跑覆盖语义：同图同分子写同路径（原子写内容相同跳过，幂等）；**边界**——重跑后分子数变少时旧视图文件会残留（非权威、无害；权威以 `molecular_result` 树为准），记入设计文档 §10。

### 验证

- `ruff format --check`、`ruff check`、`mypy` 通过；全量 pytest 277 项通过（+3）。
- `tests/unit/test_molecular.py` +3 项：视图写入（文件名约定、字节与 BlobStore 逐一一致、index.json 分子账本、result.json 快照与 API 响应同构、删除文档整目录清理含 molecules/）、视图后端故障只记 warning 且权威树不受影响、未配置视图时不写文件照常完成。

## [Unreleased] - 2026-12-02 · 分子流水线后端（自动触发 / 树状 JSON / context_note 注入）

### 新增

- 新增 `MolecularService`（`drugpaper/documents/molecular.py`）：MinerU 解析成功后自动触发的后台分子流水线——遍历 `parse_result.files[]` 中 `merged_images/` 全部图表（按 path 排序稳定序），逐图执行 `detect_molecules`（YOLO 检测框）→ `crop_image_regions`（子图写回 BlobStore）→ `recognize_molecules`（≤16 分批识别，按 `input_index` 对位映射），结果聚合为树状 JSON 落 `documents.molecular_result`。流水线内部直调工具实例（`tool.run(ctx, input)`，不经过 ToolRegistry——宿主后台编排非模型调用），已由 `scripts/mol_pipeline_demo.py` 端到端验证。
- 树状 JSON 契约（`document → figures → molecules`）：`figures[]` 覆盖全部图表一张不漏（失败带 `status=failed` 占位、0 分子空记录是显式结果）；`molecules[].index` 图内按 bbox 顺序显式重编号（不透传服务端 index）；单分子三态 `recognized`（完整识别）/ `detect_only`（检测到但识别失败，有 bbox+crop 无结构文本）/ `failed`（裁剪失败仅 bbox）；失败字段为 `null` 不省键。逐图**增量落库**（running 期间每图一事务写局部树），前端轮询可见进度。
- 新增迁移 `0004_molecular`：`documents` 表增加 `molecular_status`（`none`/`running`/`done`/`failed`，默认 `none`）/ `molecular_result`（JSONB）/ `molecular_error` / `molecular_started_at` / `molecular_finished_at` 五列，模式对齐 `parse_*`。失败语义（AGENTS.md §2.4）：流水线失败不回滚文档 `status=parsed`（解析与分子独立）；单图失败继续其余图；单分子识别失败不中断同图；整体 `failed` 时部分结果保留。
- 新增 API：`GET /api/v1/documents/{id}/molecules`（状态 + 树 + `progress`；`none` → 200 且 `result=null`，`running` → 局部树+进度；未解析 409 `NOT_PARSED`）与 `POST …/molecules/rerun`（202 手动重跑兜底，覆盖旧结果；running → 409 `ALREADY_RUNNING`；未配置 → 409 `MOLECULAR_SERVICES_UNCONFIGURED` 显式失败）。
- 新增 `context_note` 消息协议（`POST /conversations/{id}/messages` 请求体新增可选字段，≤8000 字符）：前端生成的附加上下文文本（如分子摘要），后端只拼接不解释——注入 `content + "\n\n" + context_note` 进送模型的 `user_input`（进 checkpoint 多轮历史），`messages` 表与前端气泡保持用户原文。带图时 TextPart 为拼接文本、ImagePart 原样。
- `GET /documents` 响应（`to_dict`）增加 `molecular_status` / `molecular_error` 字段，前端轮询文档详情即可驱动分子层状态。

### 变更

- `Settings.molparser_base_url` 兼容读取 `MOLPARSER_URL` 与 `MOLPARSER_BASE_URL` 两种环境变量命名（`AliasChoices`）——修复历史部署 `.env` 用旧名导致 `recognize_molecules` 工具从未注册的隐患；`.env` 新增 `YOLO_URL`（此前只有 yolo 服务自身的部署变量 `YOLO_BASE_URL`，检测工具地址从未配置）。
- `DocumentService.delete` 的 blob 引用计算（refs 与 shared 两处）补遍历 `molecular_result` 树的 `molecules[].crop_blob_ref`——裁剪子图随文档删除清理，不再产生孤儿 blob；被其他文档引用的子图仍受共享保护。
- `start_parse` 重新解析时重置分子五列（旧结果作废），解析成功后自动重跑流水线（`_finish` 成功分支经 `on_parsed` 回调注入，`Services` 层组合避免 service 循环依赖）；`Services.aclose` 等待流水线后台任务收尾。
- `MolecularService` 与 `DocumentService` 同模式：进程内 `_running` 集合防同文档并发触发，不做跨进程协调；写库前校验 `molecular_status == running`，期间发生重新解析（重置为 `none`）则本任务写入全部跳过（旧结果作废，rerun 兜底）。

### 验证

- `ruff format --check`、`ruff check`、`mypy` 通过；全量 pytest 274 项通过（+20，1 项 PostgreSQL 集成测试因未设置 `TEST_DATABASE_URL` 跳过）。
- `tests/unit/test_molecular.py` 15 项（httpx2.MockTransport 假 YOLO/MolParser 共用 transport 按 URL 分发，PyMuPDF 构造确定性渐变图真实走完 detect→crop→recognize）：完整链路 2 图（2 分子/0 分子）树逐字段断言（index 连续/bbox 原值/空图占位/失败字段 null 不省键）、recognized 全字段、单图检测失败其余图正常整体 done、检测全局 500 整体 failed + 失败图占位一张不漏、识别 500 批落 detect_only 且 crop 保留、ok=true 但服务端漏条目对位校验落 detect_only、17 分子分 2 批识别且按序对位、未配置自动路径静默 none / rerun 显式 409、running 互斥 409、start_parse 重置五列 + 解析成功自动触发端到端、API 契约（none/running/done 各态响应、rerun 202/409、404/409 错误体一致）、to_dict 新键、Settings 双命名兼容、删除文档清理裁剪子图 blob（含 shared 保护）。
- `tests/unit/test_conversations.py` +4 项：带 `context_note` 模型收到拼接文本且落库为用户原文、带图 + note TextPart 拼接 ImagePart 原样、不带 note 行为回归、超长 422、多轮历史含首轮注入文本。
- Alembic 双向验证：空 SQLite `upgrade head` 幂等 + `downgrade 0003` + 再升回，5 列 PRAGMA 实库确认；开发 PG（`drugpaper_v2`）`upgrade head` → `alembic_version=0004_molecular`，`information_schema` 确认 5 列。
- 测试基础设施发现并修正：带 `validation_alias` 的 Settings 字段在 init 时必须用 alias 名传参（字段名被忽略），测试夹具改用 `YOLO_URL=`/`MOLPARSER_URL=` 形式并 `_env_file=None` 隔离本机 `.env`（env 值优先级高于 kwargs）。
- 真实服务手动 E2E（`add53facc553df30` 样例，17 图论文）：待前端联调时执行——`POST /rerun` → 轮询 GET 至 done → Figure 1 两分子 smi 与 demo 已验证真值一致（LY3154207 / ASP4345）→ 带图 + context_note 提问验证模型引用。

## [Unreleased] - 2026-12-02 · 图像裁剪 Tool（crop_image_regions，串起分子链路）

### 新增

- 新增 `crop_image_regions` Tool（`drugpaper/tools/crop.py`）：按像素坐标 bbox 列表把一张图像裁剪为多个子图并写回 BlobStore，返回子图 `blob_ref` 列表——串起分子链路的中间一环：`detect_molecules`（图表 → 检测框）→ 本工具（bbox → 子图 blob_ref）→ `recognize_molecules`（子图 → E-SMILES）。纯本地计算（PyMuPDF Pixmap 的 samples 行切片裁剪，主依赖已有），无条件注册。
- 坐标语义显式声明：`bbox` 为 `[x0,y0,x1,y1]` 像素坐标（左上原点），与 `detect_molecules` 的 `bbox_xyxy` 同一坐标系；`bbox_xywh_normalized` 需先乘宽高还原为像素再传入（写入工具描述，防止误用）。
- 编码与色彩：子图输出 JPEG（默认）或 PNG；CMYK 输入统一转 RGB、带 alpha 的输入剥离 alpha（JPEG 不支持 alpha，且 Pixmap 1.28 无区域裁剪构造器——按行切片 samples 实现）。越界 bbox 夹取到图像边界（交集裁剪，检测框轻微越界是常态）；夹取后小于 4×4 像素的退化区域显式拒绝。
- 显式失败路径：源 blob 缺失 / 非受支持图像类型（与 `load_image` 同白名单）、解码失败、色彩转换失败、bbox 逆序 / 非有限数字、区域过小均返回 `ok=false` 且带 `regions[i]` 定位（一条非法整次失败，不留部分成功态）；`refs` 为子图 `blob_ref` 列表（内容寻址、幂等重放）。`side_effect="write_fact"`（子图是写回存储的事实产物）。

### 验证

- `ruff format --check`、`ruff check`、`mypy` 通过（pymupdf 无类型标注的 Pixmap/tobytes 调用处行内 `# type: ignore[no-untyped-call]` 压制，集中注释说明）；全量 pytest 254 项通过（+15）。
- `tests/unit/test_crop_tool.py` 15 项（pymupdf 构造确定性测试图，不读磁盘 fixture）：正常裁剪两区域并写回（子图内容不同、refs 一一对应、JPEG 解码回验尺寸）、PNG 无损裁剪（行像素值精确断言：上黑下灰 128）、带 alpha PNG 源剥离 alpha 正常裁剪、越界 bbox 夹取到边界、blob 缺失 / 非图像 / 逆序 / 过小 / 图外区域显式失败、不可 coerce 的 bbox 与非法长度被 Schema 拒绝、空 regions / 33 个 regions 超限拒绝、NaN 直接构造绕过 Schema 验证 `_finite` 守卫、`regions[1]` 非法时整次失败带定位、白名单拒绝。

## [Unreleased] - 2026-12-02 · 远程分子识别 Tool（recognize_molecules）

### 新增

- 新增 `recognize_molecules` Tool（`drugpaper/tools/mol_recognize.py`）：对 BlobStore 中的图像（按 `blob_ref` 列表，≤16，重复去重后上传一次）执行远程分子结构识别（MolParser 兼容单步协议 `POST /recognize`，multipart 字段 `files` + 表单 `rec_only`），返回每条识别结果（`smi` / `esmi` / `cxsmiles` / `markush` / `sru` / `groups` / `bbox` / `confidence`）与按服务端一致回退链（`esmi` → `caption` → `raw_caption`）提取的 `esmiles` 列表。定位与 `mineru_parse` / `detect_molecules` 一致——只做协议适配，不解释结果语义（Markush 替换、分子拼接由调用方处理）；`esmi` 是后续 `substitute_markush` 分子拼接的原料。`rec_only=false` 时先 MolDet 检测再逐框识别（一图多条带 bbox 的结果）。
- 显式失败路径：blob 缺失、非受支持图像类型（与 `load_image` 同白名单）、超 10 MiB（客户端预检不发请求）、服务 4xx/5xx（detail 透传）、响应非 JSON、`results` 为空、结构不合法（input_index/字符串/布尔/bbox 逐项校验）、某条结果 esmi/caption/raw_caption 全空（拿不到结构文本不静默丢条）均返回 `ok=false`；网络错误统一显式失败。结果不写入存储，`refs` 为实际上传的去重图像引用。
- `Settings` 新增 `molparser_base_url` / `molparser_timeout_s`（环境变量 `MOLPARSER_URL` / `MOLPARSER_TIMEOUT_S`）；bootstrap 条件注册：未配置 `MOLPARSER_URL` 不注册，引用它的调用方显式失败（与 `mineru_parse` / `detect_molecules` 同语义）。

### 验证

- `ruff format --check`、`ruff check`、`mypy` 通过；全量 pytest 239 项通过（+27，1 项 PostgreSQL 集成测试因未设置 `TEST_DATABASE_URL` 跳过）。
- `tests/unit/test_mol_recognize_tool.py` 27 项（httpx2.MockTransport，不访问真实端点）：协议形状（POST /recognize、multipart `files`、表单 `rec_only` true/false）、多图上传、重复引用去重（上传一次 + refs 去重）、正常返回与 `esmiles`、esmi 回退链（caption / raw_caption 两级）、三字段全空显式失败、参数 Schema 拒绝（空列表 / 17 张 / 非法 ref）、白名单拒绝、blob 缺失 / 非图像 / 超 10MiB 客户端预检、服务 400/413/500/503 显式失败（detail 透传）、非 JSON 响应、9 种畸形响应结构逐一显式失败、未配置地址拒绝构建、bootstrap 仅在配置后注册（side_effect / 超时覆盖断言）。

## [Unreleased] - 2026-12-02 · 远程分子检测 Tool（detect_molecules）

### 新增

- 新增 `detect_molecules` Tool（`drugpaper/tools/mol_detect.py`）：对 BlobStore 中的图像（按 `blob_ref`）执行远程分子结构检测（YOLO 兼容单步协议 `POST /detect`），返回检测框（`class_name` / `confidence` / 像素 `bbox_xyxy` / 归一化 `bbox_xywh_normalized`）与图像尺寸。定位与 `mineru_parse` 一致——只做协议适配，不解释检测结果语义；输入与 `lookup_figure` 的返回直接衔接（PDF 版面图表 → `blob_ref` → 检测框），为后续"图表送检 → 结果处理"编排打基础。
- 可选推理参数 `conf` / `iou` / `imgsz` 透传服务端（范围校验与服务端一致：conf/iou ∈ [0,1]、imgsz ∈ [32,4096]），省略不发送、由服务端用默认值；服务启用鉴权时经 `YOLO_API_KEY` 注入 `X-API-Key` 头。
- 显式失败路径：blob 缺失、非受支持图像类型（与 `load_image` 同白名单，字节嗅探）、超 10 MiB（客户端预检，不发出请求）、服务端 4xx/5xx（detail 透传）、响应非 JSON 或结构不合法（width/height/detections/坐标/置信度逐项校验）均返回 `ok=false`；网络错误统一转显式失败，不依赖注册表兜底。结果不写入存储，`refs` 为被检测图像的 `blob_ref`。
- `Settings` 新增 `yolo_base_url` / `yolo_api_key` / `yolo_timeout_s`（环境变量 `YOLO_URL` / `YOLO_API_KEY` / `YOLO_TIMEOUT_S`）；bootstrap 条件注册：未配置 `YOLO_URL` 不注册，引用它的 Skill / Agent 定义显式失败（与 `mineru_parse` 同语义）。

### 验证

- `ruff format --check`、`ruff check`、`mypy` 通过；全量 pytest 212 项通过（+27，27.3s；1 项 PostgreSQL 集成测试因未设置 `TEST_DATABASE_URL` 跳过）——同时确认上一条目中"30 秒内未确认"的全量测试实际通过（耗时约 27s，超出当时的 30s 输出等待窗口属正常）。
- `tests/unit/test_mol_detect_tool.py` 27 项（httpx2.MockTransport，不访问真实端点）：协议形状（POST /detect、multipart 字段 `file`、查询参数透传、省略不发送）、鉴权头、正常返回结构与 refs、参数 Schema 拒绝、白名单拒绝、blob 缺失 / 非图像 / 超 10MiB 客户端预检（不发请求）、服务 401/413/429/500 显式失败（detail 透传）、非 JSON 响应、13 种畸形响应结构逐一显式失败、未配置地址拒绝构建、bootstrap 仅在配置后注册（side_effect / 超时覆盖断言）。

## [Unreleased] · Agent 回答 Markdown 展示

### 新增

- 前端历史与流式 Agent 回答支持 Markdown 标题、粗体、列表、链接、引用、表格和代码块，补充窄屏横向滚动样式；复用现有 markdown-it，禁用原始 HTML，用户消息与错误提示保持纯文本。

### 验证

- `npm run build --prefix web`（vue-tsc + Vite）通过；Markdown 块结构、原始 HTML/危险链接拒绝及未闭合流式片段的 Node 冒烟检查通过。
- `ruff format --check`、`ruff check`、`mypy` 通过；全量 pytest 30 秒内无输出，超时终止，未确认测试通过。

## [Unreleased] - 2026-12-02 · 会话历史消息顺序修复

### 修复

- 会话消息的最新窗口、展示顺序和 `before` 分页统一使用 `created_at + role + id` 稳定排序键；分页游标改为定位消息后按同一排序键继续向前读取。ULID 的随机位在同一毫秒内不保证单调递增，不能作为时间顺序。
- 新一轮 user 与 assistant 消息写入时显式相隔 1 微秒，保证 user 排在该轮 assistant 前；旧数据的同时间戳消息使用 role 顺序兜底。

### 验证

- `ruff format --check`、`ruff check` 和 `mypy drugpaper/conversations/service.py` 通过。定向 pytest 回归用例在 30 秒内未结束，已停止；测试结果未确认。

## [Unreleased] - 2026-12-01 · 文档查看器前端（PDF 渲染 + 版面块点击提取 + 右键上下文）

### 新增

- `web/` 新增 PDF 查看器右栏面板（`web/docs/PDF-VIEWER-PLAN.md` 阶段 1 全量）：任务会话解析完成后 `DocumentCard` 出现「打开文档」按钮 → `App.vue` 切三栏布局（`286px / 1fr / clamp(360px,38vw,640px)`，三档响应式断点）挂载 `PdfViewerPanel`。
- 渲染：pdf.js 4.10 渲染 `_merged.pdf`（带版面标注默认项）+「版面 / 原稿」双 variant 即时切换（实例 LRU 缓存，origin 缺失禁用+提示）；页码输入/上下页（程序滚动与用户滚动双向同步）、缩放 −/+/适宽、`IntersectionObserver` ±120% 懒渲染（离屏释放 canvas、渲染任务 cancel 防竞态、devicePixelRatio 物理尺寸）。
- 点击提取（文本块）：`layout.json` 热区层叠在 PDF 画布上（bbox × zoom 纯 CSS 换算，块间空白透传滚动；仅版面视图生效）；hover 高亮（图表块红色系）；点击弹 `BlockPopup`：类型徽标 + markdown-it 渲染 OCR 文本（`html:false, linkify:false`，OCR 按不可信输入）、复制原始 text（LaTeX 原文，2s「已复制」反馈）、Esc/点遮罩关闭。
- 图表块弹窗：`merged_img_path` 优先回退 `img_path`，经清单 `assets` 解析 blob URL 显示图片 + caption/footnote（表格无结构化文本——如实显示图片，不伪造 markdown 表格；路径查不到显示「图片缺失」占位）。
- 右键添加上下文（图像/表格块）：右键热区 → `BlockContextMenu`「添加到会话上下文」→ 以 chip（「▣ 文档 P{n} · 图像/表格」）挂到 Composer → 随下一条消息作为 `image_blob_refs` 发送（与本地附件合并、按 blob_ref 去重、合计 16 上限禁用+提示）；发送成功清空、失败/取消保留、切换会话清空；弹窗内提供同一动作的可见按钮。
- 联动：切换到不同任务/普通会话自动收起面板并清 chips（同任务会话间保持）；重新解析中入口禁用 + 面板「内容可能过期」横幅（`pollDocument` 检测）；关闭/Esc 收起并销毁 pdf 实例（layout 缓存保留，重开秒开）；SSE 流式发送与面板互不影响。
- 可拖拽分栏：聊天区与 PDF 面板之间新增 `PanelResizer` 分栏条（7px，hover 高亮），拖拽实时调整两侧宽度（指针捕获跟踪，拖拽期间锁定 `col-resize` 光标并禁选文本）；宽度 clamp（面板 ≥300px、聊天区保底 ≥320px），localStorage 持久化（重开面板/刷新保持用户宽度），双击恢复默认 38vw；≤560px 视口面板全屏覆盖时分栏条隐藏。拖拽只改容器宽度，不触碰渲染 zoom（需要随宽度自适应点面板「适宽」）。

### 验证

- `npm run build`（vue-tsc + vite）通过（74 modules；pdfjs worker 1.4 MB 独立资源按需加载）。无前端自动化测试（现状即无测试框架，见 `web/docs/CODEMAP.md` §8）。
- 真实样例后端冒烟（17 页论文 `doc_01M8M2TG…`，新代码临时实例 18091，共享运行中 PG/MinIO，验证后已关闭）：viewer 清单 200 且结构与 TS 类型逐字段一致；`assets` 36 项（`images/` 19 + `merged_images/` 17）与规划实测一致；layout 17 页 146 块（title 18 / text 96 / image_body 21 / table_body 4 / list 7）一致；25 个图表块按「`merged_img_path` 优先、无则回退 `img_path`」解析的路径全部命中 `assets`；`merged.pdf`/`origin.pdf`/图片字节下载 200 且与清单 `bytes` 一致；layout.json sha256 = blob_ref、字节数一致；响应无 `local_path`/`doc_out` 泄漏。
- 人工 UI 清单（`PDF-VIEWER-PLAN.md` §8 20 项）待浏览器联调逐项执行；其中「重开走 blob immutable 缓存」（Network 确认）与「真实模型看图回答」两项需人工完成。
- 实现取舍（记入前端规划实现记录）：pdf.js 实例缓存 key 为 `docId#variant` 上限 4（规划「上限 2」无法表达同文档双 variant 即时切换）；pdfjs-dist 类类型带 `#private` nominal 字段，跨 vue-tsc props 推断报结构不兼容，组件统一用 `lib/pdf.ts` 导出的结构化 duck 类型。

### 修复

- 查看器 PDF 白屏（前端联调首报）：`PdfViewerPanel` 的 `pdfDoc` 此前用普通 `ref`，Vue 深度响应式 Proxy 包装 `PDFDocumentProxy` 后，pdf.js 类的 `#private` 字段（私有字段无法穿透 Proxy）访问抛 `TypeError: Cannot read from private field`，且被渲染 catch 静默吞掉 → canvas 恒为 0×0、页面只剩骨架占位。改为 `shallowRef`（只追踪引用替换、不代理实例内部），并把 `getPage` / 渲染任务失败从静默吞改为 `console.error` 显式暴露（本次排障正是被静默吞错掩盖了真实原因）。
- 浏览器实测（无头 Chromium + 真实 17 页论文）：修复后渲染正常——右栏显示论文首页（标题/摘要/Figure 1/双栏正文，449×592 canvas、可视 2 页懒渲染、控制台零错误）；点击标题热区弹窗正常（「标题」徽标 + OCR 文本、LaTeX 片段 `^ { \prime }` 原样显示，符合 v1 边界）；右键 Figure 1 热区出菜单、25 个图表热区可交互、「添加到会话上下文」后 Composer 出现 chip「▣ 文档 P1 · 图像」。
- 分栏拖拽实测（同环境，合成 PointerEvent 序列）：面板 486→674px（指针左移 200px）且 `localStorage` 写入「674」、拖拽结束 `panel-resizing` 锁定类正确移除；指针拖至极右被 clamp 至下限 300px；双击分栏条恢复 486px（38vw）并清除记忆；拖至 700px 在 1280px 视口被聊天区保底约束 clamp 至 674px（符合设计）；关闭重开面板后记忆宽度生效、canvas 渲染正常。

## [Unreleased] - 2026-12-01 · 文档查看器后端（viewer 清单 + page_count 回填）

### 新增

- `GET /api/v1/documents/{id}/viewer`（`documents/service.py` 新增 `viewer_manifest` + 查找助手，`api/documents.py` 新增路由）：文档查看器清单，为前端 PDF 渲染面板提供两份数据——① 可渲染 PDF（`pdf.merged` 带版面标注、默认渲染项；`pdf.origin` 原稿对照，缺失为 `null` 不报错）；② 点击提取数据源 `*_layout.json` 与图片资产映射 `assets`（`images/` 与 `merged_images/` 两前缀的 image 条目，`path → {blob_ref, url, bytes, content_type}`；两目录文件名零交集，必须同时收集，块的 `merged_img_path` 与回退 `img_path` 两种解析路径才能全部命中）。文件字节复用既有 `GET /blobs/{ref}`（用户隔离 + immutable 缓存）；响应不含 `local_path` / `doc_out` 等存储布局信息。错误语义（显式失败）：`status != parsed` → 409 `NOT_PARSED`（`failed` 时 message 附 `parse_error` 摘要）；parsed 但缺 `_merged.pdf` 或 `*_layout.json` → 409 `VIEWER_SOURCE_MISSING`；不存在 / 跨用户 → 404。
- `DocumentService._finish` 回填 `page_count`：解析成功时在事务外读取 `*_layout.json` blob，按顶层页数组长度写入（读取/解析失败只记 warning，不影响 `parsed` 状态；存量已解析文档不回填，重新解析时自然写入）。`GET /documents` 响应中此前恒为 `null` 的 `page_count` 变为实际页数；前端仍以 pdf.js `numPages` 为准。
- 查看器「右键添加图像/表格块到会话上下文」**零生产代码改动**：复用既有 `POST /conversations/{id}/messages` 的 `image_blob_refs` 管道（viewer 清单 `assets` 的 `blob_ref` 由 MinerU 经同一用户 BlobStore 写入，可直接作为附件引用，无需重新上传），本次仅补齐回归测试。

### 验证

- `tests/unit/test_document_viewer.py` 新增 11 项：§4 契约与 `files[]` 字段一致性（`url == /api/v1/blobs/{ref}`；序列化全文断言无 `local_path` / `doc_out` / `task_id` / 存储路径泄漏）；assets 双前缀收集 + `content_type` 过滤（`images/notes.txt` 不进），缩微 layout（两种块引用形态）按「`merged_img_path` 优先、无则回退 `img_path`」解析出的路径全部命中；`uploaded` / `parsing` / `failed` → 409 `NOT_PARSED`（failed 含 parse_error 摘要）；缺 `merged` / 缺 `layout` → 409 `VIEWER_SOURCE_MISSING`；不存在 / 跨用户 → 404；无 `_origin.pdf` → 200 且 `origin=null`；错误体 `{error:{code,message,details}}` 与既有端点一致；`page_count` 正常回填（3 页缩微样例）与 layout 损坏（状态仍 `parsed`、`page_count=null`、caplog 断言 warning）；doc 绑定会话 `image_blob_refs`（取假产物 `images/` 条目 blob）→ 假模型收到解析后的 `ImagePart`（`data_b64` 非空、mime 按实际字节修正为 `image/png`）、`messages` 行记录 refs；超 16 个 refs → 422（pydantic `max_length` 标准校验错误体）。
- `ruff format --check`、`ruff check`、`mypy` 通过；全量 184 项测试通过（+11），1 项 PostgreSQL 集成测试因未设置 `TEST_DATABASE_URL` 跳过（既有行为）。
- 手动 E2E（真实 MinerU 样例 + 真实 vision 模型）待前端联调时执行：curl viewer 清单 → 浏览器渲染 `pdf.merged.url`（带版面框）→ `assets` 图片 URL 可显示 → `layout_json` 下载与本地 sha256 一致 → 取 `assets` blob_ref 经 `POST /messages` 携 `image_blob_refs` 提问、模型回答引用图中内容。

## [Unreleased] - 2026-12-01 · merged_images 路径链路修复（lookup_figure / search_document）

### 修复

- `lookup_figure` 路径匹配重写为三级：完整路径 → 无目录时补 `merged_images/` 与 `images/` 前缀候选 → 文件名兜底（**唯一命中才采用**，多处命中显式拒绝）。此前仅回退 `images/` 前缀——而 `merged.md` 引用的是 `merged_images/`（成图）且两个目录文件名零交集，该回退是死代码；真实验证中模型猜测 `images/figure1` 被拒后无法看图。
- `search_document` 命中段落附带 `images` 字段：本段及相邻段（ord±1）的 markdown 图片路径。切分规则把图片链接行与 caption 分成独立段落，只返回命中段会让模型拿不到路径而瞎猜；附带给模型后可直接 `lookup_figure → load_image`。工具描述与 `notice` 同步说明该字段。

### 验证

- `ruff format --check`、`ruff check`、`mypy` 通过；全量 173 项测试通过（+5：lookup 精确/裸文件名前缀/目录写错的文件名兜底/歧义拒绝/检索附带相邻图片路径并闭环）。
- 真实 E2E（JMC 论文 Figure 1，GPT）：修复前模型猜 `images/figure1` 失败、仅凭 caption 文本作答；修复后工具链 `search_document(ok) → lookup_figure(ok) → load_image(ok) → submit_answer(ok)`，回答"我查看了 Figure 1，两个化合物为 LY3154207 和 ASP4345"（引用 `seg_14`）。
- 事实核对：`merged.md` 17 条图片引用全部指向 `merged_images/`；`parse_result.files` 含全部 17 条对应条目；`images/`（19 条版面裁切块）与 `merged_images/` 文件名零交集。

## [Unreleased] - 2026-12-01 · SSE 打字机（最终答案流式）

### 新增

- 最终答案打字机：网关在流式消费 `submit_answer` 参数分片时，用增量 JSON 解析实时把 `answer` 字符串值的增量作为 `StreamDelta` 透出（`_extract_partial_answer` + `_decode_partial_json_string`：首个未转义 `"answer": "` 必为顶层键；尾部不完整转义序列（如截断的 `\\uXXXX`）保持未消费等下个分片）。两条流式路径都已挂接：chat_completions 的 `delta.tool_calls` 参数分片、responses 的 `response.function_call_arguments.delta` 事件（后者为此前未处理的新事件类型）。`message.end` 仍以权威内容整体替换；前端零改动。`_stream_with_retry` 的 emitted 语义天然防重：已透出答案增量后不再重试，避免 token 重复。

### 边界

- Qwen 回退端点（Hermes 文本工具调用）无增量提取：原始 `<function=…>` 标记以文本形式流出、结束时被替换。主路径（GPT/responses）不受影响。

### 验证

- `ruff format --check`、`ruff check`、`mypy` 通过；全量 168 项测试通过（+6：提取器基础/分片增量/不完整转义等待/键缺失与内容转义、chat_completions 流式 submit_answer 增量透出且不影响 final 拼装、非 submit_answer 工具不透出）。
- 真实 E2E（GPT `gpt-6-luna`，responses API）：SSE 事件序列 `message.start → 58×token（答案逐字流出）→ tool.start/end → message.end → done`，打字机文本与最终答案一致。

## [Unreleased] - 2026-11-30 · 发布门槛修复（最终测试轮）

### 修复

- 新增 `GET /api/v1/conversations`（全部会话列表，updated_at 降序）：此前没有列表端点，页面刷新后普通会话从侧边栏消失，且无法再次到达。前端 `loadSidebar` 改为并行拉取任务与会话，本地按 `workspace_id` 分组。
- 修正 `GET /conversations/{id}/messages` 分页语义：此前取"最旧一侧"，超过 limit 的会话最新消息（含刚发出的回复）永远不可见；改为返回**最新** limit 条（升序），`before` 为向上翻页游标。
- checkpoint 语义统一（SSE 与非流式一致）：`stop_reason=answered / budget_exhausted / validation_failed`（图完整到达 END）保留 checkpoint；`stop_reason=error`（节点异常可能残留 pending 节点）与 runner 抛异常、取消/断开一样清空，避免下一轮被 run() 的 pending 守卫拒绝导致会话卡死。
- `workspace_dict` 的 document 子对象补 `parse_error`；前端文档卡在解析失败时显示真实原因（此前显示恒为空的 `index_error`）。

### 验证

- `tests/unit/test_release_gates.py` 4 项：取消运行中的 SSE 流（真实 HTTP cancel 端点命中 RunningTurn 注册表 → done → 消息 cancelled → 注册表清空）；错误轮次后下一轮正常完成（checkpoint 清空语义）；消息窗口分页（超限会话返回最新 limit 条 + before 游标）；会话列表端点。
- 前端修复后 `vue-tsc -b && vite build` 通过。全量：ruff format/check、mypy 通过；162 项测试通过。

## [Unreleased] - 2026-11-30 · Vue 前端初版

### 新增

- 新增 `web/` 目录：Vue 3.5 + Vite + TypeScript + Pinia 前端初版。功能：侧边栏（普通会话 + 任务树，任务可展开会话列表 / 新建会话 / 删除）、消息流（用户/助手气泡、附件图片、引用 block_id、错误/取消态）、SSE 流式消费（`fetch` + `ReadableStream` 解析，乐观渲染 + `message.end` 权威替换 + 工具徽标）、输入框（Enter 发送 / 附件图片经 `POST /blobs` 上传 / 停止按钮调 `cancel`）、会话内上传 PDF 升级任务（`POST /documents` → `POST /workspaces` → 触发解析 + 轮询状态，文档卡显示解析进度）。UI 为手写 CSS（未接 Naive UI/Tailwind）；vite 代理 `/api` → `BACKEND_URL`（默认 8000）。

### 验证

- `vue-tsc -b && vite build` 通过（42 modules，gzip 46 KB）。
- 真实端到端（vite 代理 → 后端 18090 → GPT）：`GET /api/v1/agents` 代理 200；SSE 多轮历史累积（input_tokens 477→609，第二轮回答引用上文）；升级全链路（上传幂等 → workspace created → 会话绑定 → 解析 87 s parsed）；文档问答（`doc_qa` 调 `search_document`，答案引用 `seg_14`，内容与 Figure 1 caption 一致）。
- 后端全量：ruff format/check、mypy 通过；158 项测试通过。

## [Unreleased] - 2026-11-30 · SSE 流式输出与取消

### 新增

- `ModelClient.chat_stream` 协议与 `StreamEvent`（`StreamDelta` / `StreamToolCall` / `StreamFinal`）：`OpenAICompatClient` 对 chat_completions 与 responses 两种 API 实现流式，delta 文本增量、分片 tool_calls 按 index 拼接、流末拼出与 `chat()` 等价的完整 `ChatResponse`（usage、Hermes 文本兜底、工具名改写/还原）；`_stream_with_retry` 只在未向下游产出事件时重试，防止 token 重复。`RoutedModelClient.chat_stream` 镜像候选回退 / 限流 / 任务参数注入，emitted 后不回退；下游客户端无 `chat_stream` 时退化为 `chat()` + 单个 final。
- `AgentRuntime` 流式回调 `StreamCallback`（on_token / on_tool_start / on_tool_end，同步）：`_chat()` 在有回调且请求非结构化时走流式；图结构与状态机不变；`on_tool_start` 基于最终响应统一触发，保证与 `on_tool_end` 成对（流式 / 非流式 / 退化路径对称）。
- `POST /api/v1/conversations/{id}/messages` 双模式：`Accept: text/event-stream` 返回 SSE（事件 `message.start` / `token` / `tool.start` / `tool.end` / `message.end` / `error` / `done`），否则保持非流式 JSON。`POST /conversations/{id}/cancel`：进程内注册表（`RunningTurn`）取消运行任务；无运行任务时数据库兜底置 cancelled。非流式路径同样注册 `RunningTurn`。
- 取消 / 客户端断开 / 运行异常均有明确终态：`cancelled`（含清空该会话 LangGraph checkpoint——pending 节点若保留，下一轮会从断点续跑旧流程，悬空 tool-call 违反消息成对协议；展示历史在 `messages` 表不受影响）、`error`（含兜底答案的失败运行，`stop_reason=error` 即终态 error）。`BudgetedModel.chat_stream` 补齐 Skill 预算约束（任务白名单、次数、max_tokens 封顶），不因流式绕过 manifest 契约。

### 验证

- `ruff format --check`、`ruff check`、`mypy` 全部通过；完整测试 158 项通过，1 项 PostgreSQL 集成测试因未设置 `TEST_DATABASE_URL` 跳过。
- `tests/unit/test_streaming.py` 8 项 + `tests/unit/test_streaming_cancel.py` 4 项：chunk 拼装（文本 / 分片 tool_calls / usage / Hermes / 工具名还原）、候选回退（未产出事件时回退）、运行时回调成对触发、SSE 事件序列、同会话进行中 409、取消数据库兜底、运行异常终态 error（非 cancelled）、多轮流式历史累积、取消后同会话新消息从全新上下文正常完成（P0 修复验证）、`BudgetedModel.chat_stream` 预算约束。

# Changelog

格式参考 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)。仅记录当前仓库仍然存在的实现；已经移除的历史业务模块不再保留在本文件中。

## [Unreleased] - 2026-11-30 · 用户可见会话管理层（任务 / 会话 / 消息）

### 新增

- 新增迁移 `0003_conversations`：`workspaces`（任务，绑定单文档，`(user_id, document_id)` 唯一）、`conversations`（会话，`id` 同时作为 LangGraph `thread_id`，`workspace_id` 可空即普通会话）、`messages`（展示态消息，含 `status` / `in_progress` 与「同会话单进行中消息」部分唯一索引）；`documents` 增加 `index_status` / `index_error` 两列。
- 新增 `ConversationService`（`conversations/service.py`）：任务/会话/消息 CRUD、上传文档升级（回填会话 `workspace_id`，同用户同文档幂等、跨任务绑定返回 409）、消息发送的非流式闭环（`begin_turn` / `finish_turn`）、数据库级并发互斥（部分唯一索引兜底，不依赖进程内锁）、进程重启后把停留中的 assistant 消息标为 `cancelled`（`mark_stale_turns_cancelled` 已接入应用 lifespan，启动时自动调用）。
- 新增 `/api/v1/workspaces` 与 `/api/v1/conversations`：任务列表/详情/重命名/删除、会话创建/详情/重命名/删除、消息列表与 `POST /conversations/{id}/messages`（非流式发送，SSE 后续接入）。
- 新增 `doc_qa` Agent：`tools=["load_image"]` + `scope_tools=["search_document", "lookup_figure"]`，仅在会话绑定文档（`scope_id` 非空）时开放检索工具。
- 新增文档业务工具 `search_document` / `lookup_figure`（`documents/tools.py`，宿主业务层）：按 `scope_id`（= `document_id`）从 `parse_result` 取 `*_merged.md` 实时切分检索，未绑定/未解析时显式 `ok=false`；`lookup_figure` 按图片路径返回 `blob_ref`。

### 变更

- `AgentRuntime`：LangGraph checkpoint 的 `thread_id` 从 `run_id` 分离为独立参数，默认仍回落 `run_id`（单次运行兼容）；`run()` 拒绝「同一 `thread_id` 下 `run_id` 重复」而非「有检查点」，多轮对话由宿主层传入会话级 `thread_id` 累积历史。本轮 user 输入统一作为 `messages` 首条消息进入 checkpoint，assembler 不再重复注入 `user_input`。
- `AgentDefinition` 新增 `scope_tools` 字段与 `ScopeAwareToolset`：`tools` 始终开放，`scope_tools` 仅在 `ToolContext.scope_id` 非空时追加；与 `progressive_disclosure` 互斥（消除原设计不存在的 `document_bound` 字段矛盾）。
- `AgentRunner.run` / `resume` 新增 `thread_id` 参数，透传会话级线程键。

### 验证

- `ruff format --check`、`ruff check`、`mypy` 全部通过；完整测试 139 项通过，1 项 PostgreSQL 集成测试因未设置 `TEST_DATABASE_URL` 跳过。
- `tests/unit/test_conversations.py` 9 项：升级（含跨任务绑定 409）、同文档幂等、`conversation_scope_id`、消息生命周期与 `RUN_IN_PROGRESS` 并发互斥、多轮历史累积（`thread_id` 复用）、级联删除、进程重启后 stale 消息标 cancelled、缺失 404。
- `tests/unit/test_doc_qa.py` 3 项：`doc_qa` 的 scope 动态开放（无文档只 `load_image`，绑定后追加检索工具）、`search_document` 未绑定文档显式失败、检索命中返回 `seg_0` 与内容。

## [Unreleased] - 2026-11-30 · 文档上传与解析 API

### 新增

- 新增 `documents` 表（迁移 `0002_documents`，`DocumentRow`）：记录前端上传的 PDF（`pdf_blob_ref` / `sha256` / `bytes`）、解析状态（`uploaded` → `parsing` → `parsed` | `failed`）、MinerU `parse_task_id`、产物索引 `parse_result` 和错误信息。`(user_id, sha256)` 唯一，同一用户重复上传相同内容返回已有记录。
- 新增 `DocumentService`（`documents/service.py`）：上传校验（按字节嗅探只接受 PDF，上限 200 MB）、按内容去重、触发并跟踪解析。解析在进程内 `asyncio.Task` 中调用 `mineru_parse`，状态写回 `documents` 表；后台任务抛异常也会落到 `failed` 状态，不会让文档卡在 `parsing`。`Services.aclose()` 等待后台任务结束。
- 新增 `/api/v1/documents`：`POST`（multipart `file`，201）、`GET`（列表，分页）、`GET /{id}`（详情，`parsed` 时附 `parse_result`）、`POST /{id}/parse`（202；正在解析中 409 `ALREADY_PARSING`；`parsed` / `failed` 后可重新触发）。所有查询按 `user_id` 隔离，跨用户访问返回 404。
- 新增依赖 `python-multipart`（FastAPI 文件上传需要）。
- 新增级联删除：`DELETE /documents/{id}` 删除文档及其全部派生数据（PDF blob、产物 blob、目录视图、`documents` 记录）。删工作区级联删除其会话（含消息与 LangGraph checkpoint）与文档；删会话删消息与 checkpoint。`BlobStore` 协议新增 `delete`，`DocumentStore` 协议新增 `delete_doc`（S3 / 本地 / 内存 / Tee 均实现）。blob 是内容寻址的，**只删没有其他文档引用的 blob**；`TeeDocumentStore.delete_doc` 对单个后端失败只记日志不阻断。

### 变更

- 开发数据库切换到新建的 `drugpaper_v2`（`.env` 的 `DATABASE_URL`）。旧库 `drugpaper` 的 `alembic_version` 停在旧项目的 `0007_figure_agents`，且 `documents` 表名已被旧业务表占用、结构不同，与当前迁移链（`0001_framework` → `0002_documents`）不兼容；旧库原样保留未动。

### 验证

- `ruff format --check`、`ruff check`、`mypy` 全部通过；完整测试 146 项通过，1 项 PostgreSQL 集成测试因未设置 `TEST_DATABASE_URL` 跳过。
- `tests/unit/test_documents.py` 15 项（SQLite + 本地 BlobStore + 假 `mineru_parse`）：PDF 校验（空 / 非 PDF / 二进制拒绝）；上传登记并写入 blob；重复上传幂等（同 ID，保留首次文件名）；非 PDF 415；列表与详情按 `user_id` 隔离；不存在 404；后台解析完成并记录 `parse_task_id` / `parse_result` / `parsed_at`；解析中重复触发 409 且工具只调一次；完成后可重新触发；工具返回失败与工具抛异常都转为 `failed`；跨用户触发 404。
- Alembic 在新建空库 `drugpaper_v2` 上从零执行 `upgrade head`：`alembic_version = 0002_documents`，`documents` 表 15 列与 `uq_documents_user_sha256` / `ix_documents_user_status` 索引实库确认，`lg` schema 就绪。
- 真实端到端（`drugpaper serve --port 18081`，`10_1021_acs_jmedchem_2c00949.pdf` 8.2 MB）：`POST /documents` 201 `status=uploaded` → 重复上传 `created=false` 同 ID → `POST /parse` 202 `status=parsing` → 立即再触发 409 → 轮询 90 s 后 `status=parsed`，`parse_task_id=fe45a795…`，`parse_result.files` 69 个（`images/` 19、`merged_images/` 17、`debug_*/` 23），无 warning → `GET /documents` 列表正确 → 上传 `README.md` 返回 415 → `documents` 表落库 `files=69`。

## [Unreleased] - 2026-11-30 · 图像输入链路

### 新增

- `AgentRuntime.run()` 与 `AgentRunner.run()` 的 `user_input` 放宽为 `str | list[ContentPart]`：首轮可直接带 `ImagePart(blob_ref=…)`，图像是任务输入时只需一次模型调用。`AgentState.user_input` 以 `model_dump()` 形式进 checkpoint，`SimpleAssembler` / `LayeredContextAssembler` 均支持多模态首轮输入；`CapabilityRouter` 的 intents 取首轮输入的纯文本视图。
- 新增 `ImageResolver` 协议（`agent/interfaces.py`）与默认实现 `BlobStoreImageResolver`（`agent/images.py`）：运行时在 `_chat()` 发请求前把 `ImagePart.blob_ref` 解析为 `data_b64`，只替换发给模型的请求副本，`state` / checkpoint 里的 `blob_ref` 原样保留，图像字节不进 checkpoint。`BlobStoreImageResolver` 按 `ctx.user_id` 取 BlobStore，并以实际字节嗅探修正 `mime`。解析失败抛 `ModelError`，转为显式的模型调用失败，不带未解析图像发请求。
- 新增 `load_image` Tool（`tools/images.py`）：按 `blob_ref` 从 BlobStore 加载图像到下一轮上下文。OpenAI 协议下 `role=tool` 内容只能是字符串，因此工具只返回元数据，`AgentRuntime._execute_tools` 看到成功结果后追加一条带 `ImagePart(blob_ref)` 的 user 消息。`image_from_tool_result` 对工具名、结果状态、`blob_ref` 格式和图像 MIME 做校验，防止篡改后的工具结果注入任意内容。
- 新增 `viewer` Agent：路由到 `vision` 任务，固定开放 `load_image`，预算 4 步 / 6 次模型调用 / 180 s。
- `POST /api/v1/agents/{name}/runs` 新增可选 `image_blob_refs`（最多 16 个）：随 `input` 一起作为首轮 `ImagePart` 送入模型；纯文本请求行为不变。
- 网关兜底解析 Hermes 风格文本工具调用（`<function=…><parameter=…>`）：Qwen 系模型在端点未配工具解析器时把调用当文本输出，`_to_response` 现在把它解析为结构化 `ToolCall`，不再被当成最终答案。

### 变更

- 网关不再把 `ImagePart.blob_ref` 当本地文件路径读取（`openai_compat.py` / `task_router.py` 删除 `Path(blob_ref).read_bytes()`）；未解析的 `blob_ref` 到达网关时显式报错。`ImagePart.blob_ref` 的语义统一为 BlobStore 内容引用。
- `models.yaml`：`text_llm` / `text_llm_fallback` 的 `modalities` 改为 `[text, image]`；`vision` 任务优先 GPT（`llm` 同一端点），重试耗尽后回退 Qwen，并要求 `tool_calling`。
- 网关把"Upstream request timed out"归为 `ModelUnavailable`（可重试），此前被当成不可重试的 `ModelBadResponse`，导致上游超时后不回退候选模型。

### 验证

- `ruff format --check`、`ruff check`、`mypy` 全部通过；完整测试 112 项通过，1 项 PostgreSQL 集成测试因未设置 `TEST_DATABASE_URL` 跳过。
- `tests/unit/test_images.py` 15 项：网关拒绝未解析 `blob_ref`、接受 `data_b64`；`load_image` 只返回元数据、拒绝缺失 / 非图像、拒绝篡改或外来结果；首轮图像在发请求前解析且 checkpoint 不含字节；无 resolver 时 `blob_ref` 保持未解析；解析失败转为显式 `error` 且不发请求；`load_image` 成功后追加带图像的 user 消息且 tool 消息不含字节；`load_image` 失败不注入图像；Hermes 解析（基础、JSON 参数与多调用、忽略普通文本）；上游超时可重试、任意 `APIError` 不可重试。
- 真实端到端（Figure 1 of `10_1021_acs_jmedchem_2c00949.pdf`，`blob_ref 51b43331…`，MinIO 中读取，GPT `gpt-6-luna`）：首轮直接带图 1 次模型调用 11.3 s，`image_count=1`，准确识别两个化合物 `LY3154207` / `ASP4345`，与 `layout.json` caption 一致；`load_image` 路径 2 次模型调用 `tool_calls=1` `images=1`，回答一致；HTTP `image_blob_refs` 入口 1 次调用 13.0 s，`image_count=1`。
- 真实验证发现并修正：Qwen 端点（`10.154.24.54:3000`）未配工具解析器，`load_image` 调用以 Hermes 文本返回、`tool_calls=[]`，运行时误走纯文本转换路径并让模型在无图情况下编造答案（"中国行政区划"、"红苹果"）；补 Hermes 解析后此路径可用。GPT 端点两次"Upstream request timed out"（约 59 s），归为可重试后正常回退。

## [Unreleased] - 2026-11-29 · 远程文档解析 Tool、MinIO 对象存储与 Blob 上传入口

### 新增

- 新增 `mineru_parse` Tool（`drugpaper/tools/mineru.py`）：把 BlobStore 中的 PDF 提交给 MinerU 兼容的远程文档解析服务（`POST /api/v1/tasks` → 轮询 → `GET /result`），把返回的全部产物按 `path → blob_ref` 写回 BlobStore 并返回索引。Tool 只做协议适配，不解释产物内容，供 Skill 通过 `manifest.tools` 白名单调用。产物 `path` 原样保留；`content`（文本/JSON）、`content_base64`（二进制）和 `/download` 兜底三种格式均支持。
- 新增 `POST /api/v1/blobs` 上传入口：按字节嗅探类型（PDF、图片、JSON），返回 `blob_ref`；同内容幂等，空体 / 超限 / 不支持类型分别返回 400 / 413 / 415。
- 新增 `Settings.mineru_base_url` 及 `MINERU_*` 超时配置（地址读取环境变量 `MINERU_URL`）。未配置地址时不注册 `mineru_parse`，引用它的 Skill 会在注册时因工具不存在而显式失败。
- 新增 S3 兼容对象存储（MinIO）支持：`S3BlobStore`（`storage/s3.py`）实现 `BlobStore` 协议，键布局 `blobs/{user_id}/{ref}`；配置 `S3_ENDPOINT_URL` 即启用，未配置回落到 `LocalFsBlobStore`。`Services.store` 类型放宽为 `BlobStore` 协议，`store_for()` 与 `from_settings()` 按配置选择实现，上层调用方不变。新增依赖 `minio>=7.2.20`。
- 新增文档目录视图抽象 `DocumentStore`（`storage/documents.py`），两个实现共用同一协议：`S3DocumentStore` 写 `documents/{user_id}/{pdf_sha256[:16]}/{path}`，`LocalDocumentStore` 落本地 `documents_root/`。配置 S3 且配置了 `documents_root` 时通过 `TeeDocumentStore` 双写（MinIO 是后端存储，本地留一份可直接打开的层级视图）；只配其一时单写。任一后端失败只记 warning，不影响其他后端和 Tool 成功。`mineru_parse` 只依赖协议，输出 `local_dir` / `files[].local_path` 为定位标识（MinIO 为 `s3://bucket/key`），并追加 `index.json`（每次解析一条：`task_id`、`doc_out`、`path → blob_ref → 定位`）。

### 变更

- `mineru_parse` 的轮询超时抛 `MineruError` 而非 `TimeoutError`，避免被 `ToolRegistry` 的外层 `wait_for` 混同为通用 `timeout` 而丢失任务 ID 与当前状态。
- `mineru_parse` 各阶段超时通过 `MineruTimeouts` 从配置注入（`MINERU_TIMEOUT_S` / `MINERU_POLL_INTERVAL_S` / `MINERU_SUBMIT_TIMEOUT_S` / `MINERU_STATUS_TIMEOUT_S` / `MINERU_RESULT_TIMEOUT_S`），环境变量名沿用已有 `.env`，服务地址读取 `MINERU_URL`。Tool 外层超时覆盖轮询上限与各阶段超时之和。
- 二进制产物（`content_base64` 与 `/download`）解码后按服务端 `size_bytes` 精确校验，不符即失败；`content` 路径（文本/JSON 对象）不做长度校验，因为服务端给的是解析后对象而非原始字节，重序列化长度必然不同。

### 安全

- `mineru_parse` 对服务端返回的产物 `path` 做校验：拒绝绝对路径、空段、`.`/`..` 段、控制字符、反斜杠、冒号和 Windows 保留字符，防止拼入 `/download/{path}` URL 或落盘时穿越；其余 Unicode（中文、空格、括号等）放行，`/download` 路径按段百分号编码。
- `S3BlobStore` / `LocalDocumentStore` / `S3DocumentStore` 对 `user_id` 与相对路径做同等校验。

### 文档

- README 补充内置 Tool 表、`mineru_parse` 输入输出结构与显式失败条件、Blob 上传用法、存储布局（MinIO 与本地两种模式）；`.env.example` 增加 `S3_*`、`MINERU_*` 与 `DOCUMENTS_ROOT` 配置项。

### 验证

- `ruff format --check drugpaper tests skills`、`ruff check drugpaper tests skills`、`mypy` 全部通过。
- 完整测试：97 项通过，11 s 正常退出（`tests/unit/test_s3_storage.py` 23 项：读写回环、幂等、缺失、非法 ref、用户隔离、非法 user_id、S3 错误包装、响应流释放、URL 代理、目录视图层级与 `index.json`、路径校验、写入错误包装、客户端 URL 解析、`Services` 按配置切换（含 S3 + 本地双写）、`TeeDocumentStore` 全后端写入 / 单后端失败隔离 / 全部失败抛错 / 至少一个后端；`tests/unit/test_mineru_tool.py` 31 项）；1 项 PostgreSQL 集成测试因未设置 `TEST_DATABASE_URL` 跳过。
- 修复测试基础设施：`FakeMineru` 的状态序列迭代器原在 `transport()` 内只创建一次，同一 transport 第二次解析时永远返回 `running`，导致 Tool 按配置轮询 20 分钟、pytest 进程不退出。现改为每次 `POST` 重置。
- 真实 MinIO 端到端（`10_1021_acs_jmedchem_2c00949.pdf`，8.2 MB / 17 页，MinerU `0.1.0`，MinIO 容器 `127.0.0.1:19000`）：`S3BlobStore` 生效，77 个产物全部写入 `blobs/default/{ref}` 并逐一回读长度一致；目录视图 78 个对象写入 `documents/default/add53facc553df30/`，`images/`、`merged_images/`、`debug_*/` 层级完整，`index.json` 记录完整；Tool 总耗时约 91 s，无 warning。审计确认零测试残留。
- 真实验证发现并修正：minio-py 只接受 `host:port` 不接受带 scheme 的 URL（`S3_ENDPOINT_URL` 沿用 boto3 风格，`make_client` 解析 scheme 决定 `secure`）；minio-py 构造参数名为 `access_key` / `secret_key`。

## [Unreleased] - 2026-11-29 · 业务残留清理与渐进式披露接线

### 新增

- 默认 `assistant` Agent 接入渐进式 Skill 披露：每轮 prompt 注入有界能力目录（`CapabilityRouter` 按 manifest 触发词预选，L1→L0 预算降级），Skill 需通过 `load_capability` 激活后才能调用（最多 6 个、LRU 卸载、空闲 4 轮自动卸载）；未激活的 Skill 直接调用显式返回 `capability not loaded`。
- `AgentDefinition.progressive_disclosure` 开关：开启时 Skill 不再静态开放；`collaborator` 保持固定工具集且不开放披露元工具。
- `Settings.prompts_root`：宿主公共 prompt 片段目录可配置（默认 `./prompts`，支持 `PROMPTS_ROOT` 环境变量）；`SkillRegistry`/`SkillWatcher` 注入使用，热加载仅在该目录存在时监听。

### 变更

- 新增 `drugpaper/compose.py` 承接 prompt 组装基础设施（token 估算、`PromptAssembler`、能力目录打包），只依赖 gateway 消息协议；`skills` 引擎与 `capabilities` 披露层共同依赖它，消除 `skills ↔ capabilities` 循环依赖。
- `LayeredContextAssembler` 迁至 `agent/defaults.py`（ContextAssembler 扩展点实现），带精确类型标注。
- 能力披露元工具（`find/describe/load/unload_capability`、`read_skill_resource`）不再绑定共享 Toolset 实例，改按受众与容量上限构建；agent 侧只开放 `skill`/`toolkit` 两类能力，不能经披露加载绕过 `AgentDefinition` 的工具边界。
- `DisclosureToolset` 受众默认值改为 `agent`；`DisclosureContext` 支持 `kinds` 过滤。
- `SkillServices` 移除未接线的 `default_toolset` 字段。

### 修复

- 删除业务残留：`prompts/common/` 下含剂量、靶点、论文文本等旧业务语义的片段（无任何 Skill 引用），同步删除死代码 `load_fragment` 与 `PROMPTS_ROOT` 模块路径推导（pip 安装后指向错误位置），Dockerfile 移除对应 COPY。
- 删除根目录空的 `scripts/` 残留目录。

### 验证

- `ruff format --check drugpaper tests skills`、`ruff check drugpaper tests skills`、`mypy` 全部通过。
- 完整测试：43 项通过（新增渐进式披露端到端、未激活拒绝后恢复、collaborator 固定工具集 3 项用例）；1 项 PostgreSQL 集成测试因未设置 `TEST_DATABASE_URL` 跳过。

## [Unreleased] - 2026-11-29 · Agent Loop 审计修复

### 新增

- `AgentRunner.resume()` 与 `POST /api/v1/runs/{run_id}/resume`、CLI `drugpaper resume RUN_ID`：从 checkpointer 恢复中断的运行；已结束的运行直接返回结果。提供与原运行一致的 `session_id`/`task_id` 才能重新接上结果发布链路。
- `CollaborationService.fail_task()`：把未完成任务显式标记为 `failed` 并广播 `task_failed` 事件；同一错误幂等去重，已完成任务保持原状；失败后 `start_task` 会递增 `attempt` 并生成新的生命周期幂等键，支持重启后完成。
- `AgentRunResult.published` 与 `run_end` 追踪字段：标记最终答案是否已通过 `result_sink` 成功发布，作为任务失败传播的依据。
- 运行时测试补充：预算步数耗尽强制作答、工具调用超限跳过、纯文本结构化转换、取消后恢复、`submit_answer` 消息成对、校验耗尽不发布等 14 项新用例。

### 变更

- `submit_answer` 的每个 tool_call 现在在运行结束（成功、校验失败或持久化失败）时都有成对的 `role=tool` 消息，符合 OpenAI 协议要求，历史消息不再包含孤立工具调用。
- 运行绑定会话任务但未成功发布结果时，`AgentRunner` 自动调用 `fail_task` 显式标记任务失败；任务不再停留在 `queued`。取消（`CancelledError`）视为可恢复，不标记失败。
- LangGraph 把节点内取消包装为 `NodeCancelledError`；运行时将其恢复为 `CancelledError` 语义向上传播，不再误判为运行错误。
- 带 `topics` 过滤的 `read_events` 是临时查询，不再推进持久化游标；被过滤跳过的公告不会永久漏读，恢复至少一次投递语义。
- `AgentDefinition.tools` 引用未注册工具时 `AgentRunner` 显式抛错，不再静默丢弃。
- `SkillRegistry.resolve` 从快照重载时复核 `content_hash` 与注册时冻结的版本一致；被篡改的快照显式失败并要求重新注册。
- `DbTracer` 按 `run_start` 事件中的 `user_id` 归属运行记录，非默认用户也能通过 `GET /runs/{run_id}` 读到自己的记录；`run_end` 后清理进程内 `_meta`。

### 修复

- `SkillRuntime` 进程内去重锁字典在超过 256 个 key 时清理空闲锁，避免长期运行进程无界增长。

### 验证

- `ruff format --check drugpaper tests skills`、`ruff check drugpaper tests skills`、`mypy` 全部通过。
- 完整测试：40 项通过；1 项 PostgreSQL 集成测试因未设置 `TEST_DATABASE_URL` 跳过。

## [Unreleased] - 2026-11-27 · Skill/Tool 执行链加固

### 新增

- 新增 `pdf_pages` Skill：从 BlobStore 读取 PDF，将指定页渲染为 JPEG，或将 1–4 页按最多 2×2 网格拼成缩略图；输出图片写回 BlobStore 并返回 `pdf_page_images` Artifact。输入 Schema 限制页码数量、DPI、JPEG 质量、最长边与格间距，越界页码、加密/损坏 PDF 和缺失 blob 均显式失败。
- Skill 回放用例支持在 `tests/fixtures/` 放置二进制 fixture，并在输入中用 `"$fixture:<相对路径>"` 引用；回放时 fixture 按 SHA-256 写入内存 BlobStore，`pdf_pages` 的渲染与拼接回放不依赖磁盘路径或外部服务。
- 新增 `tool_echo` 示例 Skill，覆盖 `manifest.tools` 声明、Skill 内调用框架 Tool、回放桩、Artifact 持久化与引用返回的完整链路。
- Skill 回放用例支持通过 `tool_results` 为声明的 Tool 提供确定性结果，避免注册测试依赖真实外部服务。

### 变更

- 回放执行上下文现在提供 `MemoryBlobStore`，使 Python Skill 可以在注册测试中走与生产一致的 `ctx.blobs` 读写路径。

### 修复

- Skill 运行上下文现在接入框架 `ToolRegistry`；Skill 可调用 `manifest.tools` 白名单内的非 Skill Tool，并继续复用参数校验、超时、错误转换和输出约束。
- 修正 Skill Tool 的 `refs`：返回实际 Artifact ID，不再错误地返回输入 `target_ref`，从而与引用校验语义一致。
- Skill 禁用或删除后，刷新能力注册表会同步卸载对应动态 Tool，避免旧版本继续被调用；同时阻止 Skill 名称覆盖框架内置 Tool。
- 没有 `tests/cases/*.json` 的 Skill 不再因空集合判断而误通过注册，现以 `E_CASE_MISSING` 标记为无效。
- Tool 引用协议注释统一为稳定对象 ID，避免将引用误限定为旧的节点模型。

### 文档

- README 与 `skills/README.md` 补充 `pdf_pages`、BlobStore PDF 输入、`$fixture:` 回放 fixture 以及内存 BlobStore 的说明。
- README 明确 Skill 至少需要一个回放用例，并补充 Tool 白名单、运行时失败行为、热卸载及 `tool_results` 写法。
- 新增根目录 `AGENTS.md`，固化项目最终目标、架构边界、Tool/Skill 契约、单会话 JSON 协作原则、上下文与多智能体演进要求，以及后续智能体的测试和交付标准。

### 验证

- `ruff format --check drugpaper tests skills`、`ruff check drugpaper tests skills`、`mypy` 全部通过。
- 完整测试：26 项通过；1 项 PostgreSQL 集成测试因未设置 `TEST_DATABASE_URL` 跳过。
- `pdf_pages` 注册时两个回放用例（`render_pages`、`stitch_pages`）通过；单元测试验证真实渲染尺寸、JPEG 输出、2×2 拼接、越界页码、超量页码和缺失 blob 的失败路径。

## [0.6.0] - 2026-11-26 · 框架收口与可运行 Agent 闭环

### 变更

- 删除残留的文档、化学、视觉、检测、OPSIN、YOLO、MinerU、MolParser、Figure/Reader/Lookup 等业务模块、配置、prompt、脚本和服务定义；核心包只保留通用 Agent 能力。
- 删除旧业务前端 `web/`、旧部署件 `deploy/`、`services/moldet/`、`services/opsin/` 及全部阶段脚本；这些内容仍可从历史提交恢复。
- `SkillManifest` / `SkillResult` 去掉 `vision_structuring`、节点/事实/关系提议和化学字段，只保留通用的输入/输出 Schema、产物、质量、预算、工具白名单与披露。
- `ToolContext`、`RunRow`、`ArtifactRow`、`AgentSessionRow`、`SkillContext` 的 `document_id` 统一改为可选的 `scope_id`，框架不解释其业务语义。
- Alembic 迁移收敛为单一 `0001_framework` 基线，只创建运行、Artifact、Skill/能力和会话协作表；PostgreSQL 仍准备 `lg` schema 给 LangGraph checkpointer。
- `pyproject.toml` 移除 yolo extras 与不再使用的 rdkit/opencv/pillow/pint/pgvector/celery/jsonpatch/regex/wordninja 等依赖；`uv.lock` 同步收敛。

### 新增

- 新增 `AgentRunner`：装配 `AgentConfig`、工具集、模型、Tracer、Checkpointer、`SessionResultSink` 与 `SessionDiscoveryInjector`，API/CLI 不再手拼运行时。
- 新增内置 `echo` / `now` 工具；`bootstrap` 同时注册内置工具、协作工具和元工具。
- 新增示例 Skill `skills/text_echo/`，覆盖 manifest、SKILL.md、Schema、脚本、回放用例、注册测试、执行与 Artifact 落库。
- 新增 `POST /api/v1/agents/{name}/runs`、`GET /api/v1/agents`、`GET /api/v1/runs/{run_id}`。
- 新增 CLI `drugpaper agents` 与 `drugpaper run`，可直接跑通一次 ReAct + 工具调用 + 结构化答案。
- `Services` 统一管理数据库、Skill、Tracer、Checkpointer 生命周期；API lifespan 与 CLI 共用。
- 新增 `CitationValidator`：引用必须出现在本轮工具结果中，失败时先重答再清理无效引用。
- API 通过 `api.principal.UserIdDep` 预留多租户入口；当前固定 `default`，不实现鉴权/RLS。

### 修复

- `PromptAssembler` 现在按预算裁剪历史，并以 `user` 消息为切点避免孤立的 tool 结果；`LayeredContextAssembler` 的 per-run 缓存改为有界 LRU，`last` 按 run 读取，避免并发串扰。
- 能力披露写库失败不再打断已完成的模型调用。
- 节点异常统一转为 `AgentRunResult(stop_reason=error)`，不再向调用方泄漏未处理异常。
- `AgentRuntime.run` 检测已存在的 `run_id` 检查点并显式报错；恢复必须走 `resume()`。
- `AgentRunner` 在返回前 flush Tracer，保证 `GET /runs/{run_id}` 立刻可见。

### 验证

- `make test`：20 个单元测试通过；PostgreSQL 集成测试在未设置 `TEST_DATABASE_URL` 时跳过。
- 设置 `TEST_DATABASE_URL` 后，嵌入式 PostgreSQL 集成测试通过：迁移、checkpointer、Agent 运行与 `runs` 落库均为实库验证。
- `make lint`：ruff check、ruff format --check、mypy strict 全部通过。
- 空 SQLite 执行 `drugpaper db upgrade` 只创建 12 张通用表；PostgreSQL 同样创建 12 张表并准备 `lg` schema。
- 假模型端到端验证：直接调用与 HTTP API 均完成 `echo` / `text_echo` 工具调用、`submit_answer`、Schema 校验、引用校验与 `runs` 落库。

## [0.4.0] - 2026-11-26 · 单会话多 Agent JSON 协作与持久化记忆

### 新增

- 新增单会话协作边界，使用独立的 `session_id`、`task_id` 与 `run_id` 区分大任务、子任务和单次执行，不形成跨会话长期记忆。
- 新增 `agent_sessions`、`agent_tasks`、`session_objects`、`session_events`、`session_cursors` 五张持久化表；迁移已并入 `0001_framework` 基线。
- 子任务创建时冻结 JSON Schema 与 Schema hash；最终产物经 Draft 2020-12 Schema 校验后，将不可变原始 JSON、payload hash、任务完成状态和 `task_completed` 公告在同一事务提交。
- 相同最终结果支持幂等重放；不同结果或幂等键内容冲突会显式失败；修正通过 `supersedes_id` 发布新版本。
- 实现“发现与取数分离”：共享公告只携带生产 Agent、责任范围、Schema、topic、字段目录、统计量、对象 ID 和 hash 等描述卡。描述卡属于不可信发现数据，不能作为事实或证据。
- 新增 `search_shared_objects`、`inspect_shared_object`、`read_shared_events`、`publish_shared_object` 四个模型工具，并注册到默认工具表；具体 Agent 仍通过 toolset/disclosure 决定是否开放。
- `AgentRuntime` 新增可选 `SessionDiscoveryInjector` 与 `SessionResultSink`。目录卡注入默认限制为每轮 20 条、8,000 字符，未装入的公告留待后续轮次；公告游标随 LangGraph checkpoint 推进。
- 只有通过运行时结构与业务校验的最终 JSON 才会持久化；持久化失败转换为显式运行失败，不产生虚假成功状态。
- 新增 `/api/v1/agent-sessions` 下的会话创建、任务创建/启动、结果提交、对象搜索/读取和公告读取接口。
- 新增 `docs/interfaces/session-collaboration.md`，说明装配方式、数据边界、JSON 引用规则与一致性保证。

### 验证

- 协作层 10 项单元测试通过。
- Ruff 与定向 mypy 检查通过。
- Alembic 从空 SQLite 数据库升级至 head；五张协作表及 JSON 对象复合唯一约束实库确认。
- 7 个新增 OpenAPI 路径正常生成。

## [0.3.1] - 2026-10-01 · Skill 运行时与渐进式披露

- 保留严格的 Skill 包加载、Manifest/Schema 校验、版本注册、快照、执行、文件监听与运行时协议。
- 保留能力索引、触发路由、分层披露、Prompt 预算组装、元工具和动态 Toolset。
- 保留模型任务路由、Skill 执行上下文、材料装配和 Artifact/Run 持久化基础。

## [0.2.0] - 2026-09-30 · 持久化与存储基础

- 保留 SQLAlchemy 异步数据库、Alembic 迁移链和 SQLite/PostgreSQL 兼容基础。
- 保留 Artifact、运行记录与依赖等通用持久化模型及 artifacts 仓储。
- 保留本地内容寻址 BlobStore、数据库 Tracer 和 LangGraph checkpoint 支持。
- 保留 Work Unit 与 Artifact 等通用领域模型。

## [0.1.0] - 2026-09-30 · 最小 Agent Runtime

- 保留模型消息、请求、响应与结构化输出协议，以及 OpenAI 兼容模型客户端和任务路由。
- 保留 Tool 协议、Tool 注册表、参数校验、超时、异常转换与有界输出。
- 保留 `AgentState`、预算、扩展接口、默认 Toolset/ContextAssembler 和 `AgentConfig`。
- 保留基于 LangGraph 的 `AgentRuntime`：模型调用、并行工具执行、最终答案提交、校验反馈、预算终止、恢复与 tracing。
- 保留 JSONL、控制台和数据库 tracing 实现。
