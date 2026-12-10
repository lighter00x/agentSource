// pdf.js 初始化与文档实例缓存（worker 配置集中于此，全项目唯一入口）。
//
// 命令式 API（getDocument/render/destroy）按前端规划收敛在本文件与
// PdfViewerPanel/PdfPage 组件内；store 只保存 UI 状态与数据。
//
// 实例缓存：模块级 LRU Map，key = `${docId}#${variant}`，上限 4（两个文档 × 双 variant，
// 或一个文档的 merged/origin 双缓存即时切换）。blob 内容寻址 + immutable 缓存，
// 重新加载走浏览器 HTTP 缓存。

import * as pdfjsLib from "pdfjs-dist";
import type { PDFDocumentProxy } from "pdfjs-dist";
import workerUrl from "pdfjs-dist/build/pdf.worker.min.mjs?url";

pdfjsLib.GlobalWorkerOptions.workerSrc = workerUrl;

// 组件使用的结构化类型（duck）：只声明用到的成员。pdfjs-dist 的类带 #private
// nominal 字段，跨文件/跨推断边界（vue-tsc 的 props 推断）易出现结构不兼容报错；
// 本地接口完全避开该问题，且与官方类型保持结构兼容（loadPdf 返回值可直接赋给 PdfDocLike）。
export interface RenderTaskLike {
  cancel(): void;
  promise: Promise<void>;
}
export interface PdfPageLike {
  getTextContent(): Promise<{ items: Array<import("@/lib/mergedText").PdfTextItem | { type: string }> }>;
  getViewport(params: { scale: number }): {
    width: number; height: number;
    convertToViewportPoint(x: number, y: number): number[];
  };
  render(params: { canvasContext: CanvasRenderingContext2D; viewport: unknown }): RenderTaskLike;
}
export interface PdfDocLike {
  readonly numPages: number;
  getPage(pageNumber: number): Promise<PdfPageLike>;
}

const MAX_CACHED_DOCS = 4;
const docCache = new Map<string, PDFDocumentProxy>();

export type ViewerVariant = "merged" | "origin";

function cacheKey(docId: string, variant: ViewerVariant): string {
  return `${docId}#${variant}`;
}

/** 加载（或复用缓存的）PDF 文档实例。失败向上抛原始错误（面板转错误态）。 */
export async function loadPdf(url: string, docId: string, variant: ViewerVariant): Promise<PDFDocumentProxy> {
  const key = cacheKey(docId, variant);
  const hit = docCache.get(key);
  if (hit) {
    // LRU touch：移到末尾
    docCache.delete(key);
    docCache.set(key, hit);
    return hit;
  }
  const doc = await pdfjsLib.getDocument({
    url,
    // 图片密集的论文：避免大 canvas 在部分浏览器触发内存上限
    isEvalSupported: false,
  }).promise;
  docCache.set(key, doc);
  while (docCache.size > MAX_CACHED_DOCS) {
    const oldest = docCache.keys().next().value;
    if (oldest === undefined) break;
    const doc0 = docCache.get(oldest);
    docCache.delete(oldest);
    if (doc0 && doc0 !== doc) {
      await doc0.destroy().catch(() => undefined);
    }
  }
  return doc;
}

/** 释放指定文档的实例（关闭查看器时调用；重开走 HTTP 缓存重新加载）。 */
export function releasePdf(docId: string): void {
  for (const variant of ["merged", "origin"] as const) {
    const key = cacheKey(docId, variant);
    const doc = docCache.get(key);
    if (doc) {
      docCache.delete(key);
      void doc.destroy().catch(() => undefined);
    }
  }
}
