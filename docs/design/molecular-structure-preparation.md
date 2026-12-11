# 图表解析到分子拼接：结构准备契约

> 2026-12-11。设计提案，尚未接入图表解析Agent或实现准备工具。
> 对齐现有 [molecule_assemble 2.0](../molecule-assembly-guide.md)；配合[单路线解析设计](single-route-skill.md)。不修改现有Figure 2样例或已执行的拼接结果。

## 1. 目的与边界

在“解析图表与全文补证”和“执行分子拼接”之间增加结构准备阶段。前者回答图中表达了什么，准备阶段确定这些信息对应哪些分子图位点与操作，拼接Skill执行声明的操作。

部分失败来自资料缺失，部分来自机器表达不足，也有明确的计算能力边界；不能一律归因于图像解析不好。结构准备不得通过删掉立体、重复、多连接点等难处理信息来换取resolved。

第一阶段仍不输出SMILES/eSMILES或猜原子索引。图中可见的基团文字、原子符号、位置标记和连接证据需要完整记录；实际识别结构及atom-map在第二阶段通过有来源的分子目录装配。

本提案的字段是下一版图表Schema候选，不代表当前图表Schema已冻结或现有Skill自动接受这些字段。准备编译器负责将它们转换成Skill 2.0输入，不能将整份图表JSON直接传入拼接器。

## 2. 第一阶段补充的结构信息

| 字段/对象 | 记录内容 | 作用 |
|---|---|---|
| `sites` | 节点内稳定site_id、原变量符号、语义角色及证据 | 区分同样写作X/Y/R的不同结构作用 |
| `site_kind` | substituent、linker、atom_type、bond_type或repeat_unit | 决定后续使用哪类操作，不能都当外接基团 |
| `visual_anchor` | 源图及实际键端/原子/位点的点或小区域；未定位为null | 为原子映射提供视觉依据，整分子bbox不能冒充连接点 |
| `attachment_ports` | 可见连接端口、键类型、端口数量及证据；未知为null | 区分单端连接、桥连、多端片段和信息不足 |
| `numbering_schemes` | 位置编号规则的适用骨架/区域、原标记和来源 | 保存2、2′等不同编号空间，避免仅按数字匹配 |
| `groups[].assignments` | 成员reference、site_id、带类型的实际取值、位置及逐字段来源 | 保持每个成员和取代/原子状态的一一对应 |
| `special_features` | 可见立体、同位素、重复或特殊连接的原文/图像证据 | 即使当前无法处理，也必须保留 |
| `gaps` | 缺口类别、影响的JSON Pointer、证据及待完成动作 | 为补证和修订指定具体目标 |

`substituent`是可附加片段；`linker`可能含多个连接端；`atom_type`是原子自身状态；`bond_type`是已有键的性质；`repeat_unit`是重复结构。识别语义不代表当前拼接器全部支持。未知角色保留未确定状态，不强行归类为substituent。

逐成员值使用明确类型：原子状态、缩合基团文字、来源子图引用、已核实的文本值或未解析值。单独的`N`与`SO(NH)Me`不能靠同一个无类型字符串字段决定执行方式；原文仍须保留。阶段一只记录原子符号/标记，未观察到的氢数、电荷、立体配置不补造。

`assignments`作为拟议的新权威成员表达，原`substituents`可作为历史样例/输入适配来源；不长期维护两份彼此独立可写的同义数据。最终迁移方式须在Schema确认时确定。

## 3. 第一阶段示例

以下为字段草图，ev_*是占位引用，正式输入必须对应实际证据；没有具体结构字符串或原子编号。

```json
{
  "molecule_index": 2,
  "sites": {
    "site_R": {
      "symbol": "R",
      "site_kind": "substituent",
      "visual_anchor": null,
      "attachment_ports": null,
      "evidence_refs": ["ev_scaffold"]
    },
    "site_T": {
      "symbol": "T",
      "site_kind": "atom_type",
      "visual_anchor": null,
      "evidence_refs": ["ev_scaffold"]
    }
  },
  "groups": [
    {
      "reference": "A1",
      "assignments": [
        {
          "site_id": "site_R",
          "value": {"kind": "condensed_group", "text": "COOMe"},
          "position": {"numbering_scheme_id": "scheme_A", "label": "4"},
          "evidence_refs": ["ev_member_row"]
        },
        {
          "site_id": "site_T",
          "value": {"kind": "atom_state", "text": "N"},
          "position": null,
          "evidence_refs": ["ev_member_row"]
        }
      ]
    }
  ]
}
```

null锚点表示准备工作尚未完成，不能据此声称可直接拼接。site_id在节点内稳定，跨图引用必须同时带文档/图像/目录版本；molecule_index、site_id、论文编号与atom-map分别使用自己的命名空间。

## 4. 第二阶段：从证据到执行计划

1. 按源图与目录版本读取识别结构，保存原始结果，不原地修正或覆盖。
2. 对照原图与结构表示检查骨架、环、连接关系和特殊标记。发现识别错误时创建有来源的新规范化版本；不能默认识别结果正确。
3. 为待操作结构生成带atom-map的可视图及原子/键邻接表，供解析者核对视觉锚点与结构位点。该准备能力拟新增，不是现有工具已经具备的接口。
4. 在逐字段证据支持下建立编号规则/位点到atom-map的映射。SMILES规范化改变原子顺序时重新核对，不能沿用旧原子索引；映射必须绑定结构版本/hash。
5. 按site_kind编译：substituent映射到attach；明确的复合连接关系可映射为受限fragment template；atom_type映射到replace_atom。多端口、键重排、重复或注解迁移若超出现有能力，标为unsupported，保留语义。
6. 做可执行性检查，列出全部必需字段缺口和不支持操作。准备状态由确定性检查产生，不仅依赖LLM的自评。
7. 准备通过后输出现有Skill所需的scaffold_esmiles、members.definitions/positions和adaptation。adaptation保留原始源hash、规范化骨架、位置映射、操作、原因及证据。

计划不是Python代码，拼接器不执行LLM生成程序。解析Agent负责选择/核实映射，确定性工具校验映射引用、端口、角色、约束及可支持操作；计算成功仍不等于文献身份或化学真实性已独立验证。

现有Skill的类型/位置/资源校验可以复用；上述图像到位点的核对、原子编号可视化及上游Schema编译尚未实现，不能描述为已接线。

## 5. 缺口与下一步动作

| 类别 | 例子 | 应采取的动作 |
|---|---|---|
| source_missing | 只知道编号范围，不知道逐成员取代基 | 搜索全文并查看相关表格/图像，核实后Patch成员值 |
| recognition_uncertain | 原图和识别骨架不一致，变量注解疑似错误 | 回看原图/裁剪图，核对或重新识别，创建新结构版本 |
| mapping_missing | 已知3′位，却尚未确定对应原子 | 核对编号规则与带atom-map结构，补映射；不盲目重复全文检索 |
| capability_unsupported | 多端口桥连、当前不能迁移的特殊注解 | 保存信息与能力缺口，停止该成员或交人工/后续适配器 |
| source_conflict | 两个来源给出的编号/取值对应冲突 | 保留双方来源，进入复核，不采用最后读到的值覆盖 |

错误码仅是诊断线索，准备层要结合当前字段和能力判断原因；不能把所有needs_input或unsupported一律解释为“再搜索论文”。补证、映射和能力升级属于不同动作。

## 6. 审查与JSON Patch

审查分开检查：流程/成员事实是否忠实于图文，以及结构准备是否忠实地把这些事实映射到原子和操作。一个阶段通过不能替代另一个阶段。

补充成员事实写入route的语义字段；机器映射和操作计划保存为独立、带版本的准备产物，按来源Pointer/hash引用route。不要为了补机器映射重写已批准的语义事实。若准备过程中发现成员语义确实错误，则通过Patch修订route，并使旧批准结果失效、重新审查。

建议区分事实完成度、准备完成度和拼接状态；名称尚待Schema确认。事实齐全而映射未完成时，状态应为“待映射”，不能宣称拼接成功，也不能伪装成文献缺失。能力不支持时允许其他成员继续，保留部分结果。

## 7. 落地顺序与验收

先确认sites、typed assignments、numbering schemes、ports与gap分类的图表Schema；再实现原子编号可视化/结构准备工具及确定性编译器，最后接入图表解析Agent和现有JSON Patch流程。通用Runtime不增加化学分支。

验收要覆盖不同骨架、同符号不同角色、同编号不同图、未知/多端口、表格补证、位置跨环、原子替换、错误识别、结构版本变化、源冲突、不能迁移的立体/重复信息和超预算。Figure 2只作为已知回归样例，不能替代这些场景，也不以25项通过证明全覆盖。
