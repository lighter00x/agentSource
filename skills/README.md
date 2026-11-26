# Skill 包目录

系统启动时会扫描 `drugpaper/skills/builtin/` 与 `SKILLS_ROOT`（默认本目录）下的
`*/manifest.yaml`，校验、快照、回放测试并激活。新增 Skill 的最小结构见
`skills/text_echo/` 与项目根目录的 README。

当前 `kind: python` 的 Skill 在进程内执行；不要加载不可信来源的 Skill。
