# Python 型：把可确定的工作写成真正可执行的逻辑

## 入口与依赖

入口使用完整类型标注，例如：

```python
from typing import Any
from drugpaper.skills.protocol import ArtifactDraft, SkillContext, SkillResult


async def run(inputs: dict[str, Any], ctx: SkillContext) -> SkillResult:
    text: str = inputs["text"]
    payload = {"text": text, "length": len(text)}
    return SkillResult(artifacts=[ArtifactDraft(artifact_type="text_result", payload=payload)])
```

这是协议例子，不是所有技能的实现模板。根据需求实现实际算法、输入映射、工具结果处理和失败分支；不要只回显需求、返回固定样例或空对象。

仅依赖请求明确提供的库、标准库或框架已有协议，不在执行中安装软件。局部模块可相对导入。阻塞计算/文件操作移至 `asyncio.to_thread`，保持取消和超时能传播。

## Tool 调用

```python
result = await ctx.tools.call("declared_tool", **arguments)
```

ToolCaller 已经通过 ToolRegistry 执行白名单校验；实现异常和 Tool 的 ok=false 会作为异常传播。收到的是 ToolResult.data，不是 ToolResult 对象；不要再调用 result.ok 或重复解包不存在的 data。

按已知 Tool 协议构造 arguments，明确从返回值的哪一字段形成每个输出。不要绕过注册表直接实例化 Tool、调用远程地址或伪造对象 ID。涉及外部副作用时在说明中标注，并依据真实服务协议使用幂等键；不要假设内存锁可以提供跨进程一致性。

## 模型调用

需要模型时使用 `await ctx.model.chat(ChatRequest(...), task="已声明的任务")`。定义明确输出契约，检查 parsed 或解析 content，并在使用模型字段前校验。调用次数和 token 限额写入预算；不要捕获异常后返回固定成功内容。

如果 Python 逻辑只完成一次普通模型转换，优先改成 prompt 型，避免多一层重复实现。

## Artifact 与材料

用 ArtifactDraft 返回一个已声明类型的对象 payload，交由 Runtime 校验并持久化。需要引用其他产物时保留真实 upstream ID；不能把查询词或任意 target_ref 当作稳定证据。二进制经 ctx.blobs 存取并返回 blob 引用；JSON 不内嵌巨大文件。

## 回放与失败

纯计算提供真实输入和算得出的 expect.payload。调用工具的用例用 `tool_results: {"declared_tool": {...真实返回结构...}}`，模型用例用 response_file，不允许访问真实网络。

用例应能发现实际错误：例如输入次序改变是否影响映射、空列表的业务含义、数量边界、重复项处理。成功用例只能验证成功；异常场景须在宿主自动测试中断言明确失败。当前注册用例格式不支持 expect_error，不要创造这个字段后声称已经验证错误路径。

生成阶段只解析 Python 语法，不运行或 import 生成代码。注册回放会执行入口，因此应先审查来源与副作用。需要更严格隔离时如实说明宿主尚无 Python 进程沙箱。
