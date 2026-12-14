# 单路线解析首版验收记录（2026-12-12）

> 以下为首版历史验收。最新0.1.4结果及边界见[审查闭环验收](route-review-loop-2026-12-12.md)，本记录的失败结论与冻结hash不回写。

本次测试新建隔离的协作session/task与JSON工作文件，没有修改原论文的layout、分类、分子目录或原Figure 2草稿。生产实现没有图号、文献ID或成员编号分支。

## 真实模型测试

| 目标 | 结果 | 正式计数 |
|---|---|---|
| Figure 2，第3页区域0 | 5节点、4步骤，逐成员覆盖10+15项；最终needs_review，不进入回填 | 结构审查3次，格式检查0次 |
| 独立单路线图，第9页区域0 | 6节点、5步骤；结构审查通过、原始结构回填与冻结目录逐项一致，业务completed | 结构审查3次，格式检查1次（测试显式上限2） |
| route_extractor HTTP对话 | 只读查询已有工作文件/source，HTTP 200、stop_reason=answered，正确返回文档、区域和版本 | 未重跑解析 |

- [Figure 2真实草稿与审查记录](single-route-extract-live-2026-12-12.json)。不是原示例的复制：没有预填成员答案，解析者自主检索正文、探索及读取其他图表。长任务期间显式记录一次测试版本/预算升级，保留已有JSON、证据、动作及正式次数；升级前正式审查为0，升级后累计3次，没有清零重试。
- Figure 2与旧基准比较，成员编号覆盖一致；46/47将位置前缀混入取代基文字，47还有撇号/编号表达差异，需结合来源人工核对。三次正式审查后保持needs_review，不把它当作自动提取准确率通过。后续提示补充了位置/基团拆分和审查契约说明，不据此改写本次真实输出。
- [独立图两阶段真实结果](single-route-extract-independent-live-2026-12-12.json)。这是独立新任务，不绕过Figure 2的三次限制。审查发现的步骤对应问题由原解析者局部修订；最后原始结构从机器目录确定性回填。格式检查不审查化学内容。
- [真实Agent HTTP对话](route-extractor-dialogue-2026-12-12.json)。对话测试和实际解析分别保存run/task引用；不把只读对话冒充新的一次图像解析。

这些JSON是验收导出，包含真实route/hydration及文件回执，不是工作文件根Schema。工作文件可用对应session中的file_id、固定version读取。运行所用冻结hash见各meta；真实模型测试期间保留历史快照，后续提示修订不冒充已经重跑的同一结果。

## 确定性与数据库验证

- 全量pytest：424 passed，4 skipped。四个PostgreSQL模块默认因TEST_DATABASE_URL未设置跳过；本功能PostgreSQL测试另行显式执行，1 passed，覆盖跨连接CAS、恢复可见性与用户/任务隔离。
- Ruff format/check通过（187个文件），mypy通过（框架122文件、Skill入口2文件）。
- 0008迁移：临时SQLite升级→降级到0007→再升级通过；项目PostgreSQL升级通过。
- 新增20个单元测试：自主多次修改不扣审查次数、探索回到原解析者、三次否决保留版本、双计数、格式不审内容、原始结构只读、事实修订退回第一阶段、按需识别/新目录引用、证据读取隔离、真实拼接worker、提交后中断幂等恢复、网关Schema错误反馈，以及Agent→Registry→SkillRuntime→Artifact→专用任务结果提交。
- 新拼接工具真实执行n1/n2共25成员，全部匹配已有独立预期结构，报告分页不重跑worker。输入采用此前人工核实的操作计划，不能把这个工具回归当作本次Figure 2自动解析结果已经完成拼接。
- 四份核心JSON Schema通过Draft 2020-12编译检查；指南/设计本地链接、JSON示例及git diff --check通过；原Figure 2草稿与HEAD逐字节一致。

## 本次边界

已接入单图显式调用的Agent与Skill闭环；没有开启上传自动详细解析，也没有实现文献批处理串行队列、前端解析按钮或进度条。独立审查是Skill内隔离模型角色，探索复用现有子Runtime，不代表通用Supervisor编排已经完成。跨run占用或冻结版本改变需宿主显式恢复/迁移；没有自动接管接口。自动位点可视化/准备编译器等扩展仍按设计后续实施。

服务最终重启检查：`GET /agents`包含route_extractor，`GET /skills`显示single_route_extract 0.1.2，当前冻结hash为`1240bd4b027c854179d66fd84cd19bf8f009818023bd19255062ed8679afcef5`。真实试跑的历史hash保留在各JSON meta中。
