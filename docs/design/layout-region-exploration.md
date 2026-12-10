# 页面区域与分子编号契约（2026-12-09）

## 权威来源

页面只读取 layout.json 的 para_blocks 顶层合并块；优先使用 confirmed_index，从0开始。
没有 confirmed_index 的旧格式使用该块在 para_blocks 中的原始索引。无效 bbox 不渲染但不使后续编号前移。
有效合并块即使没有 OCR 文本也保留。sub_blocks、img_caption 等只供文本内容展示，不生成独立热区。
用户页码仍从1开始，内部 page_idx 从0开始。blk:page:index 的 index 就是上述合并块编号。

分子权威结果保存在 documents.molecular_result JSON，层次为 figures → molecules。
figures.index 是图表流水线处理序号，不是区域编号。通过完整 img_path 和 blob_ref 匹配图表。
molecules[].index 是该图内分子检测索引，从0开始；bbox 是原图像素坐标，smi/esmi 是已有识别参考。
前端、模型所看图像、上下文摘要和 annotation_label 均直接使用该 index（0、1、2），不加1、不拼区域前缀。
不同图内编号可以重复，由用户已选图像自动提供归属；多图同号且无法区分时才询问哪张图。

## 工作流程

用户选图后只说分子框号。前端自动带入图像引用、页面与合并区域编号和所有已有分子框状态。
主 Agent 从选图上下文或相关历史确定任务，再派发子 Agent；不要求用户输入 blk 或页码。
render_pages(single) 在干净 origin.pdf 上按上述编号绘制合并块，不使用嵌有旧框的 merged.pdf。
inspect_layout_block 可接内部 block_ref，或成对的 page_number（1-based）、block_number（0-based）。
两种定位同时给出时必须一致。工具按真实编号查找块，不把编号当作过滤后数组位置。
选定图表后复用已存分子 bbox/index 绘制标注图，数据按 molecule_offset/limit 分页，框号不随分页变化。
结果通过 context_image=true 和合法 image 描述自动进入下一轮模型上下文，refs 必须包含该图像。
前端过程卡片显示同一图像，可点击放大；点击区域来源打开右侧对应区域。

## 一致性和失败语义

图像尺寸、bbox、重复或非法 confirmed_index、图像版本不符均显式处理；不猜配其他图的分子数据。
没有分子结果时返回原图和实际状态，不伪造检测框或结构。识别失败框保留 index 和失败状态。
Python 与 TypeScript 共用样例验证原始编号、有效空文本块和不展开子元素；无效块不压缩后续编号。
图像字节不进 checkpoint，工具追踪参数保留对象并由 tracer 有界摘要，旧 repr 参数安全兼容。

## 运行边界

默认直接复用同图同版本的已有识别结果并注明机器识别来源，不要求每轮重做。缺失或用户明确要求重做时，explorer 已开放 crop_image_regions，可结合条件开放的 detect_molecules / recognize_molecules 完成检测、裁剪、识别；有可用框或裁剪图时仅补缺失步骤。使用 source_blob_ref 原图，按 bbox 对齐旧框号；按需结果不自动写回 documents.molecular_result。未开放工具或执行失败时明确报告；用户要求不重做时仍遵守。结构字符串不等同独立化学验证。
旧测试会话中的位置引用按此前编号规则生成，不能作为新编号示例；更新后需刷新查看器并重新选图。

渲染实检补充：para_blocks中仍可能保留合并前条目；confirmed_index为null或belong_to非空的条目不参与画框。真实17页已逐页对照验证，不能仅依据是否位于para_blocks顶层判断已合并。


## 空正文区域的前端展示（2026-12-10，已接入）

解析字段保持不变。点击text为空的正文区域时，使用当前原稿PDF的文字项按bbox提取物理片段，再与同页前序及前一页的非空正文比较。至少两个不重叠24字符锚点、覆盖40%、最优候选领先次候选24字符时关联；否则明确无法确认。显示完整来源文本和起始页/区域，复制相同原文，不修改热区身份及layout数据。异步读取带过期结果防护。扫描PDF无文字层、数学片段过短或合并跨度超出候选范围时不猜配；后端检索和选块工具返回保持原有语义。

验收补充：真实Chromium逐一验证示例全部16个空正文热区，均能展示并复制对应完整文本（含第13页含LaTeX的续接片段）；快速切换无串扰，无浏览器运行异常。
