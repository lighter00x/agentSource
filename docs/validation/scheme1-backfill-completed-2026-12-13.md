# 第三页区域1：Agent真实回填完成

最终业务状态与Artifact均为`completed`。实际5174前端弹窗和独立页面均读取最终产物，不再显示结构预览。化学内容未经过第二阶段独立审查，格式通过不表示化学正确。

## 最终结果

- 文档：`doc_01M8M2TGJ1X4X646XFBZ7QKQPA`；第三页区域1：`blk:2:1`。
- 产物：`art_01M9QTWR0TWCPAQJYRB25BQ4YZ`，Schema 2.0 / inline_smiles。
- 工作文件：`jfile_01M9QM7ZFAWZ36HA4EKN2QZYE5` V26，hash `2481b84bea2a714c7d3d3a25695f36db8ac09a6843add80cc38aee8cb38ca5f5`。
- 11节点、5步骤、15个编号成员；11节点原始结构均匹配冻结目录SMILES/eSMILES，15成员均resolved且完整SMILES来自真实拼接报告。
- 累计1轮内容审查、2轮格式检查，最终格式无错误。两个未编号的通式起始物保留原文变量域和not_required策略，不伪造编号或另造成员。

[最终JSON](scheme1-route-final-2026-12-13.json) · [完整工作/报告/运行证据](scheme1-backfill-completed-2026-12-13.json) · [前端及工具验收](scheme1-backfill-final-display-2026-12-13.json)

## 真实执行与修复

1. 原V17冻结在0.2.4。未直接换版本执行旧检查点；在同一session创建新task，通过prepare_route_extraction核对新旧来源及完整分子目录相同，再经ToolRegistry/JSON Patch复制原索引route，未复制审批或回填状态。0.2.5重新进行全图内容审查，一次通过。
2. 首次实际执行保存到V25：11节点及14/15成员成功，最后n3-v8因OCHF2缩合式返回UNSUPPORTED_DEFINITION，业务needs_review。中途有多次缺request调用，Agent随后自行修正并推进；首次运行保留原始失败和真实报告，没有冒充成功。
3. molecule_assemble 2.0.1增加通用单端口卤代甲基规则：显式H数加F/Cl/Br/I数必须为3，支持混合卤素、Unicode下标和O/S等既有前缀组合。非法价态明确拒绝，不对当前图号或成员编号特殊处理；模型没有手写最终SMILES。
4. 通过已有受信route_execution_state工具做同owner显式人工续跑，CAS核对版本并保留计数、批准摘要和14个成功结果。实际模型重试同一来源计划，得到V26的15/15成功结果及通过的格式检查，但旧完成判定仍将两个not_required通式视作缺成员，业务partial。
5. single_route_extract 0.2.7统一结构与最终完成判定，共用has_required_members策略；编号系列完整展开检查继续保留。增加连续三次相同动作/参数/错误的needs_review停止保护，参数缺request时明确提示request={}或request.adaptation。
6. 0.2.6在旧后端已缓存依赖上回放失败，保留invalid记录，未绕过校验激活。优雅重载宿主后正式冻结0.2.7，hash为`dd7da1949782d76c114be6ffb03240c3b6152ffd70a0ac1dd6bc10ca6c3e4f5d`；拼接包2.0.1为`9969b35e1087`前缀。
7. 人工迁移只针对同owner后续执行：先检查旧新输入/输出Schema、工具及产物声明相同，源route digest与审批一致、父run已结束且无活动Skill子运行，再经受信工具CAS保存迁移记录。未重置动作、审查或格式次数，未改动route、原始结构或成功报告。新Skill再次走正常格式检查及SkillRuntime提交链路，生成最终Artifact。它不代表已经实现通用跨run接管API。

原root答复及已提交任务结果不原地改写；后续Skill运行产生新Artifact，旧needs_review/partial Artifact成为superseded。文档和探索读取最新active最终产物。

## 监控与验证

三次真实Skill执行共57次模型调用；报告usage合计：input_tokens=1906411，output_tokens=29512，cached_tokens=272640。每次执行的usage和观测保存在各自runs行；控制检查点只保留最近一次调用的观测，不将它冒充全程用量。

- 后端全量542 passed、4 skipped（TEST_DATABASE_URL未设置），Ruff format/check及严格mypy通过；0.2.7针对性回归3项通过。
- 前端test:route通过，实际浏览器验证11节点/5步骤、第三页区域1最终图、独立链接、成员8真实完整结构及最终JSON不变，无JS运行异常。
- show_route_graph返回真实Artifact引用；文档route-result与固定Artifact接口均ready，引用及结果一致。
- 原V17工作头未变；原文档解析、分子识别和Figure2原始产物/工作头组合hash仍为`f5e9ec68f9497c408d2a1e5d85e01bb8ce127c53c662d551c1c9748112fce17c`。当前route与从V17复用的批准索引route完全一致。

![实际前端最终成员8详情](scheme1-backfill-final-member8-2026-12-13.png)
