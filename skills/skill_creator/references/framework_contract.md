# 框架运行契约

## 最小可加载包

```text
<name>/
  manifest.yaml
  SKILL.md
  schemas/input.json
  schemas/output.json
  prompts/main.md        # prompt 型
  scripts/main.py        # python 型，二选一
  tests/cases/*.json     # 至少一个实际回放用例
  references/*.md       # 有需要才添加
```

目录名、Manifest.name 与 SKILL.md frontmatter.name 一致，使用 `^[a-z][a-z0-9_]{1,63}$`。版本采用语义版本。相对路径不带最外层包名，不引用包外文件。修改包返回完整文件集合。

## Manifest 是可执行合同

以下是结构例子，字段名和产物类型应按任务设计：

```yaml
name: title_writer
version: 1.0.0
kind: prompt
input_schema: schemas/input.json
output_schema: schemas/output.json
produces: {artifact_type: title_result}
tools: []
model_tasks: {main: default}
prompts: {main: prompts/main.md}
budgets: {max_model_calls: 1, max_wall_time_s: 60, max_tokens: 2048}
disclosure:
  audiences: [chat, agent]
  invocation: tool_call
  triggers: {keywords: [标题, title_writer]}
```

Python 型改为 `kind: python`，加 `entry: scripts/main.py:run`；纯计算用 `model_tasks: {}` 和 `max_model_calls: 0`。`prompts` 可省略；若声明 `prompts.main`，框架渲染后放到 `ctx.extras["skill_prompt"]`，入口须主动使用。

- tools 仅声明实际要调用、且存在于 available_tools 的框架工具。工具参数/返回契约必须来自请求或已有资料，不能仅凭名字猜测。
- model_tasks 的值只能来自 available_model_tasks（默认 default）。每次 ctx.model.chat 都计入预算，task 必须显式声明；零模型调用也要如实设置。
- 单个 Work Unit 返回一个 Artifact；类型必须等于 produces.artifact_type，payload 必须通过输出 Schema。
- 不创建未注册 Tool、不递归调用 Skill、不引入 graph 型。不要把可选依赖缺失包装成空成功。
- 包应自包含，不引用宿主 prompts.includes；静态生成时无法保证外部公共片段存在。
- 默认不生成 scope，交由加载位置决定。enabled/auto_activate 不是行为验证的替代品。

## Schema 与错误边界

输入输出使用 Draft 2020-12 的对象 Schema，写出 `$schema`、`type`、`properties`、`required` 和 `additionalProperties: false`。为字符串、集合、数值添加与业务有关的边界；不是所有文本都要人为限制成同一长度。可空值明确声明，保留 ID 的真实含义和来源。

只使用本地 `$ref`（`#` 或 `#/...`），不引用网络或包外 Schema。示例输入、模型桩和完整期望 payload 应与 Schema 一致。

区分：非法输入、工具不可用、工具执行失败、无结果、无法判断、部分完成。只在业务本来允许时返回 needs_review 等可审查结果，并用明确字段和理由表达；无法交付时抛出带上下文的异常，由 Runtime 记录失败。不要用空字典、空列表或编造的默认值隐藏失败。

## SKILL.md 的两层内容

- YAML frontmatter 必须有 name 与简洁 description；description ≤40 tokens，说明具体能力与触发，不罗列无关能力。
- 固定小节：何时使用、何时不用、输入、输出；可加代价与限制。这些 L1 小节总计 ≤350 tokens。
- 在其后另写编写流程、决策规则、边界示例或资料索引等小节，承载必要的详细说明。不要把全部正文塞进“输入”等 L1 小节导致预算超限。
- 详细内容应帮助另一个 Agent 做决策，不以篇幅或小节数评价质量。参考资料需要说明用途和读取时机。

## 可加载与已验收的区别

生成阶段做静态检查，不执行生成的 Python、Jinja 模板或网络调用。静态通过仍标记 `needs_review`、`replay_status=pending`。代码由可信来源审查后保存至 SKILLS_ROOT，既有注册流程再冻结快照、执行回放、验证 Artifact 后激活；测试不能依赖真实服务。Python 当前在主进程运行，没有进程沙箱。
