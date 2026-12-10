// markdown-it 单例：Agent 回答和块 OCR 文本弹窗共用。
//
// 安全约束（前端规划 §4）：OCR 文本按不可信输入处理——html:false（不内嵌原始 HTML）、
// linkify:false（不以内容猜测链接），杜绝注入。LaTeX 片段无 $ 定界符，v1 原样显示（KaTeX 为后续增强）。

import MarkdownIt from "markdown-it";

export const md = new MarkdownIt({ html: false, linkify: false });
