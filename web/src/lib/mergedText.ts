// 空文本热区只通过原稿文字与已有合并文本的实际重叠关联，绝不按相邻位置盲猜。
import type { LayoutBlock, LayoutPage } from "@/types";

export interface PdfTextItem {
  str: string;
  transform: number[];
  width: number;
  height: number;
  hasEOL?: boolean;
}

/** PDF 坐标经 viewport 转到页面坐标，再按 layout 尺寸映射；缩放不参与。 */
export function regionText(
  items: PdfTextItem[],
  viewport: { width: number; height: number; convertToViewportPoint(x: number, y: number): number[] },
  size: [number, number],
  bbox: LayoutBlock["bbox"],
): string {
  if (size.some((v) => !Number.isFinite(v) || v <= 0) ||
      Math.abs((viewport.width / viewport.height) / (size[0] / size[1]) - 1) > 0.01) {
    throw new Error("原稿与版面尺寸不一致，无法确认合并文本来源");
  }
  return items.filter((item) => {
    const [x, y] = viewport.convertToViewportPoint(
      item.transform[4]! + item.width / 2, item.transform[5]! + item.height / 2,
    );
    const lx = x! * size[0] / viewport.width;
    const ly = y! * size[1] / viewport.height;
    return lx >= bbox[0] && lx <= bbox[2] && ly >= bbox[1] && ly <= bbox[3];
  }).map((item) => item.str + (item.hasEOL ? "\n" : " ")).join("");
}

function normalize(text: string): string {
  return text.replace(/\\[a-zA-Z]+\s*/g, "").normalize("NFKD").replace(/\p{M}/gu, "").toLowerCase().replace(/[^\p{L}\p{N}]/gu, "");
}

/** 同页前序与前一页候选：至少两个不重叠的24字符锚点，且覆盖40%，歧义拒绝。 */
export function findMergedTextSource(
  target: LayoutBlock, pages: LayoutPage[], physicalText: string,
): LayoutBlock | null {
  if (target.type !== "text" || target.text?.trim()) return null;
  const fragment = normalize(physicalText);
  if (fragment.length < 48) return null;
  const candidates = pages.filter((p) => p.page_idx >= target.page_idx - 1 && p.page_idx <= target.page_idx)
    .flatMap((p) => p.para_blocks)
    .filter((b) => b.type === "text" && !!b.text?.trim() &&
      (b.page_idx < target.page_idx || b.block_index < target.block_index));
  const scores = candidates.map((block) => {
    const text = normalize(block.text!);
    let covered = 0;
    for (let i = 0; i + 24 <= fragment.length;) {
      if (text.includes(fragment.slice(i, i + 24))) { covered += 24; i += 24; }
      else i++;
    }
    return { block, covered };
  }).filter((s) => s.covered >= 48 && s.covered / fragment.length >= 0.4)
    .sort((a, b) => b.covered - a.covered);
  if (!scores[0] || (scores[1] && scores[0].covered - scores[1].covered < 24)) return null;
  return scores[0].block;
}
