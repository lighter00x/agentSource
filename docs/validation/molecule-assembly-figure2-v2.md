# molecule_assemble 2.0：Figure 2 的25成员验收

日期：2026-12-11。Skill版本2.0.0，输出Schema 2.0。通过真实SkillRegistry注册与回放、ToolRegistry调用、SkillRuntime校验/持久化执行；使用隔离临时SQLite，不修改原图、原始分子识别、分类或工作JSON。

## 输入与适配来源

- [原结构化样例](figure2-structured-draft-2026-12-11.json)提供n1的1–10及n2的16–27、45–47成员。具体对应来自同论文Table 1/2，不冒充Figure 2单图信息。
- [验收输入及独立预期结构](molecule-assembly-figure2-v2-inputs.json)保留原始骨架E-SMILES、目录hash、成员值与位置。输入操作计划由本次人工按图表核对，显式声明通用骨架、atom-map、来源位置与操作；生产算法没有Figure 2、页码或成员编号分支。
- n1将明确的CHO位置与XCHYZ位置分别映射到骨架原子，以元素模板连接侧链；n2将环内Y作为原子替换，明确固定侧链、R基团和X位置。46的3′-Cl与47的2-Cl使用不同位点。
- 旧识别中的复合/位置不确定注解没有被原地改写；adaptation以原字符串SHA-256绑定来源，保存新骨架、原因及证据。Skill执行已经明确的计划，不表示它自动理解或核实了图像。

## 实际结果

| 通式 | 成员 | 数量 | 状态 | 独立结构表达一致 |
|---|---|---|---|---|
| n1 | 1–10 | 10 | 全部resolved | 10/10 |
| n2 | 16–27 | 12 | 全部resolved | 12/12 |
| n2 | 45–47 | 3 | 全部resolved | 3/3 |

每个成员恰有一个完整具体候选，25项结构互不相同，无残留占位符；两个Artifact均为completed。图结构合法与源一致性分开，输出仍为chemistry_verified=false。

其中化合物3、26另与后台已有的单独结构识别结果做规范化SMILES比较，均一致。其余预期结构是独立书写的直接SMILES表达，不调用生产适配器生成。这是给定计划下的图结构一致性对照，不是独立盲测、全类别准确率或实验化学验证；未提供的立体信息不会被补造。

[完整实际Artifact、逐项比较与源版本](molecule-assembly-figure2-v2-results.json)记录实际artifact_id、引擎提交/RDKit版本、Skill内容hash、注册回放、原始源与适配计划、25项SMILES及操作轨迹。对照字段放在comparisons，真实payload按输出Schema独立校验，未把对照字段写进Artifact。

## 长期复用与失败边界

生产代码接受attach/replace_atom操作与任意宿主位置标签，不内置双苯环或论文编号。回归同时覆盖脂肪链、五元杂芳环、不同变量/atom-map编号、不同位置命名和模板；对缺映射、错误hash、占用位点、未消费约束、未知缩写、模板属性访问、组合超限以及不能迁移的源特殊注解显式拒绝或保留复核。

还不支持多端口桥连、任意键重排或源特殊注解的通用迁移；图表解析Agent自动生成/核实该计划、全文补证和JSON Patch自动回填仍需后续接线。对未知结构不能套用本次双芳环位点图。

## 执行验证

- 注册回放：adapted与methyl两项真实本地计算通过，无外部模型/检测服务。
- 分子拼接测试：16项测试通过，含25成员结构对照与多拓扑/负例。
- 完整pytest：404 passed、3 skipped；跳过项为未配置TEST_DATABASE_URL的既有PostgreSQL集成测试。没有数据库Schema变更，未额外运行PostgreSQL。
- Ruff、严格mypy及Schema/文档/锁文件检查通过，详见根CHANGELOG。原始数据保持不变。
