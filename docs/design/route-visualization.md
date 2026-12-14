# Agent 流程可视化能力与产物版本绑定

> 2026-12-14：[分子推理备注](route-extraction-workflow-and-vlm-fallback.md)已接入Schema2.1读取及只读节点/成员显示。needs_review推理产物可查看保存结果，明确待复核；show_route_graph仍拒绝将其作为最终完成产物展示。未增加人工复核按钮。

> 2026-12-13。已实现 `show_route_graph`、固定产物读取和独立页面；不代表自动解析派发或事实编辑已经实现。
> 配套：[解析总体设计](single-route-skill.md)、[Schema/检查协议](route-schema-and-review.md)、[使用指南](../route-extraction-guide.md)。

## 1. 职责边界

解析Agent/Skill负责获得事实、补证、审查及保存最终JSON。宿主在SkillRuntime提交Artifact成功后取得artifact_id，调用者Agent再请求展示。展示工具和前端不重新识别图像、不生成SMILES、不推断缺失步骤，也不让模型生成网页代码或重抄完整图数据。

```text
解析Skill → 最终JSON校验并保存Artifact
  → 调用者Agent拿到真实artifact_id
  → show_route_graph(artifact_id)
  → 用户打开工具返回的固定产物链接
  → 按Schema版本校验最终JSON → 通用节点图
```

图表弹窗可按当前文档/区域发现最近结果；Agent入口则明确指定某一个Artifact。两种入口复用结果校验与同一个图组件，不为单篇论文或Figure编号增加分支。

## 2. 工具契约与权限

工具：`show_route_graph`，副作用声明read，经ToolRegistry注册和调用。严格输入仅为：

```json
{"artifact_id": "art_example"}
```

例中ID为占位；真实调用必须来自已保存产物或用户明确提供的ID。工具参数不接受user_id、session_id、doc_id、节点JSON、模型生成的结构或自选renderer。

- user来自ToolContext；绑定文档scope时产物必须属于该文档，绑定session时必须属于该session。未绑定文档/会话的普通助手仍只能读取当前用户有权访问的产物。
- 仅支持`single_route_extraction`、Schema 2.0/2.1、inline_smiles、业务及Artifact均完成的交付。缺失、越权、仅结构完成、待复核、过期或不支持版本显式失败，无成功引用和虚构链接。
- 成功返回artifact_id、url、renderer=`route_graph_v1`、schema_version、完整payload的规范化SHA-256、来源、工作版本/hash及节点/步骤/成员数量；不把完整JSON塞回模型上下文。
- url为`/graphs/routes/{artifact_id}`；refs仅包含已实际读取的Artifact ID。工具不新建“可视化Artifact”，不伪造一个展示对象ID，也不修改源JSON。

## 3. Agent 与 Skill 接入

宿主Services为普通assistant追加该只读工具和使用指导，为绑定文档的doc_qa开放该scope工具；route_extractor也显式开放它。宿主装配不改变AgentRuntime或通用DEFAULT_AGENTS定义，其他Agent可以由宿主按权限显式声明同一工具。

Agent有真实产物ID且用户要求展示时，调用工具并在答案中返回实际url的Markdown链接，可引用实际artifact_id。已有产物不重复提取。工具失败应说明具体原因，不退回另一个成功产物或自己编造图。

Python解析Skill内部不新增该工具调用：其Artifact必须先由SkillRuntime完成持久化才有可交付ID。由外层调用者Agent在Skill工具返回后调用展示，不递归执行另一Skill，也不绕过Artifact校验。

## 4. 数据读取与版本语义

| 入口 | 选择规则 |
|---|---|
| `GET /documents/{id}/route-result?block_ref=...` | 当前区域最近活跃交付；较新非成功/过期结果不回退旧成功，工作头变化则提示过期 |
| `GET /route-graphs/{artifact_id}` | 精确选择该Artifact，绝不换成最近产物；可以读取已保存且标注为历史的版本 |

两者均在数据库查询中按用户、文件及会话关系核对。基础来源从工作文件V1的不可变快照读取，核对文档、区域、原图、layout及解析代次。指定ID入口再核对Artifact声明的file_version/hash确有对应历史版本；无法仅凭model提供的hash通过。

指定历史产物在文件头推进或产物被supersede后仍绑定原保存版本，返回historical=true并在页面显示“指定历史产物”。若原文档已重解析导致基础图像/layout/代次失效，仍明确返回stale，不把旧来源冒充当前图。默认发现入口与显式历史入口的语义不混用。

当前Schema不支持的产物明确返回unsupported；不存在“尽力猜字段”的静默适配。新Schema通过新版本的确定性适配器和契约测试接入，不根据论文标题、节点名字或化合物编号选择适配规则。

## 5. 通用前端映射

`buildRouteGraph`按字段遍历最终JSON：

| 事实字段 | 展示 |
|---|---|
| `route.nodes` | 分子节点，使用实际ID作内部连接键，references作标签 |
| `node.smiles/esmiles/groups` | 分子、通式和成员详情，失败/缺失结构如实显示 |
| `route.steps` | 每个步骤一个连接点，保留多输入/多输出语义 |
| `reactants/products` | 分别连到步骤连接点，不按数组相邻或节点数字猜关系 |
| `direction` | 正向、可逆、未知虚线；缺省遵循当前Schema的forward默认值 |
| `conditions/conditions_status` | 原文条件及编号；未报告与不可辨认分别显示 |

固定的是协议映射，节点数量、ID、分支、循环、成员数量与条件内容均来自数据。初始布局是展示算法，不是反应事实；拖拽位置以artifact_id和文件hash隔离保存在浏览器，不能回写权威JSON。当前规模上限为500节点/步骤、2000连接及2MiB交付，超限明确失败。

独立页为`/graphs/routes/:artifactId`，经App/RouterView打开；图表详情提供同一入口。切换产物、关闭或迟到响应必须清理旧图，不把其他产物内容串入。无合法结果时显示错误，不显示Figure 2示例或其他成功图作为替代。

## 6. 实现和验收

- 后端：`documents/route_extraction/visualization.py`（工具、宿主Agent增强）、`results.py`（读取与版本核对）、`api/route_results.py`（两个只读入口）。无新表或迁移。
- 前端：`RouteGraphView`、`RouteVisualization`、`RouteGraph`及`lib/routeGraph.ts`，独立入口和图表入口共用组件。
- 自动测试：工具正常/白名单/参数/身份/异常/真实引用、指定ID不跳版本、历史版本及伪造版本拒绝、假模型Agent HTTP返回真实展示链接、独立三节点分支与不同ID、循环与方向/条件。
- 真实修复：旧8000进程未加载新路由，导致5174点击Figure 2得到404。确认无活跃会话/分类任务后保留环境优雅重载；实际5174浏览器已验证图表及工具链接，原解析/分子/产物/工作版本数据hash不变。

实际记录见[展示工具与现有前端验收](../validation/show-route-graph-2026-12-13.md)。后续解析启动按钮、批量自动路由、跨设备布局和事实编辑分别设计，不以本次只读展示能力代替。


## 单图多路线与按需回填（0.2.5）

单路线、多路线共用同一状态机：冻结来源→提取全图节点/步骤→全文补证及局部JSON Patch→独立结构审查（累计最多三轮有效审查）→按目录/index读取已存结构→逐节点、逐成员拼接与回填→格式检查→提交最终Artifact。多个独立分支共享一次全图审查，不要求图连通，也不分别丢弃或串接路线。

回填应维护覆盖所有节点、成员的工作队列，不能只处理第一条路线或首个通式。大材料自动按当前节点投影，保留所有节点ID和步骤端点以及node_work_queue；omitted_pointers表示暂未注入，不表示原始字段缺失。通过read_json(file_id, pointer, offset, limit)读取工作文件的权威片段；历史工具目录卡必须通过read_route_material(file_id, result_ref, pointer, offset, limit)取原结果后再引用，目录卡本身不是证据。当前节点完成后继续处理队列中其余节点，不因投影而省略其他路线。投影不修改文件、审批摘要或历史结果，仍超限明确失败。

前端可读取工作结构预览并显示阶段、批准状态、中断与文件版本；预览仅使用index占位，无最终SMILES或伪造Artifact。最终交付仍通过既有校验和Artifact保存链路，show_route_graph只接受真实最终artifact_id。

图表弹窗的route-result按当前用户/可选会话读取最新Controller绑定工作文件，校验V1冻结来源、头版本/hash、文档layout/原图/代次与session/task身份。若同文件同头存在有效最终Artifact，优先展示最终结果；否则返回working+indexed preview+progress，明确是否已审查与回填中断。无控制记录的历史结果沿用Artifact读取；不回退旧成功结果掩盖新工作。非法结构/过期来源拒绝绘图，跨用户/会话不泄漏。独立Artifact链接仍只读固定最终产物。
