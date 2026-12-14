# 模型请求亲和与缓存观测

## 范围与模型区分

Agent/Skill在当前上下文派生稳定、不透明的传输会话/线程UUID。它们只用于模型路由，不替代ToolContext.session_id、task_id或数据权限。Agent按user与协作session（无则conversation/thread）隔离；Skill继承同一传输会话，按目标文件及模型任务派生独立线程，提取/审查上下文仍隔离。

`ModelSpec.request_affinity`支持`auto`（默认）与`none`。只有实际选中的`family=openai`且`model_name`以`gpt-`开头时，auto发送以下字段：

- Header `session-id`：当前传输会话UUID。
- Header `thread-id`：当前传输线程UUID。
- Body `prompt_cache_key`：默认与session-id相同。

其他模型默认不自动发送这些字段。回退时按候选模型重新判断，GPT回退到Qwen不会沿用GPT字段；可对GPT显式配置`request_affinity: none`。采用每请求SDK extra_headers/extra_body，不修改共享客户端或静态配置；并发请求不会串用身份。低层直接调用ModelClient时，调用方须显式提供身份；没有上下文时网关不伪造全局会话。

参考[Codex Proxy RS官方API文档](https://github.com/zyycn/codex-proxy-rs/blob/main/docs/api.md)：正文prompt_cache_key不会用于补造会话/线程请求头，实际命中以返回用量为准。因此不以“键相同”推断命中，也不将亲和等同于缓存。

## 实际请求与缓存用量

Responses两条调用路径均从SDK AsyncStream.response.request读取真实序列化后的请求，ChatResponse.request_identity仅记录session-id/thread-id/prompt_cache_key，不保存Authorization、完整正文或图像。请求构造及真实HTTP MockTransport测试覆盖Responses/Chat Completions、流式/非流式、非GPT、显式关闭、回退和共享客户端并发。

Usage增加cached_tokens与cached_tokens_reported。原生Responses读取usage.input_tokens_details.cached_tokens，Chat Completions读取prompt_tokens_details.cached_tokens。未提供明细时reported=false，不能把0视为已确认未命中；有明细且0才是已报告零命中。汇总cached_tokens为已报告部分之和，具体覆盖以各次observations为准。

Agent模型trace保留实际身份和缓存指标；SkillBudget累计usage及有界model_observations，Skill运行metrics及流程控制检查点保存各次模型、耗时、用量和实际身份。重试/回退沿用同一请求上下文，其他模型是否发送由实际客户端判断。无数据库Schema迁移。

传输亲和策略不进入public_config的业务缓存身份：切换auto/none不改变模型内容参数，不应使已有文档分类失效。其他既有模型/策略/来源校验保留。

## 边界

相同身份不保证缓存命中，首次请求、前缀变化、换模型等仍可能未命中。缓存观测不是化学正确性或解析完成判据。本次没有新增整次模型调用的硬截止时间，现有传输超时与整体Skill预算仍各自生效。
