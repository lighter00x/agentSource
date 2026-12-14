# 节点内 SMILES 与完整成员输出验收（2026-12-12）

single_route_extract 0.2.0 / Artifact Schema 2.0已接入实际SkillRuntime输出入口。第一阶段仍提交索引route，第二阶段直接交付节点内smiles、通式esmiles，以及groups成员的complete_smiles、assembly_status、assembly_result_ref和assembly_diagnostics。展开记录中的原文指代、位点、取代基和证据均保留，步骤关系不变。

此次通过实际SkillRuntime读取已完成的Figure 2工作文件与不可变拼接报告，显式记录冻结版本迁移，再校验、保存新Artifact。没有再次调用模型或重新拼接；这是对新交付逻辑的真实运行测试，既有25成员的化学拼接过程见[原验收](route-hydration-2026-12-12.md)。

- 产物：`art_01M9MSQ24VRYCES65AZC52K0B6`；运行：`run_01M9MSQ1R7F0YBV01EKRBWZV89`；业务状态completed。
- 5个节点均已内联分子结构；两个通式系列共25成员具有完整SMILES，25/25与真实worker候选及原图核实的控制一致。
- 跨图分子型取代基及变量域可按各自catalog_ref取数，再在原位置输出smiles；内部索引不混用。通式注释单独保留，不能把未完成通式当成完整SMILES。
- 失败/歧义/待补信息成员输出complete_smiles=null并保留诊断；实际报告绑定不合法时，不发布为resolved。Schema要求成功状态与完整SMILES/报告引用一致。
- 原批准route、工作文件内容与版本15保持不变；累计95动作、1次结构审查、3次格式检查均保留，本次模型调用0次。
- 输出格式与运行恢复分离：内部工作JSON继续用索引route/hydration进行Patch和审查；最终Artifact直接带route，消费端无需自行关联hydration。

[最终JSON](figure2-route-and-molecules-2026-12-12.json)可直接查看`route.nodes.<节点>.groups[].complete_smiles`；[运行记录](route-inline-smiles-live-2026-12-12.json)包含完整Artifact payload、冻结版本hash及迁移记录。[原始工作文件](figure2-working-file-v15-2026-12-12.json)用于审计对照。

本次没有重启共享后台服务。验证通过新装配的SkillRuntime执行，已经保存新版Artifact；已有后台进程加载的Skill目录何时更新取决于其重新装配/热更新配置。

验证结果：全量pytest 466 passed、4 skipped（未配置TEST_DATABASE_URL的PostgreSQL集成测试），节点内输出专项13 passed；Ruff format/check、框架124文件及Skill入口2文件严格mypy通过。专项覆盖25成员原位置输出、跨图分子链接、缺失识别、未完成成员、候选来源不匹配、通式伪装完整结构、状态与字段一致性及原工作数据不变。
