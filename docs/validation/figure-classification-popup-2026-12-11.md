# 图表详情分类展示验收（2026-12-11）

真实Chromium从本机前端预览进入既有论文会话，打开右侧文档，逐一点击17个有效合并图表。全部类别与已持久化结果一致；2项复核标记正确，分类依据可展开。刷新后重新打开图表仍可读取分类。

- 后端按block_ref读取区域最新作业（包括单图分类），详情带job_id/block_ref核对当前性；前端另匹配layout、区域与原图blob版本。
- 浏览器响应桩验证：未分类、分类失败、uncertain、过期layout和网络错误，均显示对应提示。桩仅在浏览器内生效，未改数据库。
- 延迟响应下快速切图后仍显示新图类别；请求期间关闭弹窗不再更新界面；无浏览器运行异常。
- 分类操作均为GET；本次未发起模型调用或修改原论文/分类结果。
- 截图与完整浏览器报告：`/tmp/figure-classification-ui-zkqczlvt/`，包括`multi-route.png`、`needs-review.png`、`after-fast-switch.png`及`report.json`。
- 自动检查覆盖区域/图像/layout/job错配与重复拒绝、Other与uncertain标签；API测试覆盖区域过滤、单图结果覆盖、旧上下文拒绝及参数校验。

界面没有新增分类启动、重跑或人工修改操作。完整执行结果见根CHANGELOG。


前端build/test:layout与后端ruff/mypy通过；完整pytest 388 passed、3 skipped；独立临时PG集成5 passed。8000后端重载、现有5174前端直接点击第3页区域1显示“多路线合成图（2）”，无运行异常；临时验收服务已关闭。
