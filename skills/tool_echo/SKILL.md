---
name: tool_echo
description: 通过框架 echo Tool 回显文本，验证 Skill 内部 Tool 调用链。
---

## 何时使用

需要验证 Skill 声明、白名单和调用框架 Tool 的完整链路时使用。

## 何时不用

不用于业务数据处理，也不用于调用外部服务。

## 输入

提供一个 `text` 字符串。

## 输出

返回 Tool 回显的文本以及字符数。

## 代价与限制

仅调用一次本地 `echo` Tool。
