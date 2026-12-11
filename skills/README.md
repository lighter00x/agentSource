# Skill 包目录

系统启动时会扫描 `drugpaper/skills/builtin/` 与 `SKILLS_ROOT`（默认本目录）下的
`*/manifest.yaml`，校验、快照、回放测试并激活。新增 Skill 的最小结构见
`skills/text_echo/` 与项目根目录的 README。

每个可激活 Skill 必须至少提供一个 `tests/cases/*.json` 回放用例。需要调用框架
Tool 的 Skill 可在用例中通过 `tool_results` 提供确定性返回值；正式执行时仍由
`manifest.tools` 白名单和框架 ToolRegistry 控制。需要读写二进制材料的 Skill 可在
`tests/fixtures/` 下放置 fixture，并在用例输入中写 `"$fixture:<相对路径>"`；回放时
文件会按 SHA-256 写入内存 BlobStore，用例因此拿到稳定的 blob 引用，不依赖磁盘路径
或外部服务。

`skills/pdf_pages/` 是第一个处理真实文件的示例：它从 BlobStore 读取 PDF，将指定页
渲染为 JPEG，或把 1–4 页拼成最多 2×2 的缩略图，并把输出图片写回 BlobStore。

当前 `kind: python` 的 Skill 在进程内执行；不要加载不可信来源的 Skill。

`skills/molecule_assemble/` 是独立业务Skill（当前2.0）：固定MolParser后处理提交，支持原始定义替换及带来源hash/证据的结构操作计划、任意宿主位置标签映射、模板片段、缩合基团与环内原子替换，输出候选与实际操作轨迹。首次扫描前需 `uv sync --extra molecule-assembly`；不下载识别权重、不调用模型。入口仍由SkillRuntime执行，化学计算在可终止的子进程内完成，不代表框架已实现通用Skill沙盒。详见[使用指南](../docs/molecule-assembly-guide.md)。

`skills/skill_creator/` 根据 Codex skill-creator 编写原则生成项目原生技能包，保留 Manifest、
输入输出 Schema、执行入口和确定性回放格式。官方原包在 `upstream/`，逐文件 hash 在 `upstream.json`。
本项目 SKILL.md 与 references 提供需求分析、Prompt/Python 实现、失败语义与质量验收指导；
这些资料按实现类型实际传入生成模型，不只是存放在目录中。
Agent 调用 `skill_creator`，传入 `name`、`request`，可选 `kind`、`existing_files`、
`available_tools`、`available_model_tasks`，得到静态校验后的待审查 Artifact。
生成包经可信代码审查、保存和注册回放后才能激活；模型桩回放不代表真实模型语义质量已验收。
详细输入及运行边界见根 README。
