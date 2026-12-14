# 证据绑定审查闭环验收（2026-12-12）

当前实现为 `single_route_extract` 0.1.4。生产代码没有图号、文献ID、成员编号或固定答案分支。真实测试新建独立session/task/file，从空route开始；原Figure 2示例只在提取结束后用于字段差异诊断，未注入模型上下文。

## 实现与验证范围

- 审查问题必须绑定当前JSON Pointer、实际值、问题类型、修正要求和已读取的证据ID。错误指针、观察值、引用等回执保留为invalid_structure_review，不产生有效正式轮次。
- 解析者先自主修改和补证，再address_review_issues逐项记录corrected/disputed/blocked。修正需改变被指出的值；异议需保存新原始来源/区域证据，改名或改说明不算补证。漏答、受阻、恢复旧值时拒绝再次送审。
- 相同route内容不重复正式审查，即使文件版本因序列化变化增加。拒绝时不调用审查模型、不扣次数；无效回执可有界重试，总动作/模型/时间预算仍生效。第二阶段格式次数继续独立。
- 位置与取代基分离，source_row保留原文；保留基团名字内部编号，不猜测或自动改写撇号。新增references/evidence命名空间检查，原文标签与证据key同名时改证据key，不能改原文。
- 这些确定性检查不能证明所有自然语言理由和图像内容都正确；独立内容审查仍有模型误判风险。

## 真实Figure 2重跑

[完整结果与审查记录](single-route-review-loop-retest-live-2026-12-12.json)保存真实工作文件回执、route、模型意见、自主动作、错误及独立后验结果。冻结hash为 `919906dca1b6b2a58a845c3e34f6c6d6d9b79ce430dd9f35f26c75a48bba858a`。

- 19次自主动作，工作文件第7版，第一阶段structure_completed；正式内容审查1次pass，格式检查0次。
- 5节点、4条有向关系；通式成员分别10项与15项，编号无缺失/额外项。
- 对照原图与基准，节点指代及连接一致；25成员的substituents、positions和source_row逐项一致。
- 初始未编号节点references为空，其他节点保留原文1–10、3、16–27/45–47与26/UCM-1306；没有再把证据ID当作化合物编号。
- 原文档解析/分子数据快照和原示例hash均未改变。没有人工改写本次route或强制批准。

| 本次节点 | molecule_index | 原文指代 | 成员数 |
|---|---:|---|---:|
| n0 | 4 | 无编号 | — |
| n1 | 1 | 1–10 | 10 |
| n2 | 3 | 3 | — |
| n3 | 2 | 16–27、45–47 | 15 |
| n4 | 0 | 26、UCM-1306 | — |

节点ID与molecule_index独立；本次n3对应旧示例中n2的通式系列，不能直接按节点名字比较。

| 成员 | substituents.X.text | positions.X | source_row.X |
|---|---|---|---|
| 46 | Cl | 3′ | 3′-Cl |
| 47 | Cl | 2 | 2-Cl |

### 保留的限制

- 四条关系保守输出为Schema允许的unspecified；没有虚构实验反应或条件，conditions_status均为not_reported。未自动把它们改成optimization。
- Table 1/2的证据区域为VLM近似框：ev9底边1055超出原图高度775，ev10底边1030超出原图高度1011。完整原图确实已加载，表格成员值经核对一致；证据框像素边界检查/精确定位尚未增强，没有静默裁剪或改写真实结果。因此验收导出标为passed_with_limits，不能据此声称所有证据坐标都精确。
- 本次仅structure_only，不执行回填或拼接，不代表化学拼接准确性验收。本次正式审查直接通过，逐项处理revise分支由确定性测试覆盖。

## 本轮早期失败记录

[0.1.3真实尝试](single-route-review-loop-live-2026-12-12.json)保留如下事实，未覆盖为最终成功：一份审查的指针与current_value不符，被作为无效回执保存，未扣正式次数；随后正式审查给出pass。但独立后验发现5个节点references误填为证据ID，标记failed_postcheck，不能作为内容验收通过。这一发现促成0.1.4的通用字段隔离门槛与审查提示更新；修正版使用独立新任务，未重置原任务的计数。

更早[首版Figure 2三次未通过记录](single-route-extract-live-2026-12-12.json)继续保留，不更改历史结论或额度。

## 自动验证与服务

- 相关单元测试：31 passed，覆盖逐项答复、重复内容/空补丁、改后恢复、无关修改、错误指针/当前值/证据、补证异议、两个阶段计数、字段位置规范及编号/证据混淆。
- 全量pytest：435 passed、4 skipped。四个PostgreSQL模块因默认未设置TEST_DATABASE_URL跳过；本功能PostgreSQL CAS/跨连接恢复/隔离测试另行运行，1 passed。
- Ruff format/check通过；框架mypy通过（122个源文件），Skill入口严格mypy通过（2个源文件）。包回放、Draft 2020-12 Schema编译及route Schema与Pydantic契约一致性检查通过。
- 后端已重启加载0.1.4。上传自动派发、前端按钮、进度条、通用并发调度与精确证据框增强不在本次实现范围内。
