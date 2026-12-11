import type { FigureCategory, FigureClassificationDetail, FigureClassificationItem, FigureClassificationPage } from "@/types";

export const figureCategoryLabels: Record<FigureCategory, string> = {
  Synthetic_Scheme_Single: "单路线合成图",
  Synthetic_Scheme_Multi: "多路线合成图",
  SAR_Table: "构效关系表",
  Reported_Structures: "已知结构展示图",
  Molecular_Docking: "分子对接图",
  PROTAC_Architecture: "双功能分子架构图",
  Metabolic_Pathway: "代谢途径图",
  Pharmacophore_Model: "药效团模型",
  Property_Plot: "结构性质趋势图",
  Other: "其他类型",
};

export function classificationLabel(category: FigureCategory | null): string {
  return category === null ? "暂无法确定类型" : figureCategoryLabels[category] ?? "未知类型";
}

/** Match the current merged region and exact image version, never an original child or old layout. */
export function matchingClassification(
  page: FigureClassificationPage, layoutRef: string, blockRef: string, imageRef: string,
): FigureClassificationItem | null {
  if (page.no_full_job || page.layout_blob_ref !== layoutRef) return null;
  const matches = page.items.filter((item) => item.block_ref === blockRef && item.source_image_blob_ref === imageRef);
  return matches.length === 1 ? matches[0] : null;
}

export function currentClassificationDetail(
  detail: FigureClassificationDetail, page: FigureClassificationPage, item: FigureClassificationItem,
  layoutRef: string, blockRef: string, imageRef: string,
): boolean {
  if (!detail.is_current || detail.classification_id !== item.classification_id
    || page.layout_blob_ref !== layoutRef || item.block_ref !== blockRef || item.source_image_blob_ref !== imageRef) return false;
  // current_sources describes revalidated locations when an immutable result was reused.
  return detail.current_sources.some((s) => s.job_id === page.job_id && s.layout_blob_ref === layoutRef
    && (detail.current_sources_truncated || (s.block_ref === blockRef && s.source_image_blob_ref === imageRef)));
}
