# 合并图表分类真实验收（2026-12-11）

> 早期结果快照：其中第3页区域0的Other判定已纠正。当前结果与复测见[单路线概览修正](figure-classification-route-correction-2026-12-11.md)。

文档：`10_1021_acs_jmedchem_2c00949.pdf`，17页；document_id：`doc_01M8M2TGJ1X4X646XFBZ7QKQPA`。
模型：配置路由的 `gpt-6-luna`，本轮17项均使用该模型，未发生Qwen回退。发送图像与图注已获用户明确授权。

使用当前解析的顶层合并图表17块；未展开原来的子元素，未修改论文、layout或分子识别结果。分类已存开发PostgreSQL，图片继续使用MinIO中的原成图。

## 逐块结果

| 页码 | 区域 | 类别 | 自评置信度 | 需要复核 |
|---|---|---|---|---|
| 1 | 8 | Property_Plot | 0.89 | 是 |
| 2 | 3 | Reported_Structures | 0.99 | 否 |
| 3 | 0 | Other | 0.90 | 是 |
| 3 | 1 | Synthetic_Scheme_Multi | 0.98 | 否 |
| 4 | 0 | SAR_Table | 0.99 | 否 |
| 5 | 0 | Synthetic_Scheme_Multi | 0.98 | 否 |
| 6 | 0 | Synthetic_Scheme_Multi | 0.98 | 否 |
| 6 | 1 | SAR_Table | 0.99 | 否 |
| 7 | 0 | Synthetic_Scheme_Multi | 0.97 | 否 |
| 8 | 0 | Other | 0.99 | 否 |
| 8 | 1 | Other | 0.98 | 否 |
| 9 | 0 | Synthetic_Scheme_Single | 0.98 | 否 |
| 9 | 1 | Molecular_Docking | 0.99 | 否 |
| 10 | 4 | Other | 0.99 | 否 |
| 10 | 6 | Other | 0.99 | 否 |
| 11 | 0 | Other | 0.99 | 否 |
| 11 | 4 | Other | 0.99 | 否 |

复核项：第1页区域8为图形摘要（结构、受体示意和药效柱状图混合）；第3页区域0为设计演进示意，保留箭头语境歧义。它们不进入自动Skill路由。

本论文只有上述类别，未覆盖PROTAC、代谢、药效团等全部类别。这里是目视核对和联调样本，不是独立盲测准确率报告。

## 调整与复测

首轮全部17项运行成功，但Scheme 1（第3页区域1）被归为Single，同骨架和编号连续掩盖了多条独立反应链；一个SAR表的解释性骨架图被多余标为混合。补强通用边界说明后重新分类，Scheme 1改为Multi，SAR表的多余混合标记消除。两轮及缓存作业均保留在数据库。

## 持久化与复用

- 最终模型作业：`fjob_01M9GF217R6N4MRG7VGVP88GWV`，17 succeeded，0 failed。
- 最终策略hash：`7edd6a223095dd00f69da9a3e61f82b151d2f77f23ed36ae9800108383850f19`。
- 新建复用作业：`fjob_01M9GF4FDJQS8N943KZP97DRJ8`，17/17 cached，classification_id与原结果相同，没有新增模型调用。
- 完整有界输出、来源、分类ID/hash和usage见[JSON记录](figure-classification-2026-12-11.json)；数据库为权威结果，报告为验收快照。
- 最终模型输入token合计 43879，输出token合计 3569；未按价格估算费用。

## 验证范围

自动测试涵盖Tool/API/假模型AgentRunner、严格Schema、合并父块与独立表格、版本失效、缓存、事务回滚、取消、过期租约及恢复。独立临时PostgreSQL双进程验证幂等创建、竞争领取和重启读取。实际执行数量见根CHANGELOG。

本次后端验收未包含前端；后续弹窗展示验收见[前端记录](figure-classification-popup-2026-12-11.md)。提取Skill和自动类别路由仍未实现。


实际HTTP验收：17项全部可读且cached，Multi过滤返回4项，结果详情含当前来源；不存在文档返回404，Agent目录含figure_classifier。开发库已应用0007并重载8000后端，同一分类目录可直接访问；临时18095实例已停止。
