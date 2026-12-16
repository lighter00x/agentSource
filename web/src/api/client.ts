// 后端 REST API 封装。所有路径以 /api/v1 为前缀（开发期由 vite proxy 转发）。

import type {
  FigureClassificationPage,
  FigureClassificationDetail,
  RouteResultPage,
  Conversation,
  Document,
  DocumentMolecules,
  DocumentViewer,
  Message,
  TextContext,
  RunChildren,
  UploadedBlob,
  Workspace,
} from "@/types";

const BASE = "/api/v1";

export class ApiError extends Error {
  code: string;
  status: number;
  constructor(status: number, code: string, message: string) {
    super(message);
    this.status = status;
    this.code = code;
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${BASE}${path}`, init);
  if (res.status === 204) {
    return undefined as T;
  }
  const body = await res.json().catch(() => null);
  if (!res.ok) {
    const err = (body as { error?: { code?: string; message?: string } } | null)?.error;
    throw new ApiError(res.status, err?.code ?? "HTTP_ERROR", err?.message ?? `HTTP ${res.status}`);
  }
  return body as T;
}

function jsonInit(method: string, payload: unknown): RequestInit {
  return {
    method,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  };
}

// ---------------- Workspaces

export function createWorkspace(documentId: string, conversationId: string | null): Promise<Workspace & { created: boolean }> {
  return request("/workspaces", jsonInit("POST", { document_id: documentId, conversation_id: conversationId }));
}

export function listWorkspaces(): Promise<{ workspaces: Workspace[] }> {
  return request("/workspaces");
}

export function getWorkspace(id: string): Promise<Workspace> {
  return request(`/workspaces/${id}`);
}

export function renameWorkspace(id: string, title: string): Promise<Workspace> {
  return request(`/workspaces/${id}`, jsonInit("PATCH", { title }));
}

export async function deleteWorkspace(id: string): Promise<void> {
  await request(`/workspaces/${id}`, { method: "DELETE" });
}

// ---------------- Conversations

export function createConversation(workspaceId: string | null, title?: string | null): Promise<Conversation> {
  return request("/conversations", jsonInit("POST", { workspace_id: workspaceId, title: title ?? null }));
}

export function listConversations(limit = 200): Promise<{ conversations: Conversation[] }> {
  return request(`/conversations?limit=${limit}`);
}

export function getConversation(id: string): Promise<Conversation> {
  return request(`/conversations/${id}`);
}

export function renameConversation(id: string, title: string): Promise<Conversation> {
  return request(`/conversations/${id}`, jsonInit("PATCH", { title }));
}

export async function deleteConversation(id: string): Promise<void> {
  await request(`/conversations/${id}`, { method: "DELETE" });
}

export function listMessages(conversationId: string, limit = 200): Promise<{ messages: Message[] }> {
  return request(`/conversations/${conversationId}/messages?limit=${limit}`);
}

export function sendMessage(conversationId: string, content: string, imageBlobRefs: string[], textContexts: TextContext[] = []): Promise<{ user_message: Message; assistant_message: Message }> {
  return request(`/conversations/${conversationId}/messages`, jsonInit("POST", { content, image_blob_refs: imageBlobRefs, text_contexts: textContexts }));
}

export function cancelConversation(conversationId: string): Promise<{ cancelled: boolean; running: boolean }> {
  return request(`/conversations/${conversationId}/cancel`, { method: "POST" });
}

// ---------------- Documents

export function uploadDocument(file: File): Promise<Document & { created: boolean }> {
  const form = new FormData();
  form.append("file", file);
  return request("/documents", { method: "POST", body: form });
}

export function getDocument(id: string): Promise<Document> {
  return request(`/documents/${id}`);
}

export function parseDocument(id: string): Promise<Document> {
  return request(`/documents/${id}/parse`, { method: "POST" });
}

export function getDocumentViewer(id: string): Promise<DocumentViewer> {
  return request(`/documents/${id}/viewer`);
}

export function getDocumentMolecules(id: string): Promise<DocumentMolecules> {
  return request(`/documents/${id}/molecules`);
}

/** 手动重跑分子流水线；202 → running；409：ALREADY_RUNNING / NOT_PARSED / MOLECULAR_SERVICES_UNCONFIGURED。 */
export function rerunMolecules(id: string): Promise<{ document_id: string; molecular_status: string }> {
  return request(`/documents/${id}/molecules/rerun`, { method: "POST" });
}

// ---------------- Runs（探索子运行回看）

/** GET /runs/{run_id}/children：该 run 的探索子运行树（步骤摘要 + 最终 findings）。
 * 无探索或已清理 → explorations: []；不存在/跨用户 → 404（ApiError RUN_NOT_FOUND）。 */
export function getRunChildren(runId: string): Promise<RunChildren> {
  return request(`/runs/${runId}/children`);
}

// ---------------- Blobs

export async function uploadImage(file: File): Promise<UploadedBlob> {
  const res = await fetch(`${BASE}/blobs`, {
    method: "POST",
    headers: { "Content-Type": file.type || "application/octet-stream" },
    body: file,
  });
  const body = await res.json().catch(() => null);
  if (!res.ok) {
    const err = (body as { error?: { code?: string; message?: string } } | null)?.error;
    throw new ApiError(res.status, err?.code ?? "HTTP_ERROR", err?.message ?? `HTTP ${res.status}`);
  }
  return body as UploadedBlob;
}

export function blobUrl(ref: string): string {
  return `${BASE}/blobs/${ref}`;
}

// Final delivery only: reading never starts a model or extraction job.
export function getRouteResult(documentId: string, blockRef: string, signal?: AbortSignal): Promise<RouteResultPage> {
  const query = new URLSearchParams({ block_ref: blockRef });
  return request(`/documents/${encodeURIComponent(documentId)}/route-result?${query}`, { signal });
}

export function getRouteArtifact(artifactId: string, signal?: AbortSignal): Promise<RouteResultPage> {
  return request(`/route-graphs/${encodeURIComponent(artifactId)}`, { signal });
}

export function getSarTablePreview(
  documentId: string,
  classificationId: string,
  source: { job_id: string; block_ref: string },
  signal: AbortSignal,
): Promise<{ artifact_id: string; markdown: string } | null> {
  const query = new URLSearchParams({ job_id: source.job_id, block_ref: source.block_ref });
  return request(
    `/documents/${encodeURIComponent(documentId)}/figure-classifications/results/${encodeURIComponent(classificationId)}/table-preview?${query}`,
    { signal },
  );
}


// ---------------- 合并图表分类（只读，不触发模型调用）
export function getFigureClassification(documentId: string, blockRef: string, signal?: AbortSignal): Promise<FigureClassificationPage> {
  const query = new URLSearchParams({ block_ref: blockRef, limit: "1" });
  return request(`/documents/${encodeURIComponent(documentId)}/figure-classifications?${query}`, { signal });
}

export function inspectFigureClassification(documentId: string, classificationId: string, jobId: string, blockRef: string, signal?: AbortSignal): Promise<FigureClassificationDetail> {
  const query = new URLSearchParams({ job_id: jobId, block_ref: blockRef });
  return request(`/documents/${encodeURIComponent(documentId)}/figure-classifications/results/${encodeURIComponent(classificationId)}?${query}`, { signal });
}
