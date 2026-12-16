# 流程图解析 Agent 与 Skill（单路线 / 多路线）

> 2026-12-14：0.3.1 已实现[最后兜底与三字段备注](design/route-extraction-workflow-and-vlm-fallback.md)，输出 Schema 2.1；读取兼容2.0。新包默认staged，宿主更新依赖并显式激活后使用，本次未替换共享服务的旧激活版本。

源码提供 `route_extractor` Agent 和 `single_route_extract` 0.3.5 Python Skill。新包注册回放通过后为staged，由宿主显式激活；2026-12-14记录的共享服务版本是0.2.7。运行入口为现有Agent API、Skill工具、Agent CLI及宿主SkillRuntime；/skills API仅提供目录/管理，不提供独立运行端点；前端支持最终结果只读节点图，但不自动解析上传图表，未增加解析启动按钮、上传处理进度条或并发调度。完整业务设计见[统一Schema与检查规则](design/route-schema-and-review.md)。

分子结构的阶段规则：回填前节点、通式骨架、图像型取代基和变量候选均以molecule_index占位，跨图或新目录带catalog_ref；node_id及论文编号不等于分子index。仅指代且无检测条目时引用为null；已有检测但结构识别失败仍保留真实index，缺失结构留空并记录缺口，文字基团按原文保留。结构审查通过后，宿主按冻结目录与index读取已存smi/esmi并复制到只读原始回填字段；解析模型不重新生成、不手抄已有结构。通式完整成员只采用真实拼接worker结果，规范化结构只采用可核对的工具结果，缺失/失败保留明确状态。最终节点内结构由宿主转换，内部批准route保持索引，来源与历史可追溯。0.2.1已将规则同步写入Agent系统提示、Skill说明、解析/拼接及审查提示；历史冻结版本不原地改写，已运行服务需重新加载新版本后使用新指导。

## 准备与调用

先执行数据库迁移 `uv run drugpaper db upgrade`；若需拼接，安装 `uv sync --extra molecule-assembly`。模型注册表需包含 `route_extract` 与 `route_review`，使用已有视觉stage；自定义模型配置需自行增加这两个任务，缺失时Skill明确不激活。

宿主创建协作session和writer task，在当前用户的文档scope中调用 `prepare_route_extraction(block_ref, classification_id, request_id)`。接受当前、无复核标记的 `Synthetic_Scheme_Single` 或 `Synthetic_Scheme_Multi` 分类，并再次核对图像/layout版本。返回file_id、文件版本及来源快照；仅创建独立会话文件，不覆盖原文档或Figure 2草稿。

然后调用：

```json
{
  "target_ref": "准备工具返回的file_id",
  "inputs": {
    "file_id": "准备工具返回的file_id",
    "mode": "structure_only",
    "max_actions": 30
  }
}
```

使用完整回填时mode为with_hydration，必须显式设置format_check_limit（1至20；这是允许的配置范围，不是已约定默认上限）。未给出时输入校验失败。max_actions是自主动作总预算，不是审查次数。

也可调用 `POST /api/v1/agents/route_extractor/runs`，传入document scope_id和宿主分配的session_id/task_id，在input中说明目标图、当前分类和执行模式。它准备材料并调用同一个Skill；本入口一次处理一张图，不自动派发其他图。跨调用的文献串行批处理队列仍待接入。首次使用可先通过分类目录取得权威classification_id，而不是猜内部引用。

## 自主执行与检查

解析者每次返回严格动作：工具读取/探索、局部Patch、主动申请结构审查、主动申请格式检查或保留受阻草稿。修改成功不会自动发起检查。

- 第一阶段自主看图、查全文、看其他图表、补充成员映射；节点内groups逐成员展开，沿用Figure 2字段，不凭变量域推断组合。
- 独立结构审查仅在显式申请且提交门槛满足后调用，批准前禁止执行拼接。最多五次有效pass/revise结论，格式无效/服务异常不是有效审查，所有尝试仍受动作/模型/时间预算限制。
- 取代基键因审查修订而改名时，控制器核对审查快照，确认是同一成员、旧键已删除、新键此前不存在且当前值严格满足原意见，才记录指针迁移。原审查和明确的逐项答复继续保留，下一轮仍由独立审查核实。
- 正式审查有独立提示和上下文，读取指定版本JSON、原图/标注图及补证材料，不读取解析者聊天历史。问题持续留在原解析上下文，不因下一次Patch回执覆盖而丢失；解析者自主修订后再主动提交。
- 审查报告每项必须提供可解析的`/route/...` Pointer、该固定版本的`current_value`、修正后的精确`expected_value`（删除时expected_exists=false）、问题类型、修正要求及已读取的`route.evidence` ID；宿主核对当前值和证据引用，不合法报告单独保存为`invalid_structure_review`，不扣正式次数。新的审查会收到确定性契约错误反馈，但不会读取解析者聊天。
- 解析者在修改/补证后调用`address_review_issues`，逐项保存`corrected/disputed/blocked`、原因及证据。修正必须改变被指出的字段；异议必须新增原始来源/区域证据，重命名证据或改写说明不算补证；受阻项不得送审。补丁本身不等于已答复，漏项或修正后又恢复原值时拒绝再次送审。
- 已正式审查的同一`route_digest`不可再次送审，即使文件版本因序列化变化而增加也不例外；拦截不调用模型、不扣正式次数。不同JSON仍须完成逐项答复，不能只改无关描述绕过闭环。补证需写入route证据才进入新快照；不能仅带着相同结果反复请求审查。所有尝试仍受总动作/模型/时间预算限制。
- 结构通过后，具体节点的原始结构由目录确定性初始回填并保持只读，规范化结果另存；解析者继续准备通式操作、调用真实拼接worker并写入hydration。确定性worker不递归调用SkillRuntime。
- 二阶段先为全部成员建立pending记录，按真实报告自动逐项回填；无遗漏/无pending且非成功项有具体诊断后才允许申请最终格式检查。UNUSED_DEFINITIONS等可修正的调用约束不能直接当作最终化学能力缺口。resolved成员必须绑定本任务真实报告、匹配冻结源及实际候选；这些是提交/来源门槛，不做化学内容审查。正式格式检查独立计数，通过不表示化学正确。

草稿/回填Schema分别位于 `skills/single_route_extract/schemas/route.json`、`hydration.json`，通过Pydantic契约生成，版本为首版实施草案而非永久冻结。保留Figure 2的nodes/steps字典、groups数组、variant_id、substituents、positions、source_row和evidence。sites/特殊结构等更细扩展尚未接入，不向当前严格Schema随意添加字段。

节点`references`只保存原文的化合物编号、组统称或名称，无标注时为`[]`；`evidence`保存证据ID。送审门槛要求原文指代与证据key命名空间分开，防止把引用证据误当化合物编号；若原文标签恰好同名，应更换证据key而保留原文。审查者仍须逐节点对照原图核对标签，不能以成员已完整替代节点指代检查。

### 取代基与位点

`substituents`记录基团身份或图像分子引用；`positions`仅记录骨架位点，保留撇号和当前骨架编号方案；`source_row`逐字保留原始单元格。比如原文`3′-Cl`拆为`substituents.X.text="Cl"`、`positions.X="3′"`，而`source_row.X`仍为`3′-Cl`。基团名称内的合法编号（如`2-pyridyl`）不误拆为骨架位置。

送审门槛拒绝把`3′-Cl`、`4-CHO`整段写进位置字段，或同时在位置和基团中重复骨架编号；不会自动猜测化学位点、转换另一图的编号或修正撇号。原文单元格是否抄对仍需内容审查对照图像，格式/确定性检查不能保证这一事实。关键位点不明或来源冲突时先记缺口、补证，不能以空位置对象伪装已解决。

### 原子映射与确定性回填

`prepare_molecule_graph(file_id,node_id)`从当前会话的冻结节点原始结构取源，返回稳定atom-map、原子/环/邻接及环锚点最短键距离和派生标注图。原始SMILES索引、atom-map、YOLO index和论文locant互不等同；工具不自动推断论文位点。可按有来源的显式map移除可变支链或替换占位原子，原始识别数据不修改。输入也可为独立esmiles；最多128原子，删除/替换必须有原因与引用，派生图不作为论文原图证据。

`assemble_route_molecules(file_id,node_id,request={adaptation,...})`可省略原始scaffold_esmiles，由宿主读取原始节点，显式字符串不一致则失败。文字基团还可省略members，由批准groups生成定义、位置和证据，顶层member_ids选择最多32个variant_id；需要图像片段/自定义变量别名时显式传members。所有定义/位置必须被操作消费，未消费是计划输入错误，不代表功能不支持。

宿主校验报告hash、成员ID、冻结来源和唯一实际候选，通过现有JSON Patch自动回填完整报告中的所有成员；支持分页报告，不依赖LLM抄写SMILES。续跑自动恢复已存在成功报告，失败/旧报告读取不降级成功成员。修正结果生成新的JSON版本，不修改报告原件。

二阶段提示按需加载拼接协议。模型上下文明确提供working_file.file_id、版本及预算；已成功成员的详细结构折为带Pointer的目录，按需read_json读取本工作文件。过时派生图和重复报告折叠；正式结构审查不读取派生图作为原图依据。完整权威JSON、候选和报告不裁剪。相同报告页连续读取会被拦截，持续无进展明确保留待复核，不能耗尽次数后冒充成功。max_actions默认30、可显式设至160；上限调整及版本续跑必须保留旧计数与审计，不重置消耗。

## 工具、来源与持久化

`prepare_route_image` 复用同图结果，返回标注图、分子目录快照及hash；recompute=true按缺失环节调用已注册检测/裁剪/识别工具，保留已有index，生成任务内新目录和标注图，不覆盖documents.molecular_result。缺远端配置明确失败；无记录与零检测分别表达。目录过大时固定catalog_ref后用offset/limit分页，不能把截断数据用于拼接。也可传已有catalog_ref并recompute=true在旧快照基础上补识别，生成带based_on_catalog_ref的新版本，原快照和框号保持不变。

`assemble_route_molecules` 调用可信包的确定性worker并保存完整报告。第二阶段会披露拼接worker的真实参数Schema，避免模型猜测字段。新adaptation计划可省略source_esmiles_sha256，由宿主计算绑定实际输入；显式传入的hash不覆盖，错源计划仍失败。成员分页用report_blob_ref和offset/limit读取，不重新执行拼接；模型不得将报告的ambiguous/needs_input当作resolved。当前worker路径属于宿主安装包，不是Python进程沙箱。

JSON修改始终经过既有patch_json，提交前校验候选副本和阶段写权限，提交后核对完整hash。仅允许改当前阶段子路径，批准的route在回填阶段只读。控制状态另存route_extractions表；route_execution_state只允许受信Skill调用上下文，解析动作不可调用它。两个计数、批准digest、版本、工具材料及自主动作记录均持久化，不能靠模型写approved字段获得批准。

工具材料写Blob并向解析者/审查者提供有界内容与实际图像；过往检索摘要折为有来源的目录卡，必要时read_route_material按固定result_ref/Pointer读取权威原始JSON，已引用的文本证据保持可核对，探索者结论不作为原始证据，Python Skill显式解析图像字节。重复补丁历史不反复塞入Prompt，当前权威JSON及最新动作/错误始终可见；超过材料/动作/模型/时间预算明确终止并保留草稿。

## 恢复与结果边界

待提交Patch参数先保存，提交后中断可按原request_id/版本/hash幂等核对，避免数组重复追加。同一父run的再次执行可以读取检查点和累计次数；跨run占用或冻结Skill变化明确拒绝，需要宿主显式恢复/交接或版本迁移，首版没有通用接管接口。异常/取消尽力标记interrupted并保留已提交文件；不声称能在任意外部模型调用内部精确续跑。

Artifact类型为single_route_extraction，当前输出Schema为2.1，读取兼容2.0。payload包含业务status、file_id/version/hash、审查与格式检查次数、报告、批准digest、缺口反馈及可直接使用的route。structure_only时representation=indexed，route保留第一阶段索引；with_hydration时representation=inline_smiles，节点、scaffold、分子型取代基及变量域的molecule_index/catalog_ref在各自位置替换为smiles。通式保留esmiles注释，每个groups成员增加complete_smiles、assembly_status、assembly_result_ref及assembly_diagnostics；完整SMILES只来自实际成功且来源匹配的拼接候选，未成功为null，多个候选不任意选一个。具体节点优先采用已有normalized_structure，否则采用目录识别结构；仅指代/未识别节点的smiles可为null。节点ID、原文编号、位置、证据和步骤保留。

内部工作文件仍保留冻结的索引route和独立hydration，用于JSON Patch、自主修订、恢复与来源校验；最终route由它们确定性生成，不反写批准route，也不额外消耗审查/格式次数。file_id/version/hash及approved_route_digest指向内部权威工作文件，不是最终展示route的hash。跨图来源通过该文件及目录快照追溯。必须读取业务status与Artifact.status，不能把SkillOutcome.completed当作内容提取成功：structure_completed只代表第一阶段完成；partial/needs_review保留部分结果；失败则通过Runtime失败回执表达。化学内容未经第二阶段独立审查。

原文档基础流水线、自动分类设置和前端行为不因本Skill启用改变。类别到所有Skill的自动派发、跨图完整路线任务拆分、跨run接管、上传进度/SSE与多图并发仍待后续；遇到需要修改已批准route时显式request_structure_revision回到第一阶段，旧批准失效且五次额度不重置；重新通过后清理过期回填并重新准备，历史仍在JSON版本中。

## 图表结果文件

单路线和多路线产物在提交后写入已配置的本地文档目录与 MinIO，均使用对应 PDF 的
`figure_results/page-<页码>-region-<区域编号>/<artifact_id>/route_result.json`。
页码从 1 开始，区域编号沿用冻结版面的编号。文件包含产物 ID、版本、冻结图表来源和完整保存结果，结果状态与原产物一致。

已有版本或写入本地失败的产物可通过 CLI 补写。同一产物 ID 对应同一路径，可重复执行。

```bash
.venv/bin/drugpaper export-figure-results --document-id <document_id>
```

## 最终JSON的前端节点图

Agent可调用`show_route_graph(artifact_id="实际产物ID")`取得`/graphs/routes/{artifact_id}`展示链接。普通assistant由宿主开放该能力，doc_qa在文档scope下开放，route_extractor也可在Skill返回产物后调用。输入不接受节点JSON或用户/会话身份；工具按ToolContext核对权限，不调用模型、不重新解析，不把整份JSON复制进模型上下文，refs仅返回真实Artifact ID。将返回url作为Markdown链接给用户即可。

独立页通过`GET /api/v1/route-graphs/{artifact_id}`读取精确产物，与图表弹窗共用渲染组件。该入口不会自动选择另一次结果；历史产物核对其已保存file_version/hash，并明确显示历史标记，基础来源过期仍拒绝。Schema 2.0由固定字段映射为节点/步骤，其他版本需显式适配，不按Figure名称或节点编号处理。完整协议见[展示能力设计](design/route-visualization.md)。

文档查看器打开图表详情后，前端读取 `GET /api/v1/documents/{document_id}/route-result?block_ref=blk:页:区域`。该接口读取最新工作文件的结构预览，或与工作头精确绑定的single_route_extraction最终Artifact，不启动模型、拼接或解析。按当前用户及文档选择该区域最近的有效产物记录，并核对会话文件、工作版本/hash、layout、原图和解析代次；较新的待复核/失败/过期结果不会被旧成功结果掩盖。来源扫描有200项上限，超限明确报错。

仅业务completed、Artifact completed、Schema 2.0、inline_smiles且来源/版本匹配时返回ready及完整最终payload。structure_only、待复核、尚无产物、旧格式、过期或损坏均显式反馈，不从识别目录临时拼一个“最终流程”。前端匹配文档/layout/区域/原图后直接使用result.route，不重新识别、不猜箭头或条件、不按节点ID猜分子index。

节点可拖拽，空白可平移，支持缩放、展开及重置布局；悬浮/聚焦显示已保存的SMILES/eSMILES和通式成员，点击成员查看取代基、位置、complete_smiles及诊断。每个step显示为连接点，分别接入reactants和products，避免把多输入/多输出展开为独立反应。direction控制单向/可逆/未知虚线，未报告条件如实标注。仅展示已有5节点不自动将25个通式成员重新解释为25条流程节点。

拖拽只修改浏览器展示坐标，以artifact_id和文件hash隔离保存；不会提交JSON Patch或改写工作/Artifact。切图、关闭及过期请求会取消并丢弃迟到结果；尚未交付或仅结构完成时每10秒重读，离开停止。已有完整结果不持续轮询，可手动刷新。界面提供原始结果JSON下载，不提供解析启动或事实编辑。

初版验收见[流程节点图记录](validation/route-visualization-2026-12-13.md)，工具及实际前端修复见[本轮验收](validation/show-route-graph-2026-12-13.md)。8000旧后台曾因未加载路由返回404，本轮已重载并在实际5174点击Figure 2确认显示；不需要重新解析论文。

## 验证记录

最新二阶段结果见[Agent拼接与回填验收](validation/route-hydration-2026-12-12.md)：25成员真实拼接、自动回填，原图核实控制对照25/25；已纠正旧46号基准错环。此前最新闭环结果与限制见[审查闭环验收](validation/route-review-loop-2026-12-12.md)：Figure 2修正版第一阶段用一次正式审查通过，25成员字段与基准一致；保留关系类型和近似证据框限制。更早的[首版验收](validation/route-extraction-2026-12-12.md)保留原始失败与独立图/拼接测试，不代表最新重跑结果。

## 问答时复用已有解析

图表加入上下文后，doc_qa可将流程问题交给explorer。探索Agent使用 `lookup_route_result(block_ref)` 发现最新结果，再用 `inspect_route_result(artifact_id, pointer, offset, limit)` 按需读取最终节点、步骤、条件、展开成员及已回填结构。目录卡不是事实依据；省略内容需下钻或翻页。结果不足时继续检索正文、查看原图/其他图表补证，不重新解析已有产物、不生成替代SMILES。

探索返回的route finding保留产物ID、JSON Pointer与payload hash；区分机器解析与独立化学审查。缺失、过期或未完成结果明确说明。该能力面向单图单路线/多路线最终JSON，显示链接仍使用 `show_route_graph`。详细契约见[探索Agent设计](design/explorer-subagent.md)。

当前explore_document支持普通文档对话；显式协作session下的独立探索子task分配尚未实现，调用会明确拒绝，防止丢弃会话限制。读取工具本身会按显式session过滤。

0.2.2开放多路线分类，目标仍是一张图：同一route可含独立子图、分支及共享中间体，提取/审查要求覆盖目标图全部路线，不按版面顺序强制连通。Skill及Artifact名称为兼容保留single_route_extract/single_route_extraction；历史冻结版本不变。

历史0.2.2测试见[Scheme1记录](validation/scheme1-multi-route-2026-12-13.md)，V7仍以needs_review保留。0.2.4已增加target_ref=file_id=inputs.file_id前置校验与历轮审查要求账本；历史错绑Artifact不原地改写。

## 0.3.3 单次执行与按节点回填

- Agent 对新工作文件调用一次 Skill。控制器完成拓扑识别、独立审查和回填；补证通过同一执行的已声明工具进入，工作文件、报告和检查点保持可读。
- 提示和图像按阶段组装。回填的稳定前缀有工具契约、批准的全图拓扑和原图，当前消息展开节点、相关步骤、未解决成员和相关补证。其它细节按 JSON Pointer 或工具结果引用读取。GPT 接口仍发送显式消息和稳定缓存前缀，宿主不依赖服务端对话存储。
- 有明确位点且原始骨架已冻结时，控制器按批准版本和节点预备一次确定性原子映射。映射图只提供原子编号，原文位点对应仍须证据支持。已有结果供模型复用，原图资料不足时再查图文。
- 调用 `assemble_route_molecules` 时绑定工作文件与节点。省略显式成员列表时，宿主从批准内容选择最多 32 个待处理文字成员，同一有证据的方案批量执行。不同映射可显式拆分，图像片段走原有显式绑定。工具失败会保留真实诊断，继续按常规补证和待复核规则处理。
- 拓扑审查区分未编号通式的变量域和有独立来源的实际成员。工作文件、产物Schema和独立审查门槛沿用现有契约。

## 0.3.2 模型调用与材料精简

- 第一阶段自查完成时，解析模型可在最后一批局部Patch的 `arguments` 同时给出 `submit_for_review: true`。先原子保存，再调用既有提交门槛和独立审查；已有草稿仍可单独申请，修订与逐项答复规则继续适用。
- 第二阶段按当前节点构建模型视图，保留所有节点ID、步骤、证据及成员状态。保留近期读取结果和当前节点的最新原子映射资料，历史结果用来源引用按需读。报告、权威JSON、图像证据与Schema 2.1继续沿用原有协议。
- 多条路线共享相同原始骨架时，带节点绑定的原子映射按节点和源结构区分。仍有未尝试成员时优先展开这些成员所在节点，已有失败诊断仍可按需读取。
- 全图回填常规成功、没有缺口且满足提交门槛时，控制器自动调用格式和来源校验。已说明的缺口或兜底结果仍走显式格式检查，采用兜底结果仍是 `needs_review`。格式检查保持独立计数。
- 合成流程图真实模型A/B与历史多路线材料字数对照见[验收记录](validation/route-extraction-cost-2026-12-15.md)。

### JSON 字段评估

目前继续保存完整工作 JSON 和 Schema 2.1 产物。拓扑及步骤原文、编号成员的原文与规范化字段、每项事实的证据引用、采用结果的来源报告、缺口和兜底备注用于审查或追溯。

可优先精简的是成功回填的重复结构。两个验收工作文件里，40 个已解决成员的唯一 `candidates` 条目都重复了 `normalized_structure`，且候选的 `operation_trace_ref` 等于 `assembly_result_ref`。按紧凑 JSON 统计，仅去掉这类等价候选，Figure 2 和第三页区域 1 的工作文件分别可减约 5,256 和 2,991 字符。如以后调整工作 Schema，可让成功记录保留采用结构和报告引用，歧义条目继续保留候选。成员重复的批准路线 hash 可以集中保存一次，并继续以 JSON Pointer 定位成员。共享图像或文本来源也可以在证据表中登记一次，各证据仍保留区域或 Pointer。当前版本保留现行字段和读取契约。

控制状态还有一处独立的存储重复。工具结果已写入 BlobStore，检查点仍同时保存 `result_ref` 和完整 `data`。第三页区域 1 的 V26 记录中，`tool_materials` 约 9.6 万字符，工作 JSON 约 2.9 万字符。若要缩小检查点，可按工具保留恢复和来源校验必需的元数据，其余通过原 `result_ref` 读取。调整时应覆盖中断重放、证据读取和兜底授权。

## 0.2.4 调用与审查一致性

准备结果新增skill_call模板：保留其target_ref和inputs.file_id，再填mode/预算。目标错绑在任何业务工具/模型调用前拒绝，不能生成错位Artifact。通用SkillTool在Schema中披露必填字段或artifact_inputs供值的选择，并在构造执行上下文前校验；错误保持有界Schema错误，不输出整份输入。

每条审查issue给出精确expected_value与可选expected_exists，不能以重复“核对”替代修正；当前值已经满足要求的意见是NO_OP_REVIEW。prior_review_requirements只包含宿主记录的历轮有效审查要求，不包含解析者聊天。无证据反向要求、或pass静默抛弃旧要求会被判为invalid_structure_review，不消耗三次正式额度，但仍计入模型/动作/时间预算。

要推翻确有错误的旧意见，审查者须给出retractions:[{review_round,issue_id,reason,evidence}]，引用相对该轮新增的原始证据；改名或改写同一证据不算。corrected答复须满足精确期望值；争议仍使用disputed及新证据。该机制约束一致性，不保证所有化学判断正确。

GPT请求身份及实际缓存观测见[机制说明](design/model-request-affinity.md)。0.2.4为完整修复冻结版，0.2.3开发期快照保持不变；复测前必须核对磁盘hash、注册hash与实际执行skill_id一致。

0.2.4实际复测已进入回填，但触发85000字符输入门槛，V17保留而没有最终Artifact；失败口头回复可能误报初始化版本，应通过read_json核对权威工作头。0.2.5增加回填上下文按需投影与前端工作阶段读取；历史失败口头回执不改写，跨run接管仍未实现，见[新复测记录](validation/scheme1-route-contract-affinity-retest-2026-12-13.md)。


## 单图多路线与按需回填（0.2.5）

单路线、多路线共用同一状态机：冻结来源→提取全图节点/步骤→全文补证及局部JSON Patch→独立结构审查（0.2.5 时累计最多三轮有效审查）→按目录/index读取已存结构→逐节点、逐成员拼接与回填→格式检查→提交最终Artifact。多个独立分支共享一次全图审查，不要求图连通，也不分别丢弃或串接路线。

回填应维护覆盖所有节点、成员的工作队列，不能只处理第一条路线或首个通式。大材料自动按当前节点投影，保留所有节点ID和步骤端点以及node_work_queue；omitted_pointers表示暂未注入，不表示原始字段缺失。通过read_json(file_id, pointer, offset, limit)读取工作文件的权威片段；历史工具目录卡必须通过read_route_material(file_id, result_ref, pointer, offset, limit)取原结果后再引用，目录卡本身不是证据。当前节点完成后继续处理队列中其余节点，不因投影而省略其他路线。投影不修改文件、审批摘要或历史结果，仍超限明确失败。

前端可读取工作结构预览并显示阶段、批准状态、中断与文件版本；预览仅使用index占位，无最终SMILES或伪造Artifact。最终交付仍通过既有校验和Artifact保存链路，show_route_graph只接受真实最终artifact_id。

图表弹窗的route-result按当前用户/可选会话读取最新Controller绑定工作文件，校验V1冻结来源、头版本/hash、文档layout/原图/代次与session/task身份。若同文件同头存在有效最终Artifact，优先展示最终结果；否则返回working+indexed preview+progress，明确是否已审查与回填中断。无控制记录的历史结果沿用Artifact读取；不回退旧成功结果掩盖新工作。非法结构/过期来源拒绝绘图，跨用户/会话不泄漏。独立Artifact链接仍只读固定最终产物。


2026-12-13：single_route_extract 0.2.7统一结构/完成阶段的not_required成员策略；已编号系列仍须完整展开。相同动作/参数/错误连续三次明确停止。molecule_assemble 2.0.1增加满足单端口价态的通用卤代甲基缩合式规则，支持既有O/S前缀组合。第三页区域1已真实完成11节点及15编号成员回填，V26最终Artifact completed，格式检查通过，尚无第二阶段独立化学审查。[真实运行与最终JSON](validation/scheme1-backfill-completed-2026-12-13.md)。
