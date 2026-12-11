# 分子拼接协议与使用说明

## 固定来源

后处理依赖固定为[MolParser提交380367c](https://github.com/dptech-corp/MolParser/tree/380367c87d8b5fbbaed492cc8cab0c605908aa6b)。接口依据该仓库的[公开拼接实现](https://github.com/dptech-corp/MolParser/blob/380367c87d8b5fbbaed492cc8cab0c605908aa6b/molparser/utils/markush.py)、[E-SMILES Skill](https://github.com/dptech-corp/MolParser/blob/380367c87d8b5fbbaed492cc8cab0c605908aa6b/skills/molparser-extended-smiles/SKILL.md)和[规范](https://github.com/dptech-corp/MolParser/blob/380367c87d8b5fbbaed492cc8cab0c605908aa6b/skills/molparser-extended-smiles/extended-smiles-spec.md)。通过可选Git依赖安装，不复制或修改上游源码；上游代码许可证Apache-2.0，依赖遵循各自许可。

首次启动扫描前安装extra。当前注册器不会对同hash的invalid版本自动重新回放：若先在缺依赖环境扫描导致invalid，补装后需要发布新包版本触发新的注册验证；不要直接改数据库状态跳过回放。运行时发现依赖缺失/提交不匹配仍明确失败。

## 完整调用例

```json
{
  "target_ref": "scaffold-example",
  "inputs": {
    "scaffold_esmiles": "*c1ccccc1<sep><a>0:R[1]</a>",
    "members": [
      {"member_id": "A", "definitions": {"R1": "Me"}},
      {"member_id": "B", "definitions": {"R1": {"fragment_id": "ethoxy"}}}
    ],
    "fragments": {
      "ethoxy": {"smiles": "CCO", "attachment_atom": 2}
    }
  }
}
```

A为甲苯，B通过片段氧连接成为苯乙醚。attachment_atom=2指输入`CCO`的氧，非论文位置/分子检测编号。也可直接提供`*OCC`而不指定attachment_atom。

定义R1/R[1]可互认；同一请求不能为归一化后的同一标签提供不同键。若用候选列表，所有候选都是调用方明确要求的独立选择；Skill会保留分支失败，不把成功的少数候选假报成完整结果。对称等价结构在成员内部去重，但不同member_id不会因结构相同而合并。

## 支持的结构操作

复用上游原子位点标签替换、单端口片段连接、环位点枚举、复合标签的有限展开与有限重复结构操作。repeat_policy为best_effort/strict/preserve；terminal_policy为preserve/hydrogen。strict不能替代最终残留检查。best_effort保留的信息不得当作已经实例化。

2.0首先标准化Unicode下标，再匹配上游缩写表及合法SMILES；另支持有界的常见缩合前缀CO/CO2/SO/SO2/NH/N/O/S/CH2/CF2及SO(NH)/SO(N-取代)形式。按价态构建真实片段，不能将亚胺双键误作普通胺支链。不解析任意分子式；无法唯一理解的文字应提供带端口的明确SMILES。

## 2.0 声明式结构适配

输入可带adaptation：source_esmiles_sha256绑定原始字符串，base_smiles为经图像/文献核对的带唯一atom-map骨架；reason与evidence_refs必填。原始骨架不原地修改，原始输入、计划和结果均保留。

position_map把来源位置标签映射到atom-map号或有界候选列表；members.positions指定每个成员的位置。标签可以是论文locant、位点名称或其他宿主约定，不在算法中预设某类分子编号。英文单引号与prime符号可互认，冲突映射拒绝。

- attach.target可固定atom_map，或用position_key引用成员位置；fragment可为显式带端口smiles、definition变量或template。template只允许简单变量名插入已验证元素token，例如`*{A}C({B}){C}`，不能访问属性、索引或执行代码。
- replace_atom.target同样使用atom-map/位置选择器，definition给出元素、可选H数及正负电荷，例如CH、N、NH、NH+。修改元素状态，保留键连通性/芳香性，最终统一校验价态与芳香性；不把它解释成附加片段。
- attach会消费已有可替换氢；H取代记录skip，不要求无意义的位置；同位素氢不跳过。多个操作不能无声覆盖同一已占用位点。
- 未消费的definitions/positions、缺失映射、无效原子、错误源hash、资源超限均显式诊断；逐个候选保留操作轨迹，不选第一个候选作为答案。
- 旧接口仍可直接替换合法E-SMILES。传positions却没有adaptation会返回ADAPTATION_REQUIRED。repeat_policy/terminal_policy仅用于旧模式，计划模式不接受非默认策略，以免静默忽略配置。
- 适配计划可显式规范化错误的识别输出，但由调用方负责核对图像与位点。source_esmiles_sha256和证据引用不是化学正确性的证明。

支持不同骨架和位置命名的回归用例；Figure 2的输入、位点映射和预期结构只在验收数据中，生产代码没有论文/页码/编号分支。

## 边界与反馈

- 环上`<r>`表示不确定位置，可产生多个候选；没有论文证据时不强行挑选，也不把论文2′/4编号作为RDKit索引。
- 两个端口桥连和任意键重排尚不支持；环内CH/N可通过显式replace_atom处理。没有计划时，上游保留注解仍返回缺口，不自动猜测操作。
- 剩余`<x>`等注解可能包含确定的轴手性，也会保守进入复核；不因普通SMILES丢失该注解而报告完全确定。
- 计划模式对源立体、同位素、重复及虚拟注解缺少迁移协议时返回ANNOTATION_MIGRATION_REQUIRED，不静默扔掉；未知图像编号/错误连接仍须回到解析者核实。
- RDKit校验是语法/图结构校验，不保证立体化学完整或与论文一致；原始E-SMILES及证据须保留。
- 不读取任意文件、URL、文档ID或全局分子index；上游解析Agent/宿主先取得授权片段，或经标准artifact_inputs将持久化输入传入。
- 输出只由SkillRuntime保存Artifact；不自选JSON writer，不自动Patch其他工作文件。集成方根据member_id、状态、证据和版本完成回填。
- 45秒子进程超时或取消会终止子进程；超出全批预算整体失败，不发布部分成功Artifact。成员混合成功/失败可保留needs_review Artifact并逐项列错。
- 尚未接入类别自动路由、图表解析/审查Agent、全文补证、专用HTTP端点或前端按钮。已有标准Skill工具/AgentRunner入口可调用。
