# 第三页区域1多路线流程图真实测试（2026-12-13）

> 本文保留0.2.2历史实测。0.2.4已实现目标绑定前置校验与跨轮审查一致性机制，后续复测记录另存；旧草稿/产物不改写。

## 目标与原始来源

- 文档：`doc_01M8M2TGJ1X4X646XFBZ7QKQPA`（10.1021/acs.jmedchem.2c00949）。
- 用户位置：第3页、区域1；内部引用：`blk:2:1`。
- 图标题：Scheme 1. Synthesis of Compounds 1–10；三组版面路线，含多反应物和a/b/c条件选项。
- 原图：`8f98b86374c0b721d3e73a9b53982f65d3189d99335ac6dd89c6ccbe7ebf7f2d`。
- 分类：`fcls_01M9HKHYS7XQWJZMMT3DYY1914`，Synthetic_Scheme_Multi，classified，review_required=false，当前来源有效。未改写分类。
- 已保存11个分子检测/识别条目，index=0…10，作为冻结目录来源。

## 原版本真实运行

通过8000后台POST /agents/route_extractor/runs运行：

- run：`run_01M9Q7PHXKM2QJBQA2G7HVKBFX`。
- session：`sess_01M9Q7PHSFW9E4TJ0Z2CF53QYD`。
- task：`task_01M9Q7PHX4W28AAFQ245KK3WT6`。
- 真实顺序：list_figure_classifications → inspect_figure_classification → prepare_route_extraction。
- 准备工具返回CLASSIFICATION_NOT_ELIGIBLE，未创建工作文件、未进入Skill；Agent如实说明未完成。HTTP 200/Agent answered只表示回答有效，不表示图解析成功。
- 耗时17.3秒，主Agent使用5次模型调用、3次工具调用。

## 入口修正与回归

准备工具和Skill内部来源校验原先硬性只接受单路线；两处均开放Synthetic_Scheme_Single/Synthetic_Scheme_Multi。通用nodes/steps本已允许分支及不连通子图，未变更Schema或为目标图添加特殊逻辑。解析及独立审查指导要求覆盖全部独立路线、共享节点和b or c等原文选项。

Skill冻结发布0.2.2，沿用既有Skill/Artifact名称，历史冻结0.2.1不修改。新增多路线确定性回放、准备接受/拒绝测试和独立子图执行测试。46项专项通过，完整pytest 501 passed、4 skipped（未配置TEST_DATABASE_URL）；Ruff格式/静态及严格mypy通过。

## 完整运行（已结束：needs_review）

- run：`run_01M9Q7V6FSBGVQ1CYFRRESGAEC`。
- session：`sess_01M9Q7V6CG4GC758GZXWQ50Q7B`。
- task：`task_01M9Q7V6FCF38DKMZCTAM6BJ2R`。
- 工作文件：`jfile_01M9Q7VG4XKY95TCF3PF91PJX7`。
- 冻结Skill：`single_route_extract@0.2.2#9968f18ff56d`。
- 请求with_hydration、format_check_limit=3、max_actions=100；结构审查总上限仍为3次。
- Agent初次Skill调用遗漏inputs.file_id，被Schema拒绝，未进行内部模型调用；Agent自行修正参数后进入实际Skill。
- 通过独立监控进程每15秒读取持久化状态，保存版本、节点/步骤/成员计数、审查/格式计数、反馈及终态。监控不向解析者注入人工答案或修改工作JSON。

### 最终状态与保存结果

主Agent耗时1231.323秒（约20分31秒），8次主模型调用、6次主工具调用；Skill实际19次模型调用（16次动作、3次独立审查）。SkillRuntime completed表示执行与持久化完成，业务质量与Artifact均为needs_review；不是内容通过。格式检查0次，未进入分子回填。

- Skill run：`run_01M9Q7VPYZ9BQ3GXWPYW50QX6H`。
- Artifact：`art_01M9Q909F3FZKCBDF81Y75SSDQ`，状态needs_review。
- 工作文件最终V7，hash：`971595215bcb8a5fa14b1ae3d487a0431a6f01f8cc2705a628272fe78e51fed9`。
- 初稿覆盖11节点、5步骤、3个不连通子图；17个成员包括化合物1–15及两个A取值。a/b/c脚注按原文保留，b or c保存为选项标签与两组条件。
- 递归检查内部route未出现smiles/esmiles/smi/esmi/complete_smiles字段；分子仍以保存的index占位。
- [V7真实工作JSON、产物与完整执行状态](scheme1-multi-route-working-v7-2026-12-13.json)已导出供复核，未手工修正或增加第四次审查。

### 观察到的调用与补丁错误

1. 原版本分类白名单拒绝多路线，已通过0.2.2修复。
2. Agent初次Skill调用inputs未传file_id，且target_ref错误地使用blk:2:1。输入Schema拒绝，内部模型调用数0。重试补上inputs.file_id，但target_ref仍为blk:2:1。
3. groups.reference填null使整批补丁被Schema拒绝；下一次试图修改未提交的子路径，再被拒绝。Agent随后重建有效成员，V3保存17个成员。
4. 多次整体替换references数组违反局部编辑规则被拒绝；一次局部编辑漏掉编号11，Agent再通过数组子项补齐。错误补丁没有改动权威文件，版本只在有效提交时推进。

### 三轮独立审查未能收敛

- 第一轮：要求n2.references补入未编号中间体名称，同时保留11–13。
- 第二轮：current_value已经是`4′-hydroxy[1,1′-biphenyl]-4-carbaldehyde`，仍以“名称不符”要求核对同一名称；报告提出的目标文本与当前值相同。解析者新增原图区域证据并按disputed答复，未篡改正确文本。
- 第三轮：转而要求从references移除该名称，仅保留11–13；与第一轮要求相反。总次数达到3，控制器保存最后一版并停止为needs_review，未进行回填。

这些报告满足当前结构化回执契约，但语义上存在不一致，说明“回执格式可校验”还不足以保证审查意见稳定。当前测试没有绕过次数限制或将争议标为通过。

### 展示读取返回NOT_FOUND的准确原因

Artifact确实存在，但持久化的target_ref是`blk:2:1`，payload.file_id则是`jfile_01M9Q7VG4XKY95TCF3PF91PJX7`。最终读取器通过Artifact.target_ref关联JsonFileRow，错误目标无法关联，故show_route_graph返回NOT_FOUND。不是没有保存JSON。

这暴露出Agent调用错误及Skill目标/输入文件一致性缺少前置校验的问题；当前未修复该约束，也未手动改写Artifact来隐藏问题。即使绑定正确，该产物仍应返回needs_review而不是ready，不能显示为已完成最终图。

### 性能与服务诊断

首个工作补丁在启动后约974秒写入V2；其后动作多数在数十秒内推进。等待期间同一上游连接持续收流，120秒传输配置没有形成整次调用的截止时间；没有将等待误报为模型调用失败。具体首轮慢因尚未证实，不归因于网络或模型离线。

同模型、同图的小型JSON诊断请求在25秒整体截止时间内完成，耗时6.32秒，模型gpt-6-luna，2115输入/12输出token、1张图。只能证明基础带图结构化链路正常，不能证明复杂请求的性能或全部业务结果正确。

### 额外人工核对的待复核项

保存目录中index8位于中间路线，index10位于下方路线；草稿n4/n9的行归属与这两个index发生互换。二者识别为同种硼酸，化学文本相同，但图内位置追溯仍需核对。另n1绑定的index4图上含A变量，而草稿将n1标为concrete、未记录该A变量；三轮报告均未指出此项。以上仅记录为复核项，没有向解析Agent注入人工答案或改动草稿。

### 数据保护与当前边界

原文parse_result、molecular_result、原Figure2 Artifact及工作头的合并hash运行前后均为`f5e9ec68f9497c408d2a1e5d85e01bb8ce127c53c662d551c1c9748112fce17c`，未覆盖既有数据。新增测试会话、任务、工作历史与needs_review产物保留。后台8000继续运行，监控进程在主Agent结束后自动退出。

本次证明多路线可以进入统一提取/JSON Patch/独立审查链路并表达三组子图，未证明完整回填、最终图展示或化学正确性已通过。后续重点是目标引用与文件ID一致性前置校验、跨轮审查意见一致性、Patch错误反馈/调用指导以及单次模型调用整体时限。

