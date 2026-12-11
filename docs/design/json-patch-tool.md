# JSON Patch 与逐版本文件基础设施

> 第一阶段已实现，2026-12-10。实际接口与示例见 [JSON 工作文件指南](../json-files-guide.md)。不包含解析Skill、第三方审查或沙盒。

## 1. 选型

使用 [python-json-patch](https://github.com/stefankoegl/python-json-patch)，显式锁定 `jsonpatch==1.33`；路径使用已有jsonpointer。依据 [RFC 6902](https://www.rfc-editor.org/rfc/rfc6902) 与 [RFC 6901](https://www.rfc-editor.org/rfc/rfc6901)。

不是文本替换，也不是让模型重新生成整份JSON。适配层补充该库1.33的bool/number test兼容性校验、严格JSON解析、操作预算、可写边界及结果不变量。

## 2. 分层与身份

```text
Host初始化 / HTTP API / json_editor或显式开放工具的Agent
                        |
                   ToolRegistry
                        |
                  JsonFileService
                 /               \
       JSON Patch纯计算       BlobStore（MinIO/本地）
                 \               /
              数据库CAS提交与版本记录
```

- `json_files` 是通用宿主能力，不依赖文档、图像、化学或具体Skill；Runtime不增加业务分支。
- 每文件用file_id保持稳定身份，按 `(user_id, session_id, logical_key)` 唯一。宿主可用图像ID作为logical_key，但框架不解释它。
- 绑定显式协作session，而不是借用scope_id、run_id或前端conversation_id。文件写入者为宿主指定的task_id；其他同会话任务只读。
- init/reset由宿主API控制；Agent只获得list/read/patch/history工具。可编辑路径在初始化时冻结，模型不能重新授权自身。

## 3. 局部修改约束

宿主指定可写容器，例如 `/content`，该路径本身不允许覆盖或删除，只能修改子路径；其余结构和值保持不变。

操作前对解析后的Pointer token检查权限，避免字符串前缀误匹配。move的源位置也是写操作。禁止根覆盖以及已有容器被add/replace/copy/move整块覆盖；数组插入按RFC语义处理。

所有操作先作用于工作副本。按序执行，每步检查结果大小/深度，累计变更字节预算，最后比较屏蔽可编辑容器后的保护树；其中布尔与数字不会混同。任一步失败不上传提交版本。

细节状态由写入Agent作为普通JSON内容维护，不预定义流程图、SAR字段或真假判断规则。后续Skill可添加业务约束，但不能将当前合法JSON等同于业务内容已经正确。

## 4. 持久化模型

`json_files`：用户/会话、逻辑键、writer task、冻结editable_paths、初始化指纹、head_version/hash与时间。

`json_file_versions`：不可变版本ID、file_id、父版本、基础hash、完整快照引用、补丁引用、字节/操作数、kind、请求ID/指纹、writer task、run_id和时间。

版本号和 `(file_id, request_id)` 都有唯一约束。初始化文件头与V1在同一事务创建。所有成功提交均记录版本；无变化提交也保留记录，可共享相同内容Blob。没有自动删除接口、级联清理或保留期限；FK限制避免随意删除会话/文件导致版本记录消失。

原始快照和补丁审计都使用现有BlobStore，MinIO保存完整对象，数据库保存引用。SQL内不存整份可变工作内容，也不原地修改冻结Artifact或会话权威共享对象。

## 5. 提交与重试

```text
验证用户/会话/写入任务
 → 检查 request_id 是否已有同内容结果
 → 核对已读 version + hash
 → 读取并核对快照 hash
 → 工作副本执行全部补丁
 → 保存完整结果及补丁审计 Blob
 → 短SQL事务条件UPDATE文件头 + INSERT版本
 → 提交后返回真实引用
```

CAS同时匹配用户、会话、文件、原writer task、head_version与hash，避免旧请求及ABA覆盖。SQL UPDATE先于该事务中的其他查询，避免SQLite的过期读快照升级为写事务。

CAS失败后再次查幂等记录：相同request_id/指纹返回已完成结果，不同内容冲突；其他情况返回VERSION_CONFLICT。相同请求重试不会重复追加元素或新增版本，回复丢失后仍可恢复原回执。

新Blob上传成功但数据库失败，可留下未引用对象，当前版本与历史行均不变；SQL版本插入失败回滚文件头。跨MinIO/SQL不宣称分布式原子事务，也不自动清理待定对象。

## 6. 读取与历史

默认读取开始时的最新成功快照。指定版本可重读同一份内容；分页必须固定版本，避免不同版本片段混用。大值返回目录/统计，不能把截断值当作完整JSON。

读取最新版本不等于自动刷新其他Agent已有Prompt。目录发现和取数分开，不将所有工作JSON自动注入所有Agent。

重置仅由宿主触发：恢复V1为新版本，可重新指定本会话写入task，旧记录全部保留，冻结可写策略不变。不是自动运行恢复或Supervisor调度。

## 7. 代码与验收

| 文件 | 职责 |
|---|---|
| `json_files/patch.py` | 操作模型、严格解析、类型感知test、局部边界与预算 |
| `json_files/schemas.py` | 初始化、读取、补丁、历史与重置契约 |
| `json_files/service.py` | Blob快照、CAS、事务、幂等及分页 |
| `json_files/tools.py` | 从ToolContext获取session/task，经Registry执行 |
| `api/json_files.py` | 宿主初始化/重置及HTTP读写 |
| `persistence/models.py` / `0006_json_files` | 两表、唯一约束、外键和索引 |
| `agent/runner.py` | json_editor定义，固定工具集，不启用Skill |

验收覆盖：全部标准操作及路径转义、bool/number、失败回滚、可写范围、原数据保留、预算、工具白名单/参数/异常/引用、用户与会话隔离、单writer、重试、历史和重置、SQLite迁移及SQL事务失败、实际AgentRunner/API闭环。

独立PostgreSQL库多进程验证同版本竞争和相同请求竞争，重启连接后可见历史；实际MinIO/API以合成数据验证V1～V5及全部快照/补丁hash，未调用外部模型或修改文献。

后续再考虑业务Schema、解析Skill、审查反馈、通用沙盒、工作目录文件适配器、dry_run及清理策略。它们不属于本阶段交付。
