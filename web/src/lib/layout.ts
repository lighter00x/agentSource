// layout.json（MinerU 版面识别产物）解析：类型、容错解析、按页索引与块分类。
//
// 坐标系事实（后端设计文档 §2.2 核验）：layout.json 的 page_size 与 merged.pdf
// MediaBox 同源（PDF 点、左上原点），bbox × 渲染 scale 即热区层 CSS 坐标。

import type { LayoutBlock, LayoutPage } from "@/types";

// 内容寻址 → 同一 url 的 layout 永不变；重开查看器时命中缓存秒开。上限防内存无界。
const layoutCache = new Map<string, LayoutPage[]>();
const MAX_CACHED_LAYOUTS = 4;

/** 解析后的 layout.json 顶层就是页数组。 */
export async function fetchLayout(url: string): Promise<LayoutPage[]> {
  const hit = layoutCache.get(url);
  if (hit) return hit;
  const res = await fetch(url);
  if (!res.ok) {
    throw new Error(`layout.json 下载失败：HTTP ${res.status}`);
  }
  let raw: unknown;
  try {
    raw = await res.json();
  } catch (e) {
    throw new Error("layout.json 不是合法 JSON");
  }
  const pages = parseLayout(raw);
  if (layoutCache.size >= MAX_CACHED_LAYOUTS) {
    const oldest = layoutCache.keys().next().value;
    if (oldest !== undefined) layoutCache.delete(oldest);
  }
  layoutCache.set(url, pages);
  return pages;
}

function isBBox(v: unknown): v is [number, number, number, number] {
  return (
    Array.isArray(v) &&
    v.length === 4 &&
    v.every((n) => typeof n === "number" && Number.isFinite(n))
  );
}

/** 容错解析：坏页/坏块跳过（未知块类型也保留——弹窗按类型徽标展示）；顶层非数组显式报错。
 * 只渲染顶层合并块，直接使用confirmed_index，缺失时使用原始数组索引；
 * 有效空文本块也保留，不展开内部子元素、不压缩后续编号。 */
export function parseLayout(raw: unknown): LayoutPage[] {
  if (!Array.isArray(raw)) {
    throw new Error("layout.json 顶层不是数组");
  }
  const pages: LayoutPage[] = [];
  for (const p of raw) {
    if (typeof p !== "object" || p === null) continue;
    const page = p as Record<string, unknown>;
    if (typeof page.page_idx !== "number" || !Array.isArray(page.para_blocks)) continue;
    const size = Array.isArray(page.page_size) && isBBoxLike(page.page_size) ? page.page_size : null;
    const blocks: LayoutBlock[] = [];
    for (const [rawIndex, b] of page.para_blocks.entries()) {
      if (typeof b !== "object" || b === null) continue;
      const block = b as Record<string, unknown>;
      if (typeof block.type !== "string" || !isBBox(block.bbox)) continue;
      if (("confirmed_index" in block && block.confirmed_index === null) || block.belong_to != null) continue;
      const index = typeof block.confirmed_index === "number" ? block.confirmed_index : rawIndex;
      if (!Number.isInteger(index) || index < 0 || blocks.some((b) => b.block_index === index)) throw new Error("合并块 confirmed_index 无效或重复");
      blocks.push(normalizeBlock(block, page.page_idx, block.type, index));
    }
    pages.push({ page_idx: page.page_idx, page_size: size ?? [0, 0], para_blocks: blocks });
  }
  pages.sort((a, b) => a.page_idx - b.page_idx);
  return pages;
}

function isBBoxLike(v: unknown): v is [number, number] {
  return Array.isArray(v) && v.length === 2 && v.every((n) => typeof n === "number");
}

function str(v: unknown): string | undefined {
  return typeof v === "string" && v.length > 0 ? v : undefined;
}

function normalizeBlock(b: Record<string, unknown>, pageIdx: number, type: string, blockIndex: number): LayoutBlock {
  const sub = Array.isArray(b.sub_blocks)
    ? (b.sub_blocks as unknown[])
        .filter((s): s is Record<string, unknown> => typeof s === "object" && s !== null)
        .map((s) => ({ type: String(s.type ?? ""), text: str(s.text) }))
        .filter((s) => s.type || s.text)
    : undefined;
  return {
    type,
    block_index: blockIndex,
    bbox: b.bbox as [number, number, number, number],
    page_idx: pageIdx,
    text: str(b.text),
    title_level: typeof b.title_level === "number" ? b.title_level : undefined,
    img_path: str(b.img_path),
    merged_img_path: str(b.merged_img_path),
    caption_text: str(b.caption_text),
    footnote_text: str(b.footnote_text),
    sub_blocks: sub,
  };
}

/** 图像/表格块（无 OCR 文本；点击弹图片，右键可加入会话上下文）。 */
export function isFigureBlock(b: LayoutBlock): boolean {
  return b.type === "image_body" || b.type === "table_body";
}

/** 文本类块（title/text/list 等，有 OCR text）。 */
export function isTextBlock(b: LayoutBlock): boolean {
  return !isFigureBlock(b) && typeof b.text === "string";
}

/** 图表块图片解析顺序：merged_img_path（成图）优先，无则回退 img_path（中间产物）。 */
export function figureImagePath(b: LayoutBlock): string | null {
  return b.merged_img_path ?? b.img_path ?? null;
}

/** 按 page_idx 建索引：页号 → 块列表（页号不存在返回空数组）。 */
export function blocksByPage(pages: LayoutPage[]): Map<number, LayoutBlock[]> {
  const map = new Map<number, LayoutBlock[]>();
  for (const p of pages) {
    map.set(p.page_idx, p.para_blocks);
  }
  return map;
}

// ---------------- 引用格式化（citations / 探索 findings 的 ref → 人类可定位形式）
//
// 编号语义（与后端 tools.py 对齐，勿改）：
// - `blk:{page}:{i}`：page = 0-based 页号；i = 该页 **para_blocks（合并块）** 的页内索引
//   （search_layout 对 para_blocks enumerate 生成，tools.py:436）——与查看器热区层
//   v-for 同一数组，查看器角标显示 i+1，两边一致；
// - `page:{n}`：0-based 页号（探索 findings 的页面引用）；
// - `seg_{n}`：merged.md 文本切段的全局段落序号（search_document）——切段在 md 文本层，
//   结构上无页码/块信息，如实显示段落号，不虚构定位；
// - `sha256:…`：BlobStore 图像引用。
// 页码1-based、区域号0-based：blk:1:1 →「第 2 页 · 区域 1」。

export function formatLocation(pageNumber: number, blockNumber: number): string {
  return `第 ${pageNumber} 页 · 区域 ${blockNumber}`;
}

export function parseBlockRef(ref: string): { pageIdx: number; blockIndex: number } | null {
  const match = /^blk:(\d+):(\d+)$/.exec(ref);
  if (!match) return null;
  const pageIdx = Number(match[1]), blockIndex = Number(match[2]);
  return Number.isSafeInteger(pageIdx) && Number.isSafeInteger(blockIndex) ? { pageIdx, blockIndex } : null;
}

const BLK_RE = /^blk:(\d+):(\d+)$/;
const PAGE_RE = /^page:(\d+)$/;
const SEG_RE = /^seg_(\d+)$/;
const SHA_RE = /^sha256:[0-9a-f]+$/;

/** 引用 ref → 可读定位文本（悬停保留原始 ref 供排查；块编号与查看器及 Agent 页面标注一致）。 */
export function formatRef(ref: string): string {
  const blk = ref.match(BLK_RE);
  if (blk) return formatLocation(Number(blk[1]) + 1, Number(blk[2]));
  const page = ref.match(PAGE_RE);
  if (page) return `第 ${Number(page[1]) + 1} 页`;
  const seg = ref.match(SEG_RE);
  if (seg) return `检索段落 ${Number(seg[1]) + 1}`;
  if (SHA_RE.test(ref)) return `图像 ${ref.slice(0, 19)}…`;
  return ref;
}

/** formatRef 结果是否已含页码（blk:/page:）——调用方据此决定是否用 pageIdx 补充。 */
export function refHasPage(ref: string): boolean {
  return BLK_RE.test(ref) || PAGE_RE.test(ref);
}

// ---------------- 自由文本内联引用普适可读化
//
// 模型按系统指引在回答/结论/思考文本里写的机器引用（含自己发明的括注形式）统一转为
// 人类可读定位。替换**幂等**（结果不再匹配任何模式），顺序：组合括注（整段吞掉）→
// 散置 token → 冗余页码注释。quote（论文原文摘录）与工具结果 JSON 不在此列（原样）。

/** 自由文本内的机器引用 → 可读形式（citations/结论/思考流/模型轮文本等通用）。 */
export function humanizeRefs(text: string): string {
  return text
    // 组合括注：（blk:1:1，PDF第2页/0起始页1）→ [第 2 页 · 块 2]（整段替换，避免残留后半）
    .replace(/[(（]\s*blk:(\d+):(\d+)\s*[，,][^)）]*[)）]/g, (_m, p: string, i: string) => `[${formatLocation(Number(p) + 1, Number(i))}]`)
    // 散置块引用：blk:1:1 → [第 2 页 · 块 2]
    .replace(/blk:(\d+):(\d+)/g, (_m, p: string, i: string) => `[${formatLocation(Number(p) + 1, Number(i))}]`)
    // 页面引用：page:5 → [第 6 页]
    .replace(/\bpage:(\d+)\b/g, (_m, n: string) => `[第 ${Number(n) + 1} 页]`)
    // 段落引用：seg_11 → [检索段落 12]
    .replace(/\bseg_(\d+)\b/g, (_m, n: string) => `[检索段落 ${Number(n) + 1}]`)
    // 冗余页码注释：PDF第2页/0起始页1 → PDF第2页
    .replace(/PDF第(\d+)页\s*\/\s*0起始页\d+/g, (_m, n: string) => `PDF第${n}页`);
}


/** 合并块详情只补充尚未在主字段展示的子块文字，避免重复图注/脚注。 */
export function blockSubTexts(block: LayoutBlock): Array<{ type: string; text: string }> {
  const normalize = (text: string) => text.replace(/\s+/g, " ").trim();
  const seen = new Set([block.text, block.caption_text, block.footnote_text].filter((s): s is string => !!s).map(normalize));
  const result: Array<{ type: string; text: string }> = [];
  for (const sub of block.sub_blocks ?? []) {
    if (!sub.text) continue;
    const key = normalize(sub.text);
    if (!key || seen.has(key)) continue;
    seen.add(key);
    result.push({ type: sub.type, text: sub.text });
  }
  return result;
}
