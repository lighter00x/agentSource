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
