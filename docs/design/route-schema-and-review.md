# 流程图自主解析、补证、正式检查与输出 Schema 候选

> 2026-12-12。设计待逐项确认，未新增可激活Skill、Schema执行器或数据库迁移。
> 补充[单路线设计](single-route-skill.md)、[结构准备契约](molecular-structure-preparation.md)、[串行任务与进度设计](document-processing-progress.md)。本文件是字段候选及检查规则的唯一维护入口；以[Figure 2原始草稿](../validation/figure2-structured-draft-2026-12-11.json)的主体表达为基准，其他设计引用这里，不再维护平行字段方案。Schema仍待逐项确认。

## 1. 两阶段职责

第一阶段确定图像所表达的流程与成员事实，输出route；不输出SMILES，不编造原子索引。解析者自主完善后才提交独立内容审查，最多三次有效正式结论。

第二阶段根据审定route取回结构、准备映射、拼接并写入hydration。解析者持续按Skill指导交互、补证及修订；最终只做确定性字段格式检查，不检查字段具体内容。格式检查单独计数，上限待确认，不默认三次，也不能无上限执行。

Schema合规、流程内容通过审查、拼接工具执行成功、化学正确性是不同事实。不能以其中一个替代其他结论。

## 2. 解析者的自主循环

### 2.1 动作契约与控制器

解析者输出严格动作，候选类型为read_source/request_exploration/propose_patch/request_structure_review/request_format_check/report_blocked。每次动作带具体目标及必要参数，不允许输出任意代码执行。控制器校验阶段、白名单、版本、预算后执行，再将真实回执返回原解析者上下文。

自主循环为：

```text
读当前图/标注图及分子参考
  → 建立并保存可校验草稿
  → 自查覆盖、身份、方向、条件、成员与证据
  → 有图内问题：重新看图 → 局部Patch → 自查
  → 有全文缺口：请求探索 → 核对原始证据 → 局部Patch → 自查
  → 自己认为可提交：显式申请本阶段正式检查
```

一次读取、探索返回、Patch成功、拼接工具返回或预校验通过都不会自动触发正式检查。自查/修改不扣正式次数，仍记录调用量、工具量、时间和证据预算，达到预算后保存受阻结果，不能无限循环。

草稿可以包含null、未解决成员及unresolved，使用草稿Schema；最终提交使用对应阶段提交Schema和独立业务门槛。普通Patch提交前后的结构校验是数据保护，不是一次正式审查或正式格式检查。

### 2.2 第一阶段提交门槛

解析者主动申请并声明本轮完成自查：可见节点/箭头覆盖；端点和方向对应；条件忠于原文；编号及组成员完整；没有把候选基团做笛卡尔积；每个补充事实可溯源；影响结论的缺口/冲突已解决或明确阻断。

控制器再检查材料、Schema、引用存在性、源版本和剩余次数。已知关键缺口未解决时拒绝正式派发，返回原因，不扣次数。不能把“自评置信度高”作为唯一提交条件。未报告的条件与尚未查清的条件必须区分。

正式审查读取固定route版本、原图、标注图、分子目录及实际补充图文，检查内容，返回pass或revise。审查者只读，不直接Patch。未通过的问题回到原解析上下文，解析者可多次看图/探索/修订后再主动申请下一次审查。

第三次有效结论仍未通过则needs_review，保存被审最后版本与问题；不进入回填，不在同一任务重置次数。人工明确开启新的复核任务时保留原任务和计数历史。

## 3. 信息探索交接与返回

探索请求至少包含：gap_id、当前阶段、涉及节点/成员/步骤及JSON Pointer、精确问题、已知事实与来源、当前源版本、搜索线索、已尝试操作、完成条件及读取预算。只传必要材料，不转发整段聊天或隐藏推理。

探索者按线索检索正文/图注/表格目录，再读取权威文本或真正图像；有分子时发送同图同版本标注图和参考，缺失时允许经授权工具补检测/识别。目录摘要仅用于定位，不作为最终证据。

返回契约候选：request_id、gap_id、findings[]、evidence_refs[]、conflicts[]、remaining_gaps[]、search_log_ref、completion=answered|partial|not_found|blocked。每条finding绑定其证据及字段目标；“未找到”不等于论文未报告。服务错误与检索无结果分别说明。

解析者读取必要的原始证据后决定采纳、拒绝或继续探索；成员值、证据引用及gap状态在一个Patch批次更新，等待真实保存回执。探索者不获得结果文件writer权限。

首期串行：解析者暂停推进，探索结束后继续；补读另一张图不自动启动其完整解析。相同编号在不同图中不自动等同，跨图引用带图像和目录版本。

第二阶段如发现缺失的是原子映射/操作参数，可在结构准备产物中补齐；若发现已批准成员、位点或步骤事实错误，则停止拼接并返回第一阶段，旧批准失效，第一阶段次数继续累计，已耗尽则转人工复核。

## 4. 两个阶段独立计数

| 行为 | 第一阶段structure_review | 第二阶段format_check |
|---|---|---|
| 自主看图、自查、探索、修改JSON | 不扣 | 不扣 |
| 普通Patch校验、提交门槛拒绝 | 不扣 | 不扣 |
| 拼接工具结果或诊断 | 不扣 | 不扣 |
| 第一阶段有效正式pass/revise报告 | 加1，上限3 | 不变 |
| 第二阶段有效正式pass/invalid格式报告 | 不变 | 加1，上限待确认 |
| 工具/模型异常、审查输出不合法 | 记录attempt及重试预算，不产生有效结论 | 同左 |
| 同一请求重复投递/恢复 | 幂等返回同一记录，不重复扣 | 同左 |

每次正式申请持久化request_id、目标阶段、工作文件version/hash、route_digest、source/证据hash；领取、尝试和有效结论均记录。计数和正式记录一致提交，不允许恢复时清零，也不能通过重新申请无限规避失败重试预算。无效审查输出不是有效revise，须显式失败或有界重试。

第二阶段格式检查只覆盖类型、required、enum、null、数组/对象形状等Schema约束，返回JSON Pointer和错误码。不做图像事实、成员化学结构正确性或来源内容一致性审查；权限、版本匹配及真实工具执行结果仍由控制器保护，不能因“仅格式检查”而关闭这些不变量。

## 5. 结构化输出候选：以Figure 2为基准

保留Figure 2易读的节点/步骤字典、节点内groups数组、substituents、positions、source_row和evidence。不再采用顶层variants、groups成员字典或assignments替代方案。以下是待确认契约，尚未生成可执行Draft 2020-12 Schema；默认固定对象禁止额外字段，变量名称和ID映射容器显式开放。

### 5.1 工作文件分区

| 路径 | 内容 | 写入者 |
|---|---|---|
| identity | schema_version、extraction_id、session_id、task_id；样例sample_id仅用于示例身份 | 宿主冻结 |
| source | 文档、图表、原图/layout、解析代次、分类及source_bundle引用/hash；supplementary_sources记录补充来源 | 宿主版本化管理 |
| molecule_catalog | 目标图的尺寸、blob_ref、目录hash、molecules数组；条目有index/bbox/crop引用/实际状态 | 宿主冻结版本 |
| supplementary_molecule_catalogs | 按catalog_ref保存补充图目录或其不可变引用；仅需要跨图分子时使用 | 宿主版本化管理 |
| route | nodes、steps、catalog_roles、evidence、unresolved | 解析者通过Patch |
| hydration | nodes、members、unresolved；第一阶段草稿可尚未初始化 | 解析者通过Patch |

正式控制记录（当前阶段、预算、两计数/上限、检查报告及批准版本）独立于可写业务JSON保存。Figure 2顶层review仅为样例的“未审查”说明，不赋予解析者写批准记录的权限；draft_notes为示例说明，不要求生产模型生成。

### 5.2 第一阶段字段

| 对象 | 候选字段与类型 |
|---|---|
| nodes[node_id] | kind: concrete/generic/reference_only/unresolved；molecule_index: integer≥0或null；references: string[]；description: string；evidence: string[]；generic节点另有variable_definitions、groups |
| variable_definitions | raw_text: string；domains: 按原变量名保存Value[]；member_mapping_status: not_required/unresolved/partial/resolved_from_target/resolved_from_supplementary_source；evidence: string[]。候选域不等于成员对应 |
| groups[] | variant_id: 稳定string；reference: 原文成员编号string；scaffold: MoleculeLink；positions: 原文位置字典；substituents: 变量名到Value；source_row: 原文列名到string；evidence: string[] |
| MoleculeLink | molecule_index: integer≥0或null；补图引用增加catalog_ref:string，目标图省略时固定指向本文件molecule_catalog。不能仅用跨图裸index |
| Value联合类型 | kind=text时text:string；kind=molecule时molecule_index与可选catalog_ref；kind=unresolved时reason:string。不允许用空字符串伪装未知 |
| positions | 原位置标签到原文string，例如CHO="4"、XCHYZ="2′"、X="3′"；未报告为空对象。未知关键位置另记unresolved，不用空对象伪装已经解决 |
| source_row | 实际查阅表格的原列名及单元格文字；无来源表格为空对象，不编造行 |
| steps[step_id] | reactants/products: node_id[]；label: string或null；display_order: integer≥0；relation_kind: reaction/optimization/unspecified；conditions_status: reported/not_reported/unreadable；conditions: Condition[]；evidence: string[] |
| Condition | label: string或null；text: 原文string；evidence: string[] |
| evidence[evidence_id] | 图像证据沿用kind=image_region、source_image_blob_ref、bbox像素四元组、text:string或null；文本证据用独立分支记录实际来源对象/hash及Pointer/定位，不伪装图像bbox |
| catalog_roles | 目标图沿用以index字符串为键的对象；值含role、node_id或null及可选evidence；role包括route_node/reagent/catalyst/substituent/duplicate/uncertain。补图角色在其目录范围内独立记录 |
| unresolved[] | 稳定issue_id、code、category、targets: JSON Pointer[]、detail、status: open/searching/resolved/blocked、evidence:string[]；node_id/variant_id/step_id按涉及对象填写。沿用样例unresolved容器，不另加同义gaps |

节点ID与molecule_index独立；Figure 2数字相同仅为核对方便。generic节点references保存组统称，groups每项reference保存具体成员编号。样例n1有10项，n2有15项，variable_definitions不能取代这些展开。

保留groups数组及variant_id。Patch前按固定版本查找variant_id对应数组位置，核对该项ID并使用test/CAS；不凭旧数组下标修改，不重排或替换整数组。相同reference可在不同通式出现，不能只靠原文编号作为全局身份。

变量文字仍存substituents；X/Y可以代表外接基团、环内原子或其他角色，角色与操作映射在结构准备层明确，不能仅凭字段名推断。图像基团采用kind=molecule；未获SMILES不妨碍保存其索引。

原文明确1–10可先建立10个成员占位，未知项用kind=unresolved并关联缺口；禁止猜测排列组合。原文未说明条件使用not_reported，读不清用unreadable；方向不明或可逆的表达见扩展候选，未知方向阻断定稿，不能默认随显示顺序连边。

### 5.3 基准实例与可选扩展

完整基准是[Figure 2草稿](../validation/figure2-structured-draft-2026-12-11.json)，本次不改动其图像来源、25个成员、位置和原始行记录。下面仅摘录n1第一个成员；其余成员仍在原文件：

```json
{
  "variant_id": "v1_1",
  "reference": "1",
  "scaffold": {
    "molecule_index": 1
  },
  "positions": {
    "CHO": "4",
    "XCHYZ": "4′"
  },
  "substituents": {
    "X": {
      "kind": "text",
      "text": "O"
    },
    "Y": {
      "kind": "text",
      "text": "H"
    },
    "Z": {
      "kind": "text",
      "text": "F"
    }
  },
  "source_row": {
    "compd": "1",
    "CHO position": "4",
    "XCHYZ position": "4′",
    "X": "O",
    "Y, Z": "H, F"
  },
  "evidence": [
    "ev_family_1_10",
    "ev_table1_member_mapping"
  ]
}
```

为适配其他图像，以下是待确认的增量字段，不强制Figure 2补造未知值：

- 节点sites、numbering_schemes、special_features：记录变量角色、可见连接端口/锚点、编号规则及特殊标记，详细机器atom-map仍放第二阶段准备产物。
- 变量/位置的逐字段证据：可增设field_evidence，以相对JSON Pointer映射evidence ID数组，不改写substituents/positions为另一套值容器。
- 可逆/方向不明：步骤可增设direction=forward/reversible/unknown；现有样例未提供时按已核实箭头解释，不靠省略字段猜图。
- 跨图分子catalog_ref、补图目录、文本证据分支及unresolved细项是通用化候选，需逐项确定具体必填规则。

正式Schema仍需分别定义草稿与提交要求，验证证据引用/节点引用属于业务预校验，不只检查JSON形状。不能因为Figure 2当前unresolved为空，就假设所有图片信息完整。

### 5.4 第二阶段hydration字段

| 对象 | 候选字段与类型 |
|---|---|
| nodes[node_id] | status、source_molecule（MoleculeLink）、raw_structure、normalized_structure、preparation_ref、diagnostics、evidence |
| members[variant_id] | node_id、reference、status、source_route_pointer、source_route_sha256、preparation_ref、assembly_result_ref、candidates、diagnostics、evidence |
| status | pending/resolved/ambiguous/needs_input/unsupported/failed；resolved是实际工具执行状态，不等于内容已审查正确 |
| Structure | format: smiles/esmiles；value:string；没有结果为null；原始值与规范化值分开 |
| Candidate | candidate_id、structure:Structure、operation_trace_ref:string或null；多候选不得任意当作唯一答案 |
| Diagnostic | code、message:string；target_pointer:string或null |
| preparation_ref | 带来源和版本/hash的结构准备产物，存atom-map、位点/位置映射及操作计划 |
| assembly_result_ref | 真实拼接产物与hash引用，不虚构工具已执行 |
| unresolved | 沿用第一阶段缺口结构，记录回填/映射/能力不足；如需改变route事实则退回第一阶段 |

这只是图表回填包装，不改现有molecule_assemble 2.0协议。确定性工具仍报告实际执行诊断；最后格式检查不判断SMILES是否对应图像。格式通过仍可能partial，宿主依真实结果和执行模式确定交付状态。

## 6. 待逐项确认清单

1. 保留Figure 2主体：节点内groups数组及variant_id、scaffold、substituents、positions、source_row、evidence；不引入平行assignments/顶层variants。
2. 跨图catalog_ref、补图目录与unresolved细项的扩展方式。
3. sites、编号规则、端口、特殊标记与逐字段证据的必要性/必填边界，优先保留简单图的可读性。
4. 步骤方向和条件状态、草稿与提交的必填要求。
5. hydration结果包装、工具来源和格式合规/内容未审查的显示措辞。
6. 第二阶段正式格式检查上限及总体预算具体值，仍待确定。

实施测试需覆盖：多次Patch不触发审查；探索后继续自主修订；正式申请才计数；无效申请不扣；异常有界重试；两计数独立；恢复不清零；第二阶段只报格式错误；route变化使批准失效；格式合法但部分成员未完成不得报全成功；groups数组Patch按variant_id定位防止错位。
