---
name: text_echo
description: 原样返回输入文本，用于验证 Skill 加载、测试、执行与 Artifact 落库。
---

## 何时使用

需要确认 Skill 运行时链路、产物版本或热加载是否正常时。

## 何时不用

需要真实业务处理、模型调用或外部服务时。

## 输入

`text`：要回显的字符串。

## 输出

一个 `text_echo_result` Artifact，payload 为 `{text, length}`。

## 代价与限制

无模型调用，无外部依赖。
