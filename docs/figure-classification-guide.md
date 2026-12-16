# 合并图表分类使用说明

> 已实现，2026-12-11。分类属于文档宿主层，不改变通用 Runtime。设计与已实现边界见 [分类设计](design/figure-classification.md)。

## 启动与分类

先升级数据库并重启后端：

```bash
.venv/bin/drugpaper db upgrade
.venv/bin/drugpaper serve --port 8000
```

已有解析文档可直接分类，不需要重新解析或重跑分子识别：

```bash
.venv/bin/drugpaper classify-figures DOCUMENT_ID --request-id classify-001
# 显式重做：保存新结果，保留旧分类
.venv/bin/drugpaper classify-figures DOCUMENT_ID --request-id classify-002 --force
# 恢复中断；终态失败创建新作业，仅重试未成功项
.venv/bin/drugpaper classify-figures DOCUMENT_ID --job-id JOB_ID --request-id retry-001
```

CLI等待作业完成，输出第一页（最多20项）；更大的文档按返回的job_id/next_after继续查询。非completed终态返回非零退出码。

模型配置复用 `config/models.yaml` 中独立 `figure_classification` task，支持视觉与结构化输出；默认沿用现有VLM模型池。图片和图注会发送到配置的模型端点。分类持久化在PostgreSQL/SQLite，图片仍在现有BlobStore。

默认关闭解析后自动分类。若需要新文档解析完自动分类，配置：

```dotenv
FIGURE_CLASSIFICATION_AUTO=true
FIGURE_CLASSIFICATION_CONCURRENCY=2
FIGURE_CLASSIFICATION_TIMEOUT_S=180
FIGURE_CLASSIFICATION_REVISION=1
```

自动分类失败不改变文档parsed或分子结果，启动失败写入错误trace。服务启动后会扫描未终态作业并接续；不领取其他worker的有效租约。每个目标最多3次领取，固定240秒租约覆盖最长180秒模型操作。关闭服务时释放本进程中断项，保留数据库作业。

## API

统一前缀 `/api/v1/documents/{document_id}/figure-classifications`。

| 方法及路径 | 用途 |
|---|---|
| POST 根路径 | `{request_id, block_refs?: [...], expected_layout_blob_ref?: ..., force?: false}`；202返回job_id |
| GET 根路径 | 目录/进度；支持block_ref、job_id、after、limit（1～20）、primary_category、decision、review_required |
| GET `/jobs/{job_id}` | 固定作业状态、源版本、成功失败计数 |
| POST `/jobs/{job_id}/resume` | `{request_id}`；终态失败创建新作业，已成功项复用 |
| POST `/jobs/{job_id}/cancel` | 持久化取消，禁止迟到结果提交 |
| GET `/results/{classification_id}` | 完整分类、视觉依据、复核原因、模型、usage、来源及hash；可带成对job_id/block_ref核对单区域当前性 |

默认目录指向当前解析代次、当前策略最新的**全量作业**。单块作业通过job_id单独读取；没有全量作业时明确no_full_job。翻页固定job_id、过滤条件和next_after。终态结果稳定；进行中只展示目标进度，暂不支持类别过滤。旧作业可查状态，已过期的目录查询返回SOURCE_STALE；历史结果详情仍可读取并标明is_current=false。复用旧结果时，source保留原始审计来源；当前区域位置读取current_sources（有界最多20条，超出标记truncated并通过目录分页定位），不将旧位置当作新版位置。

相同request_id和相同输入返回原作业；修改参数、源版本或分类策略后继续用旧request_id会冲突，应换新的请求ID。默认复用原图、实际图注和策略均相同的结果。提示词/Schema/预处理/模型路由/revision变化会使缓存失效；远端同名模型升级后需手动提高revision。

## 分类和后续 Skill

类别编码沿用1～10：单路线、多路线、SAR表、已知结构、对接、PROTAC架构、代谢、药效团、结构性质图、Other。单路线包含连续结构优化/路线概览，不要求图中列出试剂和温度；独立平行反应链仍为多路线。这里是处理类别，不证明概览每一步均为可执行的实验反应。

`decision=uncertain`表示无法可靠判断，主类为null；Other表示图可辨认但不属于九类。混合内容、低清、低置信或有歧义的结果保存review_required=true。confidence是模型自评，不是统计准确率。Schema通过只保证格式合法，不能证明语义正确。

- `classify_figure`：单块分类，要求block_ref、expected_layout_blob_ref和request_id；可能产生外部模型费用并写数据库。
- `list_figure_classifications`：发现类别、区域、分类ID及hash。
- `inspect_figure_classification`：读取完整结果及来源。

宿主注入`figure_classifier` Agent，开放上述工具；doc_qa/explorer只增加两项读取能力，不能自行发起付费分类。自定义Skill可通过Manifest显式声明classify_figure；所有模型工具调用仍走ToolRegistry。

后续Skill应先发现、再inspect权威结果，并检查当前版本及review_required；类别到Skill的映射、提取Skill和通用Supervisor尚未实现。分类内模型usage独立记录，未纳入全会话token总预算。前端图表详情已支持只读分类展示，暂无分类启动/重跑/人工修改管理界面。

## 来源与保留

只分类有效顶层合并图表，不展开子元素。存在merged_img_path时只使用该成图，丢失不能回退子图；独立完整表格可使用自身img_path。分类不裁剪分子、不修改已有分子JSON。源不明确或完整图缺失会留下失败项。

三张表分别保存作业、区域执行状态和不可变分类结果，迁移为0007。重跑保留历史；文档删除会清理其分类数据。需要在文档删除后继续追溯的下游产物应独立保存分类快照及hash，不能仅持有classification_id。


## 前端检查图像类型

在文档查看器点击图像或表格，详情弹窗会显示“图像类型”：中文类别、后端类别编号、需复核状态。展开“查看分类依据”可查看模型自评置信度、视觉/图注依据和歧义；依据为持久化原文，不做额外模型翻译。

点击与“刷新分类”仅执行GET，读取已有结果，不重新识别。未分类、处理中、失败、取消、版本不一致或网络错误均有明确提示；处理中每5秒重读，关闭/切换后停止。分类层读取失败不影响图片与分子叠加展示。

针对指定block_ref查询时，后端选择该区域最新作业，包含独立单块分类；普通整篇目录仍选择最新全量作业。详情请求带job_id和block_ref，避免把旧全量结果、旧图像或其他区域结果误显示为当前分类。


路线概览纠错及当前17图结果见[复测记录](validation/figure-classification-route-correction-2026-12-11.md)。提示词调整后无需重启；已打开的弹窗可点击“刷新分类”或关闭后重新打开，读取新策略的持久化结果。


### SAR 表解析预览

当前分类已确认为 `SAR_Table` 且无需分类复核时，图表弹窗可展开“解析结果”。页面按需读取已保存的 Markdown，支持 Markdown 表格和 OXR 输出中的内嵌 HTML 表格。没有结果时显示暂无记录。预览标注为初步解析、待复核。

[OXR 调用脚本](../scripts/table_recognize.py) 产生的 `markdown.md` 可通过 API 导入。先取得该区域当前的 `job_id`、`block_ref` 和 `classification_id`，再计算实际提交给 OXR 的原图 SHA-256。以下命令以已填写的变量为例。

```bash
image_sha=$(sha256sum "$original_image" | cut -d' ' -f1)
endpoint="${api_base}/api/v1/documents/${document_id}/figure-classifications/results/${classification_id}/table-preview?job_id=${job_id}&block_ref=${block_ref}"
jq -n --arg ref "$image_sha" --rawfile markdown "$oxr_markdown_file" \
  --slurpfile oxr "$oxr_content_json" \
  '{source_image_blob_ref: $ref, markdown: $markdown, oxr: $oxr[0]}' |
  curl -fsS -H 'Content-Type: application/json' --data-binary @- "$endpoint"
```

同一地址使用 GET 返回已保存的 Markdown 和产物 ID，无结果时返回 `null`。来源过期、分类或原图不匹配时返回错误。预览沿用已有 Artifact 版本存储，重复导入同一份当前内容返回同一产物 ID。

`oxr_content_json` 指同一次调用生成的 `content.json`。只导入旧 Markdown 时可省略 `oxr`。若同时提供单图 OXR JSON，后端核对原图尺寸、按 IoU 匹配 `Chemical Structure` 块与 PDF 分子，然后把统一编号的结果保存并返回在 `content_list` 字段。匹配成功的结构块使用 PDF 分子的 `idx` 和 bbox。其他块按 OXR 顺序从该图的最大分子编号加一开始编号，保留原 bbox、内容和格式。统一结果中的块数组沿用原阅读顺序。

只接受双向唯一匹配。无法匹配的结构块通过 `molecule_links` 报告状态。目录重跑造成框或编号变化时，旧映射标为 `stale`，统一结果需重新导入两份文件生成。

图表解析结果写入已配置的本地文档目录和 MinIO。每份 PDF 下使用相同的 `figure_results/page-<页码>-region-<区域编号>/<artifact_id>/` 路径。页码从 1 开始，区域编号沿用界面上的编号。SAR 表导入会写出 `markdown.md`，有统一编号结果时同时写出 `content_list.json`。重复导入相同结果使用同一产物目录。任一存储写入失败时，重试同一导入可补齐文件。已有表格与流程图可用 `.venv/bin/drugpaper export-figure-results` 统一补写。
