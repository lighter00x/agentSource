---
name: single_route_extract
description: 单张单路线或多路线流程图提取、全文补证、审查与结构回填。
---

## 用途与输入

解析已分类的单张单路线或多路线图（Synthetic_Scheme_Single / Synthetic_Scheme_Multi），不负责PDF基础处理或分类。兼容保留single_route_extract名称及产物类型；一个route可包含多组独立路线、分支和共享中间体，须覆盖目标图全部路线，不强制连接不相关的节点。file_id由prepare_route_extraction创建，限分配的文档/session/writer task。

## 工作方式

分子索引占位是阶段边界：回填之前，节点、通式骨架、图像型取代基及图像型变量候选只记录molecule_index；跨图或新目录必须同时保存catalog_ref。node_id是流程节点标识，不等于分子index；仅指代且无检测条目的节点用null并记录缺口，不伪造index或结构。已检测但结构识别失败的分子仍保留真实index，回填缺失结构时明确留空。第一阶段不写SMILES/eSMILES，也不根据图像、名称或历史回答生成具体结构字符串。图中明确的文字基团（如Me、Cl）仍按原文保存，不属于结构回填。

只有进入结构审查通过后的回填阶段，宿主才按冻结来源目录及index确定性读取已经持久化的smi/esmi，复制到内部hydration；解析模型不重新生成、不手抄已有结构，也不改写批准的索引route。通式成员由真实拼接工具使用已存骨架、取代基及有证据的位点计划计算，完整SMILES只能取真实报告中的成功候选。缺失、失败或歧义保留null/状态及诊断，不能由模型补造。最终节点内SMILES由宿主转换交付，内部索引和来源绑定保留。

先自主读图、补证、多次Patch，自查完成才正式送审。逐项address_review_issues记录修正、异议或受阻，补丁不代替答复。同一route不重复送审；异议需新原始证据。第一阶段最多三次有效内容审查，无效回执不扣次数但受总预算限制。

positions保存骨架位点，substituents保存基团，source_row保留原文与撇号；不猜成员组合，跨图索引带来源。第二阶段仅格式检查，必须显式提供format_check_limit。结构通过不代表回填完成，格式通过不保证化学正确。失败与缺口明确保留。

## 输出与详细规则

输出2.0版Artifact及状态回执。structure_only的route保留索引；with_hydration的route在每个节点、scaffold及分子型取代基内部用smiles替代molecule_index/catalog_ref，通式另保留esmiles注释。每个groups成员增加complete_smiles（真实拼接成功后的完整SMILES）、assembly_status及报告引用；未成功时complete_smiles为null并保留诊断。节点ID、原文指代、位点、证据与步骤关系保留。内部工作JSON的route/hydration和审查摘要不改写，便于恢复和追溯；输出展示变更不消耗正式审查次数。

动作和字段见[prompts/parser.md](prompts/parser.md)，独立审查契约见[prompts/review.md](prompts/review.md)。

0.2.4调用约束：target_ref必须与inputs.file_id相同，均来自prepare_route_extraction返回的工作文件ID；图表blk、图像blob和分类ID不能作为Skill目标。入口在任何业务工具/模型调用前拒绝错绑。跨轮审查以精确expected_value形成要求账本，无效无变化意见或无新证据的矛盾意见不消耗三轮正式额度；有效推翻须显式撤回旧意见并提供新原始证据，详见review提示。


## 单图多路线与按需回填（0.2.5）

单路线、多路线共用同一状态机：冻结来源→提取全图节点/步骤→全文补证及局部JSON Patch→独立结构审查（累计最多三轮有效审查）→按目录/index读取已存结构→逐节点、逐成员拼接与回填→格式检查→提交最终Artifact。多个独立分支共享一次全图审查，不要求图连通，也不分别丢弃或串接路线。

回填应维护覆盖所有节点、成员的工作队列，不能只处理第一条路线或首个通式。大材料自动按当前节点投影，保留所有节点ID和步骤端点以及node_work_queue；omitted_pointers表示暂未注入，不表示原始字段缺失。通过read_json(file_id, pointer, offset, limit)读取工作文件的权威片段；历史工具目录卡必须通过read_route_material(file_id, result_ref, pointer, offset, limit)取原结果后再引用，目录卡本身不是证据。当前节点完成后继续处理队列中其余节点，不因投影而省略其他路线。投影不修改文件、审批摘要或历史结果，仍超限明确失败。

前端可读取工作结构预览并显示阶段、批准状态、中断与文件版本；预览仅使用index占位，无最终SMILES或伪造Artifact。最终交付仍通过既有校验和Artifact保存链路，show_route_graph只接受真实最终artifact_id。

0.2.7统一结构与最终完成判定：经结构审查批准且member_mapping_status=not_required的未枚举通式可以保留通式及变量域；编号系列仍须完整展开，不能用not_required逃避已报告的编号成员。连续三次相同动作/参数/错误会显式停止为needs_review，保留工作和错误，不消耗正式内容审查额度。绑定拼接自动成员时必须显式提供request={}；需要位点方案时放在request.adaptation，不能重复发送缺request的调用。

## 0.3.1：有门槛的最后兜底与备注

常规阶段完成全图可确定的拼接，修正调用计划并在真实失败后补证，仍不确定时才能begin_assembly_fallback。控制器依据真实报告及已加载材料授权；infer_assembly仅处理授权目标，方案必须实际调用确定性工具。正常规则成功的结果不生成备注。

采用知识假设后，通过JSON Patch原子保存hydration对应节点/成员的结果及assembly_note（issue/reason/evidence_refs），最终由宿主导出到分子/成员字段。原始目录、批准route只读，模型不能直接补写备注或最终SMILES；无直接证据明确标注，结果一律needs_review，不能因工具执行成功冒充内容核实。中断恢复读取已存报告，不重复执行或丢失备注。

交付Schema2.1与2.0读取兼容；旧冻结版本不修改。此包auto_activate=false，注册回放通过后为staged，须由宿主显式激活，不自动替换运行中的0.2.7。本次不提供人工/独立化学复核的批准接口。

兜底授权后读取旧报告仅供查看，不自动导入结果；恢复只重放带推理计划/备注的实际报告。任何已解决的授权目标都必须有匹配的原子备注/报告采用记录，不能通过读取普通报告绕过待复核标记。
