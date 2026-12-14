# show_route_graph 与实际前端修复验收（2026-12-13）

## 已实现

- show_route_graph经ToolRegistry注册，严格输入仅artifact_id，返回固定产物URL、renderer、Schema版本、payload hash、工作版本和数量摘要；refs只含真实已读取Artifact。用户、文档scope和会话身份来自ToolContext。
- 宿主为普通assistant、文档doc_qa和route_extractor开放展示指导与工具；Skill产物先保存，再由调用者Agent请求展示。通用Runtime及DEFAULT_AGENTS不加入业务工具分支。
- 前端独立页`/graphs/routes/:artifactId`与图表详情共用最终JSON图组件，通过`GET /api/v1/route-graphs/{artifact_id}`读取精确产物。已保存历史版本明确标注，不自动换成最近结果。

## Figure 2不显示的实际原因与修复

检查用户实际服务：8000健康检查正常，但`/documents/{id}/route-result`为404，5174代理同样404。该进程仍是未加载新增路由的旧后台，图表数据本身没有丢失。

只读确认活动会话0、待执行/运行分类0，并核对进程cwd属于本仓库后，保留原进程环境优雅重载8000后台；没有操作其他仓库的5173/18000服务。重载后实际5174代理的Figure 2结果和按Artifact读取接口均ready。

重载前后对原Artifact payload、原文档parse_result、molecular_result、工作文件头版本/hash整体计算SHA-256，一致为：

```text
f5e9ec68f9497c408d2a1e5d85e01bb8ce127c53c662d551c1c9748112fce17c
```

真实ToolRegistry只读调用现有`art_01M9MSQ24VRYCES65AZC52K0B6`，返回`/graphs/routes/art_01M9MSQ24VRYCES65AZC52K0B6`，节点5、步骤4、成员25；没有调用模型、重新解析或拼接。真实工具回执保存在`/tmp/show-route-graph-live-2026-12-13.json`。

## 实际5174浏览器

独立Chromium直接访问用户现有5174前端，没有用临时前后端替代：

- 工具返回链接正常打开独立节点图，5节点/4步骤；首次从独立页进入再返回会话，路由和侧边栏加载正常。
- 原文献会话打开查看器，点击第3页区域0（Figure 2），弹窗实际显示节点图；“单独打开节点图”与工具URL一致。
- 展开后通式16-27/45-47显示15成员，46号位置3′与实际JSON一致；再次GET的完整Artifact结果与操作前逐值相同。
- 不存在Artifact显示明确错误，无其他图兜底。独立三节点/一可逆分支步骤的浏览器响应样例正常渲染，3条连接与70 °C条件由样例JSON决定。该响应仅用于浏览器测试，未写入后台。
- 无未处理JavaScript运行异常。截图：`/tmp/show-route-graph-standalone-2026-12-13.png`、`/tmp/show-route-graph-figure2-live-2026-12-13.png`、`/tmp/show-route-graph-independent-fixture-2026-12-13.png`。

## 自动验证

- 23项API/工具/Agent专项通过：固定产物不跳版本、历史读取与伪造版本拒绝、参数/白名单/用户/文档/会话隔离、异常及真实refs、普通助手/doc_qa假模型HTTP返回实际工具链接，以及不同节点ID的独立分支图。假模型只用于决策，结果取真实测试数据库。
- 完整pytest：491 passed、4 skipped，跳过为未配置TEST_DATABASE_URL的PostgreSQL模块。实际8000接口另已通过现有PostgreSQL读取；无表结构/锁语义变更，未新增迁移。
- Ruff format/check、严格mypy通过；前端build、test:layout及test:route通过。前端新增独立节点ID/拓扑、产物URL和非法ID契约。

## 版本边界

仅支持完成的single_route_extraction 2.0 inline_smiles；其他Schema需显式适配，不根据图号或成员数判断。用户指定历史产物仍要求基础图像/layout/解析代次有效，不能将过期来源当当前事实。默认图表发现继续遵守最新非成功不回退旧成功的规则。

实际开发后台保持运行供用户使用；只关闭本次独立浏览器。解析启动按钮、事实编辑、自动派发、统一进度和跨设备布局同步仍未实现。
