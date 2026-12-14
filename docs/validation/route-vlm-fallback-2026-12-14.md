# 流程图 VLM 最后兜底：0.3.1 实施记录

2026-12-14。本次实现代码、契约、前端和确定性验收；没有运行真实外部 VLM、重跑论文、激活共享服务新版本或改写已有论文/分子/Artifact。

## 实现

- 常规回填先处理全图。控制器拒绝pending、未记录的失败、没有真实常规报告的其他残留分子、调用计划错误，以及失败之前的旧补证；需要同文件/节点/骨架的真实最新失败报告及其后实际加载/检索材料。
- begin_assembly_fallback显式授权；infer_assembly只执行授权目标。节点必须有可追溯原始骨架；通式按成员处理，模型不能改已批准的定义键/位置或伪造目录结构。
- 允许模型以片段引用提出知识假设，但仍执行真实assemble_route_molecules。必须得到对应目标、同源骨架、唯一具体且graph_validated的实际候选，不能手写complete_smiles或将ambiguous改成成功。
- 采用结果与assembly_note三字段（issue/reason/evidence_refs）经JSON Patch原子保存到hydration，再由宿主投影到最终节点/成员。原route只读；无直接证据明确标注。
- 推理计划/真实报告先保存控制状态。模拟中断发生在结果Patch前，续跑按request_id/版本/hash幂等恢复，成功worker总计仍为正常失败一次加推理成功一次，不重复执行。
- 只要采用推理备注，格式检查成功后业务和Artifact仍needs_review。2.1读取允许待复核图，不把它标ready；show_route_graph继续拒绝作为最终完成产物展示。
- 业务位于fallback.py、presentation_v21.py和Skill控制器，未给通用Runtime增加化学分支。旧Action/Hydrated/2.0导出保留，未新增SQL表或迁移。

## 入口与兼容

源码single_route_extract 0.3.1，hash `14de7b49dd7f22529bb41d24067a8395bea2099bf80e5c41401a48c449a0c30d`，输出Schema2.1；molecule_assemble保持2.0.1。新包auto_activate=false，注册回放通过后为staged，旧冻结0.2.7和旧2.0产物不修改。

通过只读GET检查共享服务：当前active仍为0.2.7，候选0.3.1为staged，blocked/blocked_multi/fallback-too-early三项注册回放通过。原子交换源码目录避免watcher读取半个包，没有调用共享服务的写接口。

宿主启用步骤（本次没有执行）：先在实际宿主进程加载新的代码依赖并确认任务版本安排，再通过现有注册表显式激活并刷新能力目录。不能只在另一个进程改active而不更新API读取依赖。

```python
from pathlib import Path

bundle = await services.skills()
version = await bundle.registry.register(Path("skills/single_route_extract"), scope="system")
if version.status not in {"staged", "active"}:
    raise RuntimeError("新版本没有通过校验与回放")
await bundle.registry.activate(version.id)
await bundle.refresh()
```

继续沿用route_extractor → single_route_extract → ToolRegistry入口；旧任务遇到冻结版本变化仍明确拒绝，未新增自动版本迁移或跨run接管。

## 测试覆盖

确定性模型响应配合实际MolParser/RDKit worker验证：常规UnlistedGroup返回unsupported；实际补证后授权；模型提出带端口片段假设，真实工具产出CCl；节点/成员与原始源绑定、备注和结果原子保存，最终needs_review。该样例验证执行协议，不证明对真实文献的推理准确率。

拒绝路径包括：尚有pending、其他成员没有真实尝试、忽略更新的成功报告、旧/虚构补证、调用计划错误、提前推理、直接Patch备注、普通工具绕过授权、伪造证据、额外备注字段、畸形计划参数、多候选或未通过图校验的候选、带推理备注冒充completed。

旧版读取、2.1待复核读取和正式AgentRunner/SkillRegistry显式激活入口均有自动测试。独立节点备注投影、成员切换隔离及源JSON不变也有检查。

## 前端

临时前端5190代理本次只读响应桩18125，独立浏览器19241；未访问共享业务数据。实际Vue组件显示“VLM知识推理结果待复核”、节点问题/理由、所选成员备注及无直接证据提示；切换到普通成员后不残留备注，无JS运行异常。

![所选成员的推理备注](route-vlm-fallback-member-note-2026-12-14.png)

证据目前按保存ID只读展示，没有生成文献跳转链接、人工确认按钮或独立化学审查功能。最终验证结果另见[机器记录](route-vlm-fallback-2026-12-14.json)。

## 最终验证结果

- `.venv/bin/ruff format --check drugpaper tests skills`、Ruff静态及严格mypy通过（134个源文件）。
- 最终全量pytest：552 passed、4 skipped；跳过的4项为未配置TEST_DATABASE_URL的PostgreSQL集成，SQLite通过不替代PG集成验证。
- 正式AgentRunner入口与兜底/读取相关11项均纳入全量验证并通过；新增策略断言覆盖未尝试成员、畸形参数及报告读取不绕过备注。
- 前端build、test:layout、test:route通过，保留既有chunk体积提示；浏览器备注/状态/成员隔离检查通过。
- 未调用真实外部模型，本次不宣称真实文献的知识推理准确性或独立化学审查通过。

本次开发期0.3.0候选保持原冻结记录；补充“兜底阶段读取报告不得自动导入、已解决授权目标必须有匹配备注采用记录”的保护后，正式源码修订为0.3.1，仍staged。启用应选择当前0.3.1，不能把早期开发候选当作本次最终验证结论。
