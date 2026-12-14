---
name: molecule_assemble
description: 分子通式结构适配与片段拼接，保留多候选和信息缺口。
---

## 何时使用
已有骨架E-SMILES及逐成员取代基定义，需要Markush替换、单端口片段连接或有界枚举。

## 何时不用
图片识别、全文补证、反应预测，或连接位置未知时。不能推测论文编号与结构对应。

## 输入
scaffold_esmiles、唯一member_id的members；可选fragments或带证据的adaptation操作计划。片段指定末端*或attachment_atom。位置约束用members.positions及显式atom-map映射，不是检测编号。

## 输出
molecule_assembly Artifact，包含逐成员状态、候选、诊断及引擎版本。多候选和残留不能当作唯一具体结构；图校验不等于化学真实性验证。

## 代价与限制
先uv sync --extra molecule-assembly。不调用模型，45秒进程超时。最多32成员，单成员32/批次256候选。详见references/assembly.md。

## 调用与反馈规则

1. 先从来源核实每个成员的取代基及连接位置，再独立传入其definitions，不将全系列候选随意分配到论文编号。
2. 直接字符串可用已知缩写或SMILES；无*的直接SMILES沿用上游原子0连接约定。连接点未确认时不得依赖默认值，优先使用fragments显式连接。
3. evidence_refs是调用方提供的追溯信息，不代表本Skill已经读取或核实来源。不得把输入引用直接冒充本轮ToolResult.refs。
4. resolved表示图结构操作得到唯一完整结果；ambiguous需继续消歧，needs_input需补证或映射，unsupported需明确结构或新增操作，failed表示执行/资源错误。
5. Artifact.status=needs_review不是验收通过。全部成员执行失败时Skill显式失败；部分失败逐项保留。不要自行选择第一个候选。
6. 保留E-SMILES中未解析的注解；不因为普通SMILES不带这些注解而声称完全确定。
7. 本Skill只生成Artifact，不修改原图、识别记录或工作JSON。调用方核对状态后通过自己的JSON Patch链路回填。
8. 不递归调用其他Skill，不下载识别模型或访问网络。工作进程用于取消与资源控制，不是安全沙盒。

当遇到缩写不支持、跨图分子、环内原子替换、重复结构或连接点不明确时，阅读references/assembly.md再决定如何补充输入。

## 结构适配计划

原始注解不能直接实例化时，由解析Agent结合图像/正文核实通用骨架、位置编号和操作关系，再提交adaptation。它必须绑定source_esmiles_sha256，保存base_smiles、reason、evidence_refs和position_map。不得为了成功而猜改骨架。

计划中attach连接显式片段、成员定义或受限元素模板；replace_atom改变指定原子的元素/氢数/电荷，保持已有连通性。对CH/N使用replace_atom，不能将CH附加为普通侧链。模板只插入元素token，不执行Python或任意格式表达式。

位置选择器通过当前成员positions查询position_map，候选位点按预算枚举；缺位置、同一位点已占用、错误hash或未消费字段明确报错。H表示不增加取代，记录skip。源立体/同位素/重复/虚拟注解尚无迁移协议时拒绝适配，防止丢失信息；可继续使用原E-SMILES模式。

输出schema_version=2.0，保留原始E-SMILES、整个计划、逐成员位置和候选的实际操作轨迹。计划是调用方提供的证据化输入，不表示Skill自动完成了图像理解或验证了文献。

2.0.1为单端口卤代甲基缩合式提供确定性解析：显式H数与卤素数之和必须为3，支持F/Cl/Br/I及混合卤素、Unicode下标和已有O/S等前缀组合；未知或不符合价态的写法明确拒绝。该规则不识别图像、不猜连接位点或立体信息。
