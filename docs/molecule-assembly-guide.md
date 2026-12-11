# 分子拼接 Skill

`molecule_assemble`是可独立复用的确定性业务Skill，适用于不同图像/表格解析流程提供的结构化成员。它接收骨架E-SMILES、逐成员取代基及明确片段连接点，不绑定论文、图像编号或某个类别。

当前Skill版本2.0.0、输出Schema版本2.0；兼容原始E-SMILES定义替换，并新增带来源约束的结构操作计划。

## 安装与入口

首次启动API/CLI扫描Skill前运行：

```bash
uv sync --extra molecule-assembly
uv run --extra molecule-assembly drugpaper serve
```

依赖固定MolParser源码提交`380367c87d8b5fbbaed492cc8cab0c605908aa6b`及锁文件中的RDKit等后处理依赖，不下载OCSR模型或YOLO权重。无extra时不会通过真实注册回放，不会假装能力可用；当前注册器不重测同hash的invalid包，补装后如已有invalid记录需发布新包版本重新验证。

后续执行同步/部署时继续选择这个extra，避免普通`uv sync`将可选依赖移除。已安装环境也可直接使用`.venv/bin/drugpaper`。

默认assistant可先`load_capability(name="molecule_assemble")`，再调用同名Skill工具；宿主也可在自定义AgentDefinition中显式开放它。现有doc_qa/explorer不因此自动获得新工具。继续使用标准`POST /api/v1/agents/{name}/runs`或`AgentRunner`入口，没有新增专用HTTP端点。

Skill工具的完整参数示例：

```json
{
  "target_ref": "scaffold-example",
  "inputs": {
    "scaffold_esmiles": "*c1ccccc1<sep><a>0:R[1]</a>",
    "members": [
      {"member_id": "methyl", "definitions": {"R1": "Me"}},
      {"member_id": "ethoxy", "definitions": {"R1": {"fragment_id": "f"}}}
    ],
    "fragments": {
      "f": {"smiles": "CCO", "attachment_atom": 2}
    }
  }
}
```

两个成员分别得到甲苯与通过氧连接的苯乙醚。fragments也可提供`*OCC`而不设置attachment_atom。标准artifact_inputs可按目标/用户权限注入已持久化Artifact中的输入字段。

## 结构适配计划

当原始识别结果存在复合变量、位置可变取代或环内原子变量时，解析Agent根据图像/全文证据提供adaptation，确定性代码执行计划。调用时不生成Python代码，也不让LLM自行拼写最终结构。

```python
import hashlib

source = "CC*<sep><a>1:R</a><a>2:Y</a>"
inputs = {
    "scaffold_esmiles": source,
    "members": [{
        "member_id": "example",
        "definitions": {"R": "Cl", "Y": "SH"},
        "positions": {"branch": "beta"},
    }],
    "adaptation": {
        "source_esmiles_sha256": hashlib.sha256(source.encode()).hexdigest(),
        "base_smiles": "[CH3:10][CH2:20][OH:30]",
        "reason": "已核对链连接、位点和原子变量",
        "evidence_refs": ["reviewed-source-reference"],
        "position_map": {"beta": 20},
        "operations": [
            {"kind": "replace_atom", "target": {"atom_map": 30}, "definition": "Y"},
            {"kind": "attach", "target": {"position_key": "branch"},
             "fragment": {"definition": "R"}},
        ],
    },
}
```

示例得到`CC(S)Cl`。`beta`没有内置化学含义，只有显式position_map决定位置；atom-map是骨架内稳定标识，与SMILES原子索引和YOLO分子index都不同。计划支持常见缩合基团规范化、模板片段、原子类型/氢数/电荷替换与候选位点枚举；完整规则见[包内协议](../skills/molecule_assemble/references/assembly.md)。

计划记录原始源hash、新骨架、证据、调整原因和逐候选实际操作；源变化、未消费字段、错误/缺失映射、位点占用、非法价态及超预算均明确报错。图像/论文理解仍是解析者职责，Skill不会根据编号猜测骨架。

## 约束与状态

- 骨架使用E-SMILES原子/环索引；attachment_atom使用输入片段SMILES原子顺序。二者都不是YOLO分子index或论文2′/4位置编号。位置映射须由上游明确。
- 直接定义字符串支持上游已知缩写和SMILES；无`*`的直接SMILES按上游约定连接原子0。未知连接方向时使用显式fragments；没有端口/attachment_atom返回ATTACHMENT_REQUIRED，不猜连接。
- 每个已知论文成员独立给definitions；列表表示用户明确要求枚举的候选。去重仅在成员内部，不合并不同member_id。残留注解原样保留，不把去掉注解的普通SMILES当作完整结果。
- `resolved`：唯一具体图结构；`ambiguous`：多个候选；`needs_input`：缺连接/定义或仍有残留；`unsupported`：当前不支持的定义/拓扑；`failed`：引擎分支或资源错误。后三类及多候选均要求调用者继续处理。
- 全部成员resolved才交付completed Artifact；混合状态保留needs_review Artifact及逐项诊断，标准ToolResult.data.needs_review为true。通用执行状态completed表示执行结束，不等于内容验收通过。
- 全部成员执行失败时Skill失败，完整报告在有BlobStore时保存，错误消息给出report_blob_ref。超过批次预算、无效骨架、依赖/版本不符、子进程超时也显式失败，不提交部分成功Artifact。
- 只做图结构合法性检查，`chemistry_verified=false`。这不证明与原图一致、立体信息完整或实验真实性。当前对剩余轴手性等扩展也保守要求复核。

## 资源与持久化

最多32成员、32条定义/片段；每成员最多32候选，批次最多256。输入原子512、输出原子4096，重复次数及组合上界64，单候选16KiB，请求256KiB、报告4MiB；45秒工作进程超时会终止进程，取消时也回收。进程仅是执行和取消边界，不是安全沙盒。

包入口、严格JSON Schema与注册回放随Skill版本冻结，结果通过现有SkillRuntime持久化为molecule_assembly Artifact。报告记录MolParser提交、RDKit版本、原骨架、逐成员解析定义、调用方证据引用和诊断。证据引用是追溯输入，不自动成为本轮可信Tool引用；实际ToolResult.refs只返回持久化Artifact ID。缓存关闭，避免环境引擎变化复用旧结果。

没有模型调用、网络访问或工作JSON写入；接入方核对member_id、版本、来源和业务状态后，再通过自己的JSON Patch流程回填。图像解析、全文补证、独立审查、类别自动路由、前端按钮和多端口桥连尚未接入。源立体/同位素/重复/虚拟注解的适配迁移尚不支持，明确拒绝而不丢失信息；旧模式的保留/展开功能仍可用。

## 实例验证

Figure 2的25成员以明确证据化位点计划进行真实Skill调用，输入及独立预期结构保存在[验收输入](validation/molecule-assembly-figure2-v2-inputs.json)，实际Artifact与逐项比较见[验收结果](validation/molecule-assembly-figure2-v2-results.json)。原始识别E-SMILES未修改；位点映射是本次人工核对的验收输入，不表示Skill已自动理解图像，也不是独立盲测准确率。生产代码没有Figure 2特判。

实现与上游资料见[Skill说明](../skills/molecule_assemble/SKILL.md)及[详细协议](../skills/molecule_assemble/references/assembly.md)。测试位于`tests/unit/test_molecule_assembly.py`；注册回放使用真实本地拼接，不依赖外部模型或服务。
