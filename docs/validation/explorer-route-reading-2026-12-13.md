# 探索 Agent 读取最终图表解析验收（2026-12-13）

## 已实现

`lookup_route_result(block_ref)` 返回当前文档图表的最新解析目录；`inspect_route_result(artifact_id, pointer, offset, limit)` 读取固定最终产物的权威JSON片段。目录卡不作事实依据，省略值继续下钻，分页继续next_offset。探索Agent必选开放，doc_qa补充流程问题交接指引；不改变Runtime或源数据。

具体来源进入kind=route的finding：ref/source_object_id为真实产物ID，source_pointer为本次读取路径，source_payload_sha256为完整权威payload的规范化hash。三个来源字段缺失会导致结构化校验失败。探索缓存按run/user/session/文档/任务隔离；带显式协作session的探索交接因尚未支持独立子task而明确拒绝，普通文档对话正常。机器解析与chemical_content_reviewed状态区分保留。

## 真实数据只读验证

经ToolRegistry读取已保存Figure 2，不调用模型、识别或提取Skill：

- document：`doc_01M8M2TGJ1X4X646XFBZ7QKQPA`，block：`blk:2:0`。
- artifact：`art_01M9MSQ24VRYCES65AZC52K0B6`，发现5节点、4步骤、25成员。
- 读取：`/route/nodes/n1/groups/0`，reference=1，完整SMILES取自已保存JSON。
- 完整payload hash：`f4b25ef7d34403e32b42f1c374cbb18938fb315f1d1767449b043f42c706babf`。
- chemical_content_reviewed=false，未声称独立化学审查通过。

确认8000后台无活动会话与待执行分类后，保留原环境优雅重载；健康检查、5174前端代理、原固定产物接口正常，GET /agents确认explorer使用新定义。Artifact、原文解析、分子识别数据和工作头的合并hash重载前后均为 `f5e9ec68f9497c408d2a1e5d85e01bb8ce127c53c662d551c1c9748112fce17c`。未重跑真实模型问答；自动测试通过假模型验证实际嵌套explore_document→explorer Runtime→两次读取→findings回填链路。

## 自动验证

- 工具专项：正常发现/读取、保存值完全相同、分页、用户/文档/显式会话隔离、白名单、非法参数/路径、待复核状态、存储异常、真实refs和嵌套Runtime交接。
- 完整pytest：498 passed、4 skipped（未设置TEST_DATABASE_URL的PostgreSQL模块）；最终专项30 passed，包含来源字段缺失约束与显式协作会话拒绝测试；最终代码再次运行完整测试通过。
- Ruff format/check、严格mypy通过；前端build、test:layout、test:route通过。

无数据库Schema变更。真实后台读取不替代PostgreSQL并发集成测试。当前支持已有单路线最终JSON，其他图表仍通过原有分类/图像/原文工具补证，未实现自动重提取或流程事实编辑。
