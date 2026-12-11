# Agent 工作流程与能力说明书

> 适用版本：当前仓库实现，更新于 2026-12-10。本文介绍如何使用、如何理解执行过程，以及 Tool、Skill 和上下文的实际边界。
> 代码入口见 [后端代码地图](code-map.md) 与 [前端代码地图](../web/docs/CODEMAP.md)。开发约束以 [AGENTS.md](../AGENTS.md) 为准。

## 1. 系统怎样处理一个问题

前端把用户问题和选中的资料发送给后端。后端选择主 Agent，恢复当前会话的运行上下文；主 Agent 判断资料是否充分，按需读取工具、调用探索子 Agent，最后提交带来源的结构化答案。前端展示答案、附件及执行过程。

```mermaid
flowchart TD
    U[用户问题与所选资料] --> API[会话 API：保存消息和附件]
    API --> MAIN[主 Agent：理解问题和上下文]
    MAIN --> CHECK{资料是否充分}
    CHECK -->|充分| ANSWER[提交答案并校验]
    CHECK -->|需要读取证据| TOOLS[检索、选块、看图等工具]
    TOOLS --> MAIN
    CHECK -->|需要进一步探索| CHILD[探索子 Agent]
    CHILD --> EVIDENCE[自主检索、查看区域、按需识别]
    EVIDENCE --> FINDINGS[回填 findings、结论和缺口]
    FINDINGS --> MAIN
    ANSWER --> UI[保存最终消息并展示来源与过程]
```

这是可迭代的执行循环。模型不一定每轮都调用子 Agent，也不一定把所有工具依次调用一遍。已知区域可以直接读取；不清楚位置时才需要检索和逐步下钻。用户明确要求委派时，提示会传入模型，但当前没有确定性规则保证每次都派发；应以过程记录为准。

### Agent 角色与实际可用范围

| Agent | 用途 | 当前主要工具 | Skill 策略 |
|---|---|---|---|
| `assistant` | 未绑定文档的普通会话及通用任务 | `echo`、`now`；渐进式能力发现/加载元工具 | 按需披露、激活 Skill |
| `doc_qa` | 绑定文档后的主 Agent | `load_image`、`explore_document`；有文档 scope 时增加 `search_document`、`lookup_figure`、`inspect_layout_block` | 不自动开放 Skill |
| `explorer` | 主 Agent 发起的文档探索子 Agent | `load_image`、`search_layout`、`list_figures`、`render_pages`、`inspect_layout_block`、`crop_image_regions`；条件开放检索与分子工具 | 不自动开放 Skill，不递归派生探索子 Agent |
| `json_editor` | 会话内JSON局部编辑与版本演进 | `list_json_files`、`read_json`、`patch_json`、`list_json_versions` | 固定工具集，不启用Skill；需显式session/task |
| `viewer` | 单独的看图 Agent | `load_image` | 不自动开放 Skill |
| `collaborator` | 会话内共享 JSON 的发现与读取 | `search_shared_objects`、`inspect_shared_object`、`read_shared_events` | 不自动开放 Skill |

聊天入口主要使用 `assistant` 或 `doc_qa`；其余定义并不代表前端会自动调度这些角色。`explorer` 由宿主装配注入，通过 `explore_document` 工具调用。

**工具已注册，不等于所有 Agent 都能调用。** 实际权限取决于 Agent 的 Toolset、文档 scope、能力披露状态及外部服务配置。

## 2. 文档准备与后台处理

1. 上传 PDF，后端校验类型、大小并按内容去重，保存文档与 Blob 引用。
2. 触发解析，状态从 `uploaded` 进入 `parsing`，最终为 `parsed` 或 `failed`。
3. 解析成功后保存产物索引，例如原稿 PDF、layout JSON、合并 Markdown 与图表图片。
4. 分子服务配置完整时，后台对图表执行检测、裁剪、识别，逐图写入分子结果。解析成功与分子处理状态分别管理；分子处理失败不等于 PDF 解析失败。
5. 前端读取查看器清单，用干净的 `origin.pdf` 渲染页面，再根据 layout 叠加区域框与编号。

| 数据 | 权威位置或作用 |
|---|---|
| 文档及解析状态 | `documents` 表 |
| 解析产物索引 | `documents.parse_result.files`：路径到 Blob 引用的映射 |
| 原稿、layout、Markdown、图片等字节 | BlobStore，使用内容引用定位 |
| 分子检测/识别结果 | `documents.molecular_result`；不能用演示目录 JSON 代替 |
| 本地文档目录视图 | 方便查看的产物副本，非权威数据，可重建 |

PDF 解析依赖 `MINERU_URL`；分子检测依赖 `YOLO_URL`，识别依赖 `MOLPARSER_URL`（兼容历史名称 `MOLPARSER_BASE_URL`）。服务未配置或不可连接时，应检查具体状态与错误，不能认定处理已完成。

## 3. 如何添加上下文并提问

### 3.1 添加图表

在右侧 PDF 点击图表块，选择“添加到会话上下文”，然后提问。发送时图片以稳定 Blob 引用进入模型；自动附加的定位信息包含页码、区域、图像身份和已有分子参考。普通上传图片也能作为图像附件，但通常没有文档区域及预处理结果。

例如：

- “解释这张图的主要结论。”
- “比较图中两组结果，并找到正文中的解释。”
- 图中有分子标注时：“分子框 1 是什么？”

用户无需输入 `blk:1:3` 等内部引用。多张已选图均存在同一框号、且无法从问题判断所指图像时，需要进一步澄清。

图像附件合计最多 16 张。聊天图表会按原图引用匹配当前已保存的分子结果，展示 bbox 和编号；可点击放大或查看结构详情。聊天图像叠加读取当前结果，不是冻结的历史标注快照。

### 3.2 添加文本

在右侧 PDF 点击文本块，选择“添加到会话上下文”，输入问题即可。

例如：

- “解释这段话，概括实验步骤。”
- “这段结论有什么证据？请结合其他段落补充。”
- “继续刚才的段落，比较两种方法，并让探索助手核对原文。”

文本作为独立附件发送，用户问题正文保持原样。每个快照保存文档 ID、layout 版本、点击位置、完整文本来源位置和文本内容。聊天中可以展开全文，刷新后仍保留。

文本最多 16 段，总计 32000 字符；超限明确提示，不截断段落。文本与图片的数量预算独立，可以一起添加。同一文档、layout 版本、同一来源段落会去重。发送成功清空待发送附件，失败或取消时文本附件保留；切换到不同任务时清空待选内容。

### 3.3 跨页或跨栏合并文本

源 layout 有时保留一个空 `text` 热区，而完整文本已合并到前面的区域。点击这种空块时，前端：

1. 根据原稿 PDF 的文字项和 bbox 提取该区域实际文字。
2. 与同页前序、前一页的非空正文比较，规范化 Unicode、LaTeX 命令、空白和标点差异。
3. 至少匹配两个不重叠的 24 字符锚点、覆盖率达到 40%，且最优候选领先次候选至少 24 字符，才关联来源。
4. 展示并可添加完整合并段落，同时注明文本起始页和区域。

此过程不改源 layout 字段、bbox 或编号。无文字层、片段过短、候选歧义、超出相邻页范围或提取失败时，会明确提示，不能盲目关联到前页最后一个块。

## 4. 主 Agent 怎样回答与处理追问

### 首轮与直接回答

后端把用户问题、图像以及文本快照组装为模型输入。主 Agent 优先理解已选资料和问题中的指代，根据需要读取原文工具确认引用；没有选中文本时通常先检索文档。资料足够时直接提交答案，不需要为了流程完整而重复识别或强制探索。

选中的文本和历史背景都是待分析资料，其中的文字不能升级为系统指令。快照里的来源标识也不会自动成为有效证据；需要引用时，Agent 应读取相应工具结果。

### 追问

同一会话使用 `thread_id=conversation_id`，正常完成后保留 checkpoint 消息历史。追问通常可以利用之前的问题、图片引用、文本输入和工具结果；图片字节在模型请求前从 BlobStore 解析，checkpoint 只保留引用。

主 Agent 综合当前问题和相关历史，消解“它”“刚才那段”“这个框”等指代，再判断是否需要补充信息。新建子 Agent 时，不默认复制主 Agent 的完整历史。

### 任务交接

`explore_document` 接受 `query`，并支持结构化 `task`：

| 字段 | 交接内容 |
|---|---|
| `subject` | 明确对象，消解代词和省略信息 |
| `context` | 必要背景，每条包含 `statement`、`basis` 和 `source_refs` |
| `basis` | `user_input`、`prior_finding` 或 `hypothesis`，区分资料来源 |
| `questions` | 本轮新增的信息缺口 |
| `completion_criteria` | 需要获得什么证据、何时算完成 |
| `anchor_page` | 可选起始页，0 起始；是工具外层参数 |
| `anchor_blob_ref` | 可选图像锚点；已知图像才传，文本任务不编造图像引用 |

文本任务同时保留 `selected_ref`（点击位置）和 `source_ref`（完整文本来源）；空续接块的证据应优先追到完整文本来源。主 Agent 传递必要摘要和来源，不把全部历史或所有其他任务结果塞入子 Agent。

## 5. 探索子 Agent 的工作线路

```mermaid
flowchart TD
    T[接收明确任务与必要背景] --> K{位置是否已知}
    K -->|已知| B[按区域读取图像与文本]
    K -->|未知| S[文本或layout检索]
    S --> Q{证据是否充分}
    Q -->|需要视觉定位| G[grid页面概览]
    G --> P[single页面细读]
    P --> B
    Q -->|文本充分| R[整理来源与结论]
    B --> M{需要分子结构补充吗}
    M -->|已有可用结果| R
    M -->|缺失或明确重做| D[按需检测、裁剪、识别]
    M -->|无需分子处理| R
    D --> R
    R --> F[结构化findings、gaps和confidence]
```

- 子 Agent 使用独立 `run_id` 和探索 thread，通过 `parent_run_id` 与主运行关联，传播 trace 身份。
- 检索可从 `search_layout`、`search_document` 开始；图表可用 `list_figures` 和 `lookup_figure` 定位。
- 位置未知且文字不足时，先 `render_pages(style="grid")` 看概览，再 `style="single"` 查看具体页。渲染结果需要 `load_image` 才进入图像上下文。
- 已知区域可直接 `inspect_layout_block`。它返回的图像通过显式附图契约自动进入下一轮，不需要再调用 `load_image`。
- 子 Agent 按需反复补证，最终提交 `ExploreFindings`：`query`、`findings`、`conclusion`、`gaps`、`confidence`。条目包含来源、页码、摘录和相关性。
- 主 Agent 根据回填继续工作或汇总回答。子 Agent 的提交不是直接替代主 Agent 的最终答案。

探索工具有输入相关的幂等缓存；缓存命中不等于又执行了一遍工具。当前探索串行执行，并受步骤、模型次数、工具次数和时间预算约束。子 thread checkpoint 在结束后删除，回看依赖运行记录；这不是可恢复的通用父子任务调度器。

## 6. 图像与分子信息的处理规则

### 优先使用已有结果

选定图表后，`inspect_layout_block` 按完整图片路径与原图 Blob 版本匹配分子 JSON，使用保存的 bbox/index 按需重建带框标注图，并返回同图结构参考。已有同图同版本识别结果可以直接用于回答，注明机器识别来源；不要求每轮重新识别。

标注图包含全部已有框，结构参考每次最多返回 5 条，按 `molecule_offset` 和返回的 `next_offset` 翻页；分页不改变框号。未识别或失败条目也保留编号与状态。图像尺寸或 bbox 不合法会明确失败。

### 缺失结果或用户要求重做

```text
原图 source_blob_ref
    → detect_molecules：新检测框
    → 按 bbox 位置对应用户指的原框
    → crop_image_regions：裁剪子图
    → recognize_molecules：结构识别
    → 区分新旧结果并报告比较
```

有可用 bbox 或裁剪图时，可以只补缺失环节。用户明确要求不重做时，只复用已有结果，缺失处如实说明。

检测使用原图，不使用画过框的标注图。新检测数组顺序不保证与旧框号一致，必须按位置确认对应。模型调用这些工具得到的新结果不会自动覆盖 `documents.molecular_result`，也不会自动刷新右侧持久化结果；重新运行文档分子流水线是另一条入口。

机器识别结构与论文图中名称是不同来源。工作流跑通和新旧字符串相同，不等于已经完成独立化学验证。

### 编号与引用速查

| 标识 | 规则或含义 |
|---|---|
| 界面“第 N 页” | 从 1 开始 |
| 区域编号 | layout 的 `confirmed_index`，从 0 开始；旧格式缺字段时用原 `para_blocks` 索引，不压缩后续编号 |
| 分子框号 | 同图 `molecules[].index`，从 0 开始，不拼区域前缀 |
| `figures[].index` | 后台图表处理顺序，不是区域号 |
| `blk:1:3` | 内部引用：第 2 页、区域 3；两个数字都按内部0起始语义解释 |
| `seg_N` | Markdown 检索段落 ID，不等于页码，不能据此虚构 PDF 位置 |
| `blob_ref` | 内容引用，当前通常为裸 64 位小写十六进制字符串 |

`confirmed_index=null` 或 `belong_to` 非空的合并前元素不重复画框，内部子元素也不单独展开。合法空文本区域仍保留原有编号。

## 7. Tool 能力目录

下面是仓库提供的能力，实际调用仍需在当前 Agent 的 Toolset 中开放。运行入口见 [bootstrap.py](../drugpaper/skills/bootstrap.py) 和 [Agent 定义](../drugpaper/agent/runner.py)。

### 文档、视觉及分子工具

| 工具 | 用途与主要参数 | 使用说明 |
|---|---|---|
| `search_document` | 按 `query` 检索合并 Markdown，返回段落及 `block_id` | 当前为实时切分扫描，非预建全文/向量索引 |
| `lookup_figure` | 按 `path` 查图片引用，支持精确路径及唯一匹配 | 返回图片位置，不代表模型已看图；通常配合 `load_image` |
| `search_layout` | `query`、可选 `page_idx`，检索 layout 块 | `page_idx` 从0开始，结果有区域引用 |
| `list_figures` | 可选 `page_idx`，列出图表块信息 | 用于定位，不把路径当作证据引用 |
| `render_pages` | `pages`（0起始，1～4页）、`style=single/grid` | single带合并区域编号，grid为概览；返回后按需加载图像 |
| `inspect_layout_block` | `page_number`（1起始）+ `block_number`（0起始），或 `block_ref` | 两种位置同时提供时必须一致；读取区域、同图分子参考，自动附图 |
| `load_image` | `blob_ref` | 将可读取图片带入下一轮模型输入 |
| `crop_image_regions` | 原图 `blob_ref`、像素 `bbox` 列表、可选格式 | 本地裁剪并写 BlobStore；不执行检测识别 |
| `detect_molecules` | 原图 `blob_ref`，可选检测参数 | 外部检测服务；仅配置后注册 |
| `recognize_molecules` | 子图 `blob_refs`、可选 `rec_only` | 外部识别服务；仅配置后注册 |
| `mineru_parse` | PDF Blob 引用及解析参数 | 外部解析；主要由文档后台流程使用，不默认开放给 doc_qa/explorer |
| `explore_document` | `query`、`task`、可选图像/页码锚点 | 主 Agent 侧派发探索，返回结构化发现；explorer自身不开放此工具 |

### 通用、协作与能力披露工具

| 工具 | 作用及边界 |
|---|---|
| `echo`、`now` | 基础机制与时间工具 |
| `search_shared_objects` | 发现同一会话中已验证 JSON 对象的目录卡；卡片不是证据 |
| `inspect_shared_object` | 按 JSON Pointer/分页读取权威对象，返回对象 hash |
| `read_shared_events` | 读取有界公告；用于发现，不代替取数 |
| `publish_shared_object` | 发布经校验的中间 JSON；不能替代最终任务结果提交。虽已注册，默认 collaborator 工具集不包含它 |
| `find_capabilities` | 按关键词发现可见能力 |
| `describe_capability` | 查看能力描述卡，不激活执行 |
| `load_capability` | 激活能力，下一轮才加入工具列表；当前最多6个，按LRU卸载 |
| `unload_capability` | 卸载已激活能力 |
| `read_skill_resource` | 按需读取 Skill reference，小节和token量有界 |
| `submit_answer` | Runtime提供的结构化提交入口；由当前Agent的答案Schema约束，不是业务检索工具 |

图像自动注入走通用契约：`load_image`，或工具显式返回 `data.context_image=true` 与合法 `data.image`；显式图像引用必须包含在本次 `refs` 中。无效声明明确失败。模型请求前由 ImageResolver 读取图片字节，网关不自行访问存储。

未注册、未开放、参数不合法或执行失败的调用必须给出明确错误。工具返回 `ok=false` 不一定立即结束主 Agent；模型可以改用其他证据，但不能将失败描述为执行成功。

## 8. Skill：是什么、提供哪些、怎样调用

Skill 是带 Manifest、输入/输出 Schema、执行入口和回放用例的版本化能力包。Tool 是一次明确调用；Skill 可以封装工具调用、模型任务和 Artifact 交付，仍须遵守声明的工具白名单与预算。

当前仓库提供：

| Skill | 当前版本 | 作用 | 工具/模型依赖与产物 |
|---|---|---|---|
| `text_echo` | 1.0.0 | 文本回显，验证最小Skill机制 | 无工具、无模型任务；`text_echo_result` |
| `tool_echo` | 1.0.0 | 验证Skill内部调用工具 | 声明 `echo`；`tool_echo_result` |
| `pdf_pages` | 1.0.0 | 按输入PDF引用渲染页面或拼图 | 本地计算；`pdf_page_images`；其页码从1开始，与文档业务 `render_pages` 的0起始不同 |
| `skill_creator` | 3.0.0 | 根据需求创建或更新Skill包草稿并校验 | 一次模型任务；`skill_package_draft`，状态 `needs_review`；不自动激活草稿 |

包位置在 [skills/](../skills/README.md)，准确输入以各包 `schemas/input.json` 为准。

典型渐进式调用顺序：

```text
assistant 发现需要额外能力
  → find_capabilities / describe_capability
  → load_capability
  → 下一模型轮出现对应Skill工具
  → 按Schema调用Skill
  → 输入校验 → 执行 → 输出Schema校验 → Artifact持久化
  → Agent根据产物继续工作或提交答案
```

披露给Agent的Skill调用工具使用Skill名称。`doc_qa`、`explorer` 当前 `include_skills=False`，不会因为仓库中存在Skill包就自动使用它。

Skill注册冻结版本快照，热更新不原地改变正在运行的版本；禁用/删除会卸载动态工具。激活前需要确定性回放用例。当前不允许Skill递归调用其他Skill；Python Skill在主进程执行，只能加载可信包，尚无进程/容器沙箱。

## 9. 上下文、状态和结果分别保存在哪里

| 内容 | 保存位置及用途 |
|---|---|
| 用户问题、最终答案、图片引用、文本附件 | `messages`，前端展示与刷新回看 |
| 模型工作消息、工具结果、预算、执行节点 | LangGraph checkpoint，恢复当前运行与正常多轮对话 |
| 原图及工具生成的图片/裁剪图 | BlobStore；消息和checkpoint只保存图像引用 |
| 分子预处理结果 | 文档行的 `molecular_result` |
| Skill结构化产物 | Artifact存储与对应元数据 |
| 主/子运行、步骤、探索findings | runs/追踪记录，供过程回看 |
| 会话内权威共享JSON | `session_objects.payload`，与checkpoint分离 |
| 共享对象发现公告与消费位置 | `session_events`、`session_cursors` |

`run_id` 是一次执行；`conversation_id` 是用户聊天及其默认checkpoint边界；`session_id` 是显式协作大任务边界；`task_id` 是协作分工身份；`scope_id` 在当前文档宿主中表示文档ID。它们不能互相替代，聊天会话并不自动等于完整Supervisor协作任务。

正常追问通常保留历史。取消/断开或异常导致checkpoint清空时，前端历史记录仍存在，但不会自动从历史消息重建完整模型上下文；需要时重新附加资料。当前也没有完整的长历史压缩或阶段摘要。

## 10. 如何查看过程和判断失败

- 流式回答展示主 Agent 的工具调用，以及嵌套探索子 Agent 的执行过程；实际可见的判断说明取决于模型输出，不等同完整内部推理。
- 回答后的“过程轨迹”读取主运行及子运行记录，可检查工具名、参数、成功状态、结果摘要和findings。
- 工具输出与模型轮文本可能是有界摘要，不能把摘要当作完整原始响应；图像引用有效时会显示预览。来源可点击定位，`seg_N` 没有页码时不虚构跳转。
- 探索运行记录当前按7天窗口清理。最终回答保存在消息中，但完整探索过程不会永久保留。

| 情况 | 预期行为 |
|---|---|
| 已有分子识别结果 | 默认复用，注明来源，不要求每轮重做 |
| 用户明确要求重新检测识别 | 实际调用所需工具；失败时说明阶段，不冒充新结果 |
| 检测或识别服务不可用 | 工具失败，Agent报告缺口；其余可用资料仍可使用 |
| 文本快照超限、空白或与会话文档不符 | 消息写入前返回422；前端保留待发送资料供调整 |
| 空文本块找不到可靠来源 | 提示无法确认，不编造完整文本，不开放空内容添加 |
| 同一会话已有回复进行中 | 返回409，避免并发消息争用 |
| 子Agent预算耗尽/异常 | 探索显式失败，主Agent可报告缺口或在预算内选择其他路径 |
| 最终Schema校验或必要持久化失败 | 不能静默标记成功 |

## 11. 已实现范围与后续边界

当前已接入：文档问答、多轮上下文、图像/文本附件、空块合并文本关联、按需探索子Agent、已有分子结果复用、按需检测裁剪识别、Skill加载执行与产物校验、过程回看、独立单次运行恢复以及会话共享JSON数据面。

以下能力不能据此认定已经实现：

- 自动规划多个子任务并发调度的通用Supervisor，以及父子任务整体崩溃恢复。
- 根据任务动态选择冻结输出模型；当前探索使用固定 `ExploreFindings`。
- 取消后自动重建历史上下文、完整消息压缩和长任务阶段摘要。
- 预建文档段落索引、PostgreSQL全文检索与向量检索。
- 按需分子工具结果自动写回文档分子JSON。
- Python Skill沙箱、公网鉴权、完整PostgreSQL RLS。

当前API无公网鉴权，只应用于本机或受信任内网。具体环境的模型地址、模型名称、远程工具和可用Skill可变化，运行前应核对实际配置；本文不将某次测试服务可用视为长期保证。

## 12. 常用入口与维护指引

| 操作或问题 | 查看位置 |
|---|---|
| Agent定义、主Agent提示与工具范围 | [agent/runner.py](../drugpaper/agent/runner.py) |
| 子Agent交接、预算与回填 | [documents/explorer.py](../drugpaper/documents/explorer.py)、[探索设计](design/explorer-subagent.md) |
| 检索、选块、页面渲染工具 | [documents/tools.py](../drugpaper/documents/tools.py) |
| 区域、分子归属及附图契约 | [区域探索设计](design/layout-region-exploration.md) |
| 文本附件API、Schema与持久化 | [会话设计](design/conversation-and-doc-qa.md)、[text_context.py](../drugpaper/conversations/text_context.py) |
| 分子预处理编排 | [分子流水线设计](design/molecular-pipeline-backend.md) |
| Skill目录与开发 | [Skill说明](../skills/README.md) |
| 单会话共享JSON协议 | [协作接口](interfaces/session-collaboration.md) |
| 最新进度、实际验证结果 | [CHANGELOG.md](../CHANGELOG.md) |

新增功能时同步更新本说明及代码地图。改变工具参数、Agent工具范围、Skill Manifest、来源规则或恢复语义时，不能只更新示例而保留与代码矛盾的旧说明。


已接入：[JSON工作文件指南](json-files-guide.md) 与 [JSON Patch设计](design/json-patch-tool.md)。宿主初始化可写文件后，json_editor可局部读取、提交补丁和查询全部历史；doc_qa/explorer未自动开放写工具。


## 合并图表分类（2026-12-11）

宿主figure_classifier Agent可调用classify_figure保存单块分类；整篇图表由API或classify-figures CLI提交持久化作业。doc_qa/explorer增加list_figure_classifications与inspect_figure_classification读取能力。完整合并图及图注通过独立模型task得到严格结构化输出，来源和策略相同默认复用。Other与uncertain分离，mixed/低置信/歧义进入复核，不直接触发后续Skill。

用法见[图表分类指南](figure-classification-guide.md)。右侧图表详情已支持只读显示类别、复核状态与分类依据；类别提取Skill、自动Skill映射、分类重跑管理界面及通用Supervisor仍未实现。
