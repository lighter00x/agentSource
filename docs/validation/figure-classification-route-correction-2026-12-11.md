# 单路线概览误判修正与复测（2026-12-11）

这是当前提示词的复测记录，修正[早期分类记录](figure-classification-2026-12-11.md)中第3页区域0的Other误判。文档仍为`10_1021_acs_jmedchem_2c00949.pdf`，原论文/layout/分子JSON未修改。

## 原因与规则调整

上一版提示词将设计优化/结构演进排除在路线类之外，模型因此把缺少试剂和温度的连续结构演进链归为Other。现按处理任务明确：路线类包含详细反应图和结构优化路线概览，单主干最终指向一个主要目标可判Single；试剂、温度、空心箭头或Figure图题不决定是否属于路线。分类依据如实说明概览，不编造实验步骤。

多条独立反应链仍判Multi；系列编号、通式变量和跨行排布不单独构成Multi。SAR解释骨架不属于独立混合面板；图形摘要的独立受体/分子/统计视图仍需标记混合内容。规则不包含本论文页码、化合物编号或图像hash等特判。

## 独立复测与整批回归

最终提示词对目标图执行3次强制模型调用，全部为Synthetic_Scheme_Single；自评置信度分别为0.98、0.97、0.98。这表示已知样例的重复一致性，不是全类别准确率。

随后对整批17个合并图表完成新策略分类。主类别相对早期结果仅第3页区域0发生Other→Single变化，其他16张保持；4张Multi、既有Single、2张SAR、对接及6张普通Other均未混淆。图形摘要保留需复核，目标路线不再因缺实验条件产生分类歧义。

| 页码 | 区域 | 当前类别 | 需复核 |
|---|---|---|---|
| 1 | 8 | Property_Plot | 是 |
| 2 | 3 | Reported_Structures | 否 |
| 3 | 0 | Synthetic_Scheme_Single | 否 |
| 3 | 1 | Synthetic_Scheme_Multi | 否 |
| 4 | 0 | SAR_Table | 否 |
| 5 | 0 | Synthetic_Scheme_Multi | 否 |
| 6 | 0 | Synthetic_Scheme_Multi | 否 |
| 6 | 1 | SAR_Table | 否 |
| 7 | 0 | Synthetic_Scheme_Multi | 否 |
| 8 | 0 | Other | 否 |
| 8 | 1 | Other | 否 |
| 9 | 0 | Synthetic_Scheme_Single | 否 |
| 9 | 1 | Molecular_Docking | 否 |
| 10 | 4 | Other | 否 |
| 10 | 6 | Other | 否 |
| 11 | 0 | Other | 否 |
| 11 | 4 | Other | 否 |

## 存储、缓存与界面

- 模型作业：`fjob_01M9HKHMAE5WADRAM9BZJ9ZCTE`；17 succeeded、0 failed。
- 当前策略hash：`ed5bc79f23082820fd5979db09c7b76f673ce560a031314881501e1efa83958c`，提示词变化自动使旧策略不命中缓存。
- 当前复用作业：`fjob_01M9HKKKKDZ89RFSA925VQ3NRS`；17/17 cached，无新增模型调用。
- 旧分类记录保留，未直接修改数据库分类字段。完整输出/来源/hash和3次独立调用结果见[JSON快照](figure-classification-route-correction-2026-12-11.json)。
- 现有5174前端真实Chromium点击第3页区域0，显示“单路线合成图（1）”，无运行异常；截图在`/tmp/route-prompt-ui-i5z6s9gv/classification-current.png`。无需重启，重新打开图表或点击刷新分类读取新版本。

## 本轮验证

ruff格式/静态检查、严格mypy、git diff --check通过；完整pytest 388 passed、3 skipped（未设置TEST_DATABASE_URL）。本轮未改变SQL模型或接口。真实VLM使用此前用户已授权的既有端点，最终3次目标复测与全量新增推理均为gpt-6-luna。

这是同一篇论文上的纠错与回归，尚非独立盲测集，不能据此保证其他论文的识别准确率。
