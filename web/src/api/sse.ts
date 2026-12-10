// SSE 消费：fetch + ReadableStream 解析（EventSource 不支持 POST 与自定义头）。
// 事件帧格式：`event: <name>\ndata: <json>\n\n`；409 等错误在流开始前以普通 JSON 返回。

import type { SseEvent, TextContext } from "@/types";
import { ApiError } from "./client";

export interface SseHandlers {
  onEvent: (ev: SseEvent) => void;
  signal?: AbortSignal;
}

export async function streamMessages(
  conversationId: string,
  content: string,
  imageBlobRefs: string[],
  handlers: SseHandlers,
  contextNote?: string | null,
  textContexts: TextContext[] = [],
): Promise<void> {
  const body: Record<string, unknown> = { content, image_blob_refs: imageBlobRefs };
  if (textContexts.length) body.text_contexts = textContexts;
  if (contextNote) body.context_note = contextNote; // 后端拼接进模型输入；messages 表落库保持用户原文
  const res = await fetch(`/api/v1/conversations/${conversationId}/messages`, {
    method: "POST",
    headers: { "Content-Type": "application/json", Accept: "text/event-stream" },
    body: JSON.stringify(body),
    signal: handlers.signal,
  });
  // 409 / 404 / 422 在流开始前以 JSON 错误体返回
  if (!res.ok || !(res.headers.get("content-type") ?? "").startsWith("text/event-stream")) {
    const body = await res.json().catch(() => null);
    const err = (body as { error?: { code?: string; message?: string } } | null)?.error;
    throw new ApiError(res.status, err?.code ?? "HTTP_ERROR", err?.message ?? `HTTP ${res.status}`);
  }
  const reader = res.body!.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    // 按空行分帧
    let sep: number;
    while ((sep = buffer.indexOf("\n\n")) !== -1) {
      const frame = buffer.slice(0, sep);
      buffer = buffer.slice(sep + 2);
      const ev = parseFrame(frame);
      if (ev) {
        handlers.onEvent(ev);
      }
    }
  }
}

function parseFrame(frame: string): SseEvent | null {
  let event = "message";
  let data = "";
  for (const line of frame.split("\n")) {
    if (line.startsWith("event: ")) {
      event = line.slice(7).trim();
    } else if (line.startsWith("data: ")) {
      data = line.slice(6);
    }
  }
  if (!data) return null;
  const parsed = JSON.parse(data);
  return { event, data: parsed } as SseEvent;
}
