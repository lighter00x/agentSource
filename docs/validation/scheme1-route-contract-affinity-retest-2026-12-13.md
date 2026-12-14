# 调用绑定、审查一致性与GPT亲和：通用修复及真实复测

## 已实现的通用修复

1. SkillTool在模型可见Schema披露必填字段与artifact_inputs供值的选择，并在创建上下文前校验。准备工具返回skill_call模板；文件型流程Skill在任何业务工具/模型调用前要求target_ref与inputs.file_id一致，错绑不会生成Artifact。规则不依赖图号。
2. 新版ConsistentReview在每条issue加入精确expected_value/expected_exists。宿主检查NO_OP_REVIEW、父子Pointer层面的反向要求、pass静默放弃旧要求；正式审查读取宿主要求账本，不读取解析者聊天。推翻旧要求须显式retractions并提供相对旧轮新增的原始证据，改名/改写旧证据不算。无效回执不扣三轮有效审查，仍计实际调用/动作/时间预算。旧Review契约保留，历史冻结包不被改写。
3. GPT专用请求亲和按实际模型判断：family=openai且名称gpt-*、request_affinity=auto时发送session-id/thread-id与prompt_cache_key；支持none关闭，其他模型/回退模型不自动携带。身份按用户、会话/线程隔离，Skill按任务分线程，共享客户端不修改全局头。实际SDK HTTP请求与响应缓存明细被记录。
4. request_affinity属于传输策略，不进入业务语义缓存身份。曾因默认新字段使旧分类job判为不匹配，修复后复用原policy_hash=ed5bc79f23082820fd5979db09c7b76f673ce560a031314881501e1efa83958c，未重分类、未修改已有hash。

实现与边界见[模型亲和设计](../design/model-request-affinity.md)和[解析指南](../route-extraction-guide.md)。没有针对Scheme1/Figure2编写字段修正或审查例外。

## 冻结发布与中间尝试

- 首次复测run_01M9QAKJXCKSYRA8GSWQN8NW07因上述分类缓存身份兼容问题提前结束，未进入Skill，记录保留。
- 开发期间热加载提前冻结了0.2.3#9040fdfb246c，后续同版本磁盘修改不会替换快照。诊断run_01M9QASVYBCETCW9G3BWH5YPVA实际使用该早期快照，故不作为完整修复验收。它留下V11与needs_review产物art_01M9QBBS3NCTV3RKCNJMYTRD4P；展示读取返回ROUTE_NOT_READY而非旧错误NOT_FOUND，表明其目标绑定正确，但审查仍是旧流程。
- 最终完整代码先完成，再写入新版本0.2.4。磁盘包、注册快照及真实执行ID均为single_route_extract@0.2.4#fa2f81128fd5，完整hash为fa2f81128fd57f4b66fb645c02ca0d83aa0935a1641662e42b1537d74efdf723。没有覆盖0.2.2/0.2.3。

## 真实GPT请求与缓存诊断

同模型、同图、相同小型JSON请求两次，整体25秒/次截止：

| 请求 | 耗时 | 输入token | 实际cached_tokens |
|---|---:|---:|---:|
| 1 | 9.30秒 | 2115 | 0 |
| 2 | 2.52秒 | 2115 | 2048 |

实际HTTP序列化后的session-id与prompt_cache_key相同，thread-id稳定。明细见[真实请求证据](gpt-request-affinity-2026-12-13.json)。这是可观测的真实命中，不根据缓存键相同推断结果，也不保证复杂任务全部命中。

## 最终0.2.4复测

- 目标：原文档doc_01M8M2TGJ1X4X646XFBZ7QKQPA，第3页区域1（blk:2:1）。原Synthetic_Scheme_Multi分类保留。
- run：run_01M9QB1FXG8MYB4639QAZR4PHG。
- session：sess_01M9QB1FWM79Y3BKB9EVY0BEAT；task：task_01M9QB1FX384WTQYNV6MMCKZ3K。
- file_id=target_ref=jfile_01M9QB1Q81GP58PK3AK8FKG9MW。
- 实际最终V17，hash=5570be4d03d0a5ae31b504c455c69747c5e82e4f1f43667c1fda9629e16808d0。
- 耗时547.512秒（约9分8秒）；Skill36次模型调用，1次有效结构审查通过，0次格式检查。
- 结构：11节点、5步骤、3个独立子图、15个带编号成员；进入hydration。
- 已按保存目录/index复制11个节点的raw_structure，逐一比对完全相同；批准route的digest在回填阶段保持不变。
- 36次Skill模型观测中实际session-id=prompt_cache_key，一种会话身份、两种任务线程身份。累计输入1016643 tokens，实际报告cached_tokens=121216，输出22785 tokens。具体调用/身份/用量保存在导出记录。

### 真实终态与新阻塞

最终Skill失败、控制状态interrupted，错误MODEL_INPUT_BUDGET_EXHAUSTED。具体触发点是Skill组装material JSON超过85000字符的内部门槛，不是累计token总额度或账户额度。缓存不会缩小实际输入上下文，亲和修复不能代替按需读取/上下文投影。

成员工作状态为4 pending、7 needs_input、4 unsupported；这是未完成的中间状态，不是最终化学能力判定。未运行格式检查、没有最终Artifact、未调用最终图展示，不声称回填或化学验收完成。

Agent最终口头回复误报“文件仅V1”。本次通过数据库工作头、Blob hash及真实JSON核对为V17，并在此纠正；原回复不原地修改。失败回执的进度元数据/强制读取最新版本仍需完善。

[真实V17、完整控制状态、模型观测与失败运行](scheme1-route-contract-affinity-v17-2026-12-13.json)已保留。没有向解析Agent注入人工答案、手工改业务JSON、扩大85k上限或绕过检查。后续工作是回填材料的通用按需投影与失败进度回执；本轮未实现。

## 数据保护与回归

原文parse_result、molecular_result、原Figure2 Artifact及工作头的合并hash保持f5e9ec68f9497c408d2a1e5d85e01bb8ce127c53c662d551c1c9748112fce17c不变。历史测试会话/任务/草稿/产物保留。后台8000继续服务，5174代理及旧图读取正常；监控进程在运行结束后退出。

完整pytest：527 passed、4 skipped（未设置TEST_DATABASE_URL的PostgreSQL模块）；Ruff格式/静态与严格mypy通过。覆盖其他Skill的Schema错误契约、目标错绑零工具/模型调用、无效/反向审查不扣额度、带新证据撤回、恢复身份、实际SDK流/非流请求、GPT/非GPT、回退与共享客户端并发。无数据库Schema变更。
