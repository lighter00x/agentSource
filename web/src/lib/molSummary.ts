// 分子上下文摘要生成（纯函数）：把"添加到会话上下文"的图表的分子识别结果转成
// context_note 文本，随消息发送（后端只拼接不解释；气泡展示保持用户原文）。
//
// 每图附页码、layout 合并块编号、稳定块引用与图像引用。分子参考按路径+blob 版本匹配；
// 合并块编号是归属编号，检测索引仅区分同块条目。无识别结果也保留图像身份。

import { formatLocation } from "@/lib/layout";
import type { MolecularFigure } from "@/types";

/** 待发送图表的取数来源（imgPath = 分子反查 key；page = 0-based 页码）。 */
export interface MoleculeNotePick {
  imgPath: string | null;
  page: number;
  blockNumber: number;
  blockRef: string;
  blobRef: string;
}

/**
 * 生成 context_note 文本。
 *
 * @param byImgPath 全部图表的反查索引（img_path → figure；store.moleculesByImgPath）
 * @param picks 本次随消息携带的图表（imgPath 为 null 的跳过：非图表来源无分子反查 key）
 * @returns 图像身份与分子参考；没有待发送文档图表时返回 null
 */
export function buildMoleculeContextNote(
  byImgPath: Map<string, MolecularFigure>,
  picks: MoleculeNotePick[],
): string | null {
  const segments: string[] = [];
  const seen = new Set<string>();
  for (const pick of picks) {
    if (!pick.imgPath) continue; // 非图表来源：如实跳过
    if (seen.has(pick.imgPath)) continue;
    seen.add(pick.imgPath);
    const figure = byImgPath.get(pick.imgPath);
    const identity = `${formatLocation(pick.page + 1, pick.blockNumber)}（内部引用 ${pick.blockRef}），图像引用 ${pick.blobRef}`;
    if (!figure || figure.blob_ref !== pick.blobRef) {
      segments.push(`${identity}：暂无与该图一致的分子识别参考。`);
      continue;
    }
    const text = figureSegment(figure, pick.page);
    segments.push(`${identity}：${text ?? "暂无成功识别的分子结构。"} 分子信息均归属区域 ${pick.blockNumber}；条目索引仅区分块内检测结果，机器识别需复核。用户可只说分子框号（例如框0），指本图内的检测索引，无需提供页码或内部引用。`);
  }
  return segments.length > 0 ? segments.join("\n\n") : null;
}

/** 单图一段：只收 recognized 分子；无则返回 null（外层仍保留该图身份）。段尾括注页码。 */
function figureSegment(figure: MolecularFigure, page: number): string | null {
  if (figure.molecules.length === 0) return null;
  const parts: string[] = [];
  for (const m of figure.molecules) {
    if (m.status !== "recognized") {
      parts.push(`分子框${m.index}（图内编号${m.index}），状态${m.status}，暂无识别结构`);
      continue;
    }
    // 后端契约：recognized 只保证 esmi 链非空，smi 可为 null → smiles 取 smi ?? esmi 兜底
    const smiles = m.smi ?? m.esmi;
    if (!smiles) continue; // 防御：结构文本全空不入摘要
    let piece = `分子框${m.index}（图内编号${m.index}），smiles为${smiles}`;
    if (m.markush === true && m.esmi) piece += `，esmi为${m.esmi}`;
    parts.push(piece);
  }
  if (parts.length === 0) return null;
  return `图内分子参考：${parts.join("，")}（该图位于文档第 ${page + 1} 页）`;
}


/** 聊天附件按当前文档中的精确blob身份匹配，歧义时不猜配。 */
export function chatFigureFor(figures: MolecularFigure[], blobRef: string): MolecularFigure | null {
  const matched = figures.filter((figure) => figure.blob_ref === blobRef);
  return matched.length === 1 ? matched[0]! : null;
}
