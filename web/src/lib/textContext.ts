import type { TextContext } from "@/types";

export const MAX_TEXT_CONTEXT_CHARS = 32000;
export const MAX_TEXT_CONTEXTS = 16;
export function textContextKey(item: TextContext): string {
  return `${item.document_id}:${item.layout_blob_ref}:${item.source_page}:${item.source_block_number}`;
}
/** 不截断完整段落；超限明确提示。图片数量预算与文本独立。 */
export function textContextError(items: TextContext[]): string | null {
  if (items.length > MAX_TEXT_CONTEXTS) return "文本上下文最多添加16段";
  if (items.some((item) => !item.text.trim())) return "该区域没有可添加的文本";
  if (items.reduce((total, item) => total + item.text.length, 0) > MAX_TEXT_CONTEXT_CHARS) {
    return "文本上下文总计不能超过32000字符，请减少所选内容";
  }
  return null;
}
