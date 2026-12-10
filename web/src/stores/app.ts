// 全局状态：侧边栏（任务树 / 普通会话）、当前会话消息、发送与流式状态、升级与解析轮询、
// 文档查看器（右栏 PDF 面板）与图表块上下文附件。

import { defineStore } from "pinia";
import { computed, ref, watch } from "vue";

import * as api from "@/api/client";
import { streamMessages } from "@/api/sse";
import type { AgentFlowStep, ExplorationState } from "@/lib/exploration";
import { runChildrenToAgentFlow } from "@/lib/exploration";
import { figureImagePath, fetchLayout, isFigureBlock, parseBlockRef, formatRef } from "@/lib/layout";
import { buildMoleculeContextNote } from "@/lib/molSummary";
import { textContextError, textContextKey } from "@/lib/textContext";
import { releasePdf } from "@/lib/pdf";
import type {
  TextContext,
  Conversation,
  Document,
  DocumentMolecules,
  DocumentViewer,
  LayoutBlock,
  LayoutPage,
  Message,
  MolecularFigure,
  SseEvent,
  Workspace,
} from "@/types";

export interface StreamingState {
  active: boolean;
  assistantMessageId: string | null;
  text: string;
  toolCalls: Array<{ call_id: string; name: string; args_summary: string; ok: boolean | null }>;
  /** 探索子 agent 过程区块（explore.* 事件驱动；按 explore_id 区分多轮探索）。 */
  explorations: ExplorationState[];
}

/** 右键/弹窗加入待发送队列的文档图像（image_blob_refs 与本地附件共用后端 16 上限）。 */
export interface ContextPick {
  blob_ref: string;
  name: string;
  caption: string | null;
  page: number;
  blockType: string;
  blockNumber: number;
  blockRef: string;
  /** 图表的 merged_img_path / img_path——分子反查 key（非图表来源为 null）。 */
  imgPath: string | null;
}

export type ViewerVariant = "merged" | "origin";

export interface SelectedBlock {
  block: LayoutBlock;
  page: number;
}

// 后端 SendMessageRequest.image_blob_refs 的 max_length（超限 422）
const MAX_IMAGE_REFS = 16;

// 查看器右栏宽度（拖拽分栏）：localStorage 持久化键与边界
const VIEWER_WIDTH_KEY = "drugpaper.viewerWidth";
const VIEWER_WIDTH_MIN = 300;
const VIEWER_WIDTH_MAX = 960;
// 聊天区保底宽度：拖拽 clamp 时保证中间栏不可被压没
const CHAT_MIN_WIDTH = 320;

function clampViewerWidth(w: number): number {
  const sidebar = window.innerWidth <= 760 ? 224 : 286;
  const max = Math.min(VIEWER_WIDTH_MAX, window.innerWidth - sidebar - CHAT_MIN_WIDTH);
  return Math.round(Math.min(Math.max(VIEWER_WIDTH_MIN, w), Math.max(VIEWER_WIDTH_MIN, max)));
}

export const useAppStore = defineStore("app", () => {
  // ---------------- 侧边栏数据
  const workspaces = ref<Workspace[]>([]);
  const plainConversations = ref<Conversation[]>([]);
  const expandedWorkspaces = ref<Set<string>>(new Set());
  const workspaceConversations = ref<Map<string, Conversation[]>>(new Map());

  const sidebarLoading = ref(false);
  const sidebarError = ref<string | null>(null);

  async function loadSidebar(): Promise<void> {
    sidebarLoading.value = true;
    sidebarError.value = null;
    try {
      const [{ workspaces: ws }, { conversations: all }] = await Promise.all([
        api.listWorkspaces(),
        api.listConversations(),
      ]);
      workspaces.value = ws;
      workspaceConversations.value = new Map(ws.map((w) => [w.id, []]));
      plainConversations.value = [];
      for (const conv of all) {
        if (conv.workspace_id === null) {
          plainConversations.value.push(conv);
        } else {
          const list = workspaceConversations.value.get(conv.workspace_id);
          if (list) list.push(conv);
        }
      }
      // 任务会话数以真实数据为准
      for (const w of workspaces.value) {
        w.conversation_count = (workspaceConversations.value.get(w.id) ?? []).length;
      }
    } catch (e) {
      sidebarError.value = e instanceof Error ? e.message : "加载失败";
    } finally {
      sidebarLoading.value = false;
    }
  }

  function addPlainConversation(conv: Conversation): void {
    if (conv.workspace_id === null) {
      plainConversations.value.unshift(conv);
    }
  }

  function moveConversationToWorkspace(convId: string, wsId: string): void {
    const idx = plainConversations.value.findIndex((c) => c.id === convId);
    if (idx !== -1) {
      const [conv] = plainConversations.value.splice(idx, 1);
      conv.workspace_id = wsId;
      const list = workspaceConversations.value.get(wsId) ?? [];
      list.unshift(conv);
      workspaceConversations.value.set(wsId, list);
    }
  }

  function removeConversation(convId: string): void {
    const idx = plainConversations.value.findIndex((c) => c.id === convId);
    if (idx !== -1) {
      plainConversations.value.splice(idx, 1);
      return;
    }
    for (const [wsId, list] of workspaceConversations.value) {
      const i = list.findIndex((c) => c.id === convId);
      if (i !== -1) {
        list.splice(i, 1);
        workspaceConversations.value.set(wsId, list);
        return;
      }
    }
  }

  function updateConversationTitle(convId: string, title: string): void {
    const conv = plainConversations.value.find((c) => c.id === convId);
    if (conv) conv.title = title;
    for (const list of workspaceConversations.value.values()) {
      const c = list.find((x) => x.id === convId);
      if (c) c.title = title;
    }
  }

  function toggleWorkspace(id: string): void {
    const s = expandedWorkspaces.value;
    if (s.has(id)) s.delete(id);
    else s.add(id);
  }

  // ---------------- 当前会话与消息
  const currentConversationId = ref<string | null>(null);
  const messages = ref<Message[]>([]);
  const messagesLoading = ref(false);

  const currentConversation = computed(() => {
    if (!currentConversationId.value) return null;
    const inPlain = plainConversations.value.find((c) => c.id === currentConversationId.value);
    if (inPlain) return inPlain;
    for (const list of workspaceConversations.value.values()) {
      const c = list.find((x) => x.id === currentConversationId.value);
      if (c) return c;
    }
    return null;
  });

  const currentWorkspace = computed<Workspace | null>(() => {
    const conv = currentConversation.value;
    if (!conv?.workspace_id) return null;
    return workspaces.value.find((w) => w.id === conv.workspace_id) ?? null;
  });

  let openSeq = 0;

  async function openConversation(id: string): Promise<void> {
    const seq = ++openSeq;
    currentConversationId.value = id;
    messagesLoading.value = true;
    try {
      const { messages: msgs } = await api.listMessages(id);
      if (seq !== openSeq) return; // 用户已切到其他会话，丢弃过期响应
      messages.value = msgs;
    } finally {
      if (seq === openSeq) messagesLoading.value = false;
    }
  }

  async function refreshMessages(): Promise<void> {
    if (!currentConversationId.value) return;
    const convId = currentConversationId.value;
    const { messages: msgs } = await api.listMessages(convId);
    if (convId !== currentConversationId.value) return; // 已切换会话，丢弃
    messages.value = msgs;
  }

  // ---------------- 发送（SSE）
  const streaming = ref<StreamingState>({ active: false, assistantMessageId: null, text: "", toolCalls: [], explorations: [] });
  let abortController: AbortController | null = null;

  const busy = computed(() => streaming.value.active);

  async function send(content: string, imageBlobRefs: string[]): Promise<void> {
    const convId = currentConversationId.value;
    if (!convId || streaming.value.active) return;
    const textContexts = textContextPicks.value.map((item) => ({ ...item }));
    streaming.value = { active: true, assistantMessageId: null, text: "", toolCalls: [], explorations: [] };
    abortController = new AbortController();
    // 乐观渲染用户消息
    const optimistic: Message = {
      id: `optimistic-${Date.now()}`,
      role: "user",
      content,
      image_blob_refs: imageBlobRefs,
      text_contexts: textContexts,
      citations: [],
      run_id: null,
      status: "complete",
      error: null,
      created_at: new Date().toISOString(),
    };
    messages.value.push(optimistic);
    let streamFailed = false;
    // 分子摘要：待发送 chips 生成 context_note（每图段尾括注页码；无 recognized 分子 → null）
    const contextNote = buildMoleculeContextNote(
      moleculesByImgPath.value,
      contextPicks.value.map((p) => ({ imgPath: p.imgPath, page: p.page, blockNumber: p.blockNumber, blockRef: p.blockRef, blobRef: p.blob_ref })),
    );
    try {
      await streamMessages(convId, content, imageBlobRefs, {
        signal: abortController.signal,
        onEvent: (ev: SseEvent) => {
          if (ev.event === "error") streamFailed = true;
          handleSse(ev, optimistic);
        },
      }, contextNote, textContexts);
      // 发送成功（流正常结束且无 error 事件）→ 清空文档上下文 chips；失败/取消保留（可重试）
      if (!streamFailed) clearContextPicks();
    } catch (e) {
      if ((e as Error).name === "AbortError") {
        // 用户停止：后端 cancel → SSE 生成器 finally 异步落库；稍等再读终态
        await new Promise((r) => setTimeout(r, 500));
        await refreshMessages();
      } else {
        // 409 等错误：回滚乐观消息并提示
        messages.value = messages.value.filter((m) => m !== optimistic);
        throw e;
      }
    } finally {
      streaming.value = { active: false, assistantMessageId: null, text: "", toolCalls: [], explorations: [] };
      abortController = null;
      // 会话标题可能已被后端更新（首条消息前 30 字）
      try {
        const conv = await api.getConversation(convId);
        updateConversationTitle(convId, conv.title);
      } catch {
        /* 忽略 */
      }
    }
  }

  function handleSse(ev: SseEvent, optimistic: Message): void {
    switch (ev.event) {
      case "message.start": {
        streaming.value.assistantMessageId = ev.data.assistant_message_id;
        optimistic.id = ev.data.user_message_id;
        break;
      }
      case "token": {
        streaming.value.text += ev.data.delta;
        break;
      }
      case "tool.start": {
        streaming.value.toolCalls.push({
          call_id: ev.data.call_id,
          name: ev.data.name,
          args_summary: ev.data.args_summary,
          ok: null,
        });
        break;
      }
      case "tool.end": {
        const tc = streaming.value.toolCalls.find((t) => t.call_id === ev.data.call_id);
        if (tc) tc.ok = ev.data.ok;
        break;
      }
      case "explore.start": {
        if (!streaming.value.explorations.some((e) => e.explore_id === ev.data.explore_id)) {
          // 关联宿主：最近一个进行中的 explore_document 主级工具调用
          // （时序保证：主级 tool.start(explore_document) 先于 explore.start 到达）
          const host = [...streaming.value.toolCalls]
            .reverse()
            .find((t) => t.ok === null && t.name === "explore_document");
          streaming.value.explorations.push({
            explore_id: ev.data.explore_id,
            query: ev.data.query,
            text: "",
            steps: [],
            conclusion: null,
            ok: null,
            stepCount: null,
            error: null,
            hostCallId: host?.call_id ?? null,
          });
        }
        break;
      }
      case "explore.token": {
        const ex = streaming.value.explorations.find((e) => e.explore_id === ev.data.explore_id);
        if (ex) ex.text += ev.data.delta;
        break;
      }
      case "explore.tool.start": {
        const ex = streaming.value.explorations.find((e) => e.explore_id === ev.data.explore_id);
        if (ex) {
          ex.steps.push({
            call_id: ev.data.call_id,
            name: ev.data.name,
            args_summary: ev.data.args_summary,
            ok: null,
          });
        }
        break;
      }
      case "explore.tool.end": {
        const ex = streaming.value.explorations.find((e) => e.explore_id === ev.data.explore_id);
        const step = ex?.steps.find((s) => s.call_id === ev.data.call_id);
        if (step) step.ok = ev.data.ok;
        break;
      }
      case "explore.end": {
        const ex = streaming.value.explorations.find((e) => e.explore_id === ev.data.explore_id);
        if (ex) {
          ex.ok = ev.data.ok;
          ex.conclusion = ev.data.conclusion || null; // 失败时后端传 ""，归一 null
          ex.stepCount = ev.data.steps;
          ex.error = ev.data.error ?? null; // 条件键：成功时缺省
        }
        break;
      }
      case "message.end": {
        // 用权威消息替换流式内容
        refreshMessages();
        break;
      }
      case "error": {
        refreshMessages();
        break;
      }
      case "done":
        break;
    }
  }

  async function stop(): Promise<void> {
    const convId = currentConversationId.value;
    if (!convId) return;
    try {
      await api.cancelConversation(convId);
    } catch {
      /* 取消失败也断开流 */
    }
    abortController?.abort();
  }

  // ---------------- 探索轨迹历史回看（消息 run_id → 懒加载 children 端点）
  // run_id → 主 agent 流程条目（AgentFlowStep[]：模型轮/工具调用，explore_document
  // 下挂接 ExplorationState 嵌套区块）；会话内缓存（切会话即弃，权威在后端）。
  const explorationTrails = ref<Map<string, AgentFlowStep[]>>(new Map());

  /** 懒加载并缓存一次；失败抛 ApiError 由调用方（ChatMessages）alert，不静默。 */
  async function loadRunChildren(runId: string): Promise<void> {
    if (explorationTrails.value.has(runId)) return;
    const children = await api.getRunChildren(runId);
    explorationTrails.value.set(runId, runChildrenToAgentFlow(children));
  }

  // 切会话 → 清空回看缓存（重进重拉；与 ChatMessages 本地 openTrails 联动清空）
  watch(currentConversationId, () => {
    explorationTrails.value.clear();
  });

  // ---------------- 文档查看器（右栏 PDF 面板）
  // pdf.js 命令式 API（getDocument/render/destroy）收敛在 lib/pdf.ts 与
  // PdfViewerPanel/PdfPage 组件内；本 store 只存 UI 状态与数据。
  const viewerOpen = ref(false);
  const viewerLoading = ref(false);
  const viewerError = ref<string | null>(null);
  const viewerStale = ref(false);
  const viewerDocId = ref<string | null>(null);
  const viewerManifest = ref<DocumentViewer | null>(null);
  const viewerLayout = ref<LayoutPage[] | null>(null);
  const viewerVariant = ref<ViewerVariant>("merged");
  const viewerPageNum = ref(1);
  const viewerNumPages = ref(0);
  const viewerZoom = ref(0); // 渲染 scale；0 = 未初始化（面板加载后设适宽）
  const selectedBlock = ref<SelectedBlock | null>(null);
  const focusedBlockRef = ref<string | null>(null);
  // 右栏像素宽度（可拖拽分栏）：null = 未初始化（CSS 用默认 clamp(360px,38vw,640px)）
  const viewerWidth = ref<number | null>(null);

  // Composer 本地图片附件数（组件同步，用于与 contextPicks 合计校验 16 上限）
  const composerAttachmentCount = ref(0);
  const contextPicks = ref<ContextPick[]>([]);
  const textContextPicks = ref<TextContext[]>([]);

  const contextPickTotal = computed(() => contextPicks.value.length + composerAttachmentCount.value);

  // ---------------- 分子流水线数据（查看器分子层；独立降级：失败不阻断 PDF 渲染）
  // status："idle" 未拉取 | "loading" | "none" 服务未配置 | "running" 识别中（轮询）
  //        | "done" | "failed" 整体失败 | "error" 拉取失败（网络/409）
  const moleculesStatus = ref<"idle" | "loading" | "none" | "running" | "done" | "failed" | "error">("idle");
  const moleculesError = ref<string | null>(null);
  const moleculesData = ref<DocumentMolecules | null>(null);
  let moleculesSeq = 0; // 请求序号：切文档/关闭时丢弃过期响应与轮询
  let moleculesTimer: ReturnType<typeof setTimeout> | null = null;

  /** img_path → figure 反查索引（BlockPopup 弹窗打开图表块时查该图的 molecules）。 */
  const moleculesByImgPath = computed<Map<string, MolecularFigure>>(() => {
    const map = new Map<string, MolecularFigure>();
    const figures = moleculesData.value?.result?.figures;
    if (figures) for (const f of figures) map.set(f.img_path, f);
    return map;
  });

  /** 单个 chip 的 recognized 分子数（徽标用；实时派生，running 期间不过期）。 */
  function pickMoleculeCount(pick: { imgPath: string | null; blob_ref: string }): number {
    if (!pick.imgPath) return 0;
    const fig = moleculesByImgPath.value.get(pick.imgPath);
    if (!fig || fig.blob_ref !== pick.blob_ref) return 0;
    return fig.molecules.filter((m) => m.status === "recognized").length;
  }

  function setMoleculesFromPayload(docId: string, payload: DocumentMolecules): void {
    moleculesData.value = payload;
    const st = payload.molecular_status;
    moleculesStatus.value = st === "none" ? "none" : st;
    moleculesError.value = payload.molecular_error;
    // running → 5s 后轮询（与 pollDocument 同模式）；终态自然停
    if (st === "running" && docId === viewerDocId.value) scheduleMoleculesPoll(docId);
  }

  function scheduleMoleculesPoll(docId: string): void {
    stopMoleculesPoll();
    moleculesTimer = setTimeout(() => {
      void refreshMolecules(docId);
    }, 5000);
  }

  function stopMoleculesPoll(): void {
    if (moleculesTimer) {
      clearTimeout(moleculesTimer);
      moleculesTimer = null;
    }
  }

  async function loadMolecules(docId: string): Promise<void> {
    const seq = ++moleculesSeq;
    moleculesStatus.value = "loading";
    moleculesError.value = null;
    try {
      const payload = await api.getDocumentMolecules(docId);
      if (seq !== moleculesSeq || docId !== viewerDocId.value) return; // 过期响应
      setMoleculesFromPayload(docId, payload);
    } catch (e) {
      if (seq !== moleculesSeq || docId !== viewerDocId.value) return;
      moleculesStatus.value = "error";
      moleculesError.value = e instanceof Error ? e.message : "分子数据加载失败";
    }
  }

  async function refreshMolecules(docId: string): Promise<void> {
    const seq = ++moleculesSeq;
    try {
      const payload = await api.getDocumentMolecules(docId);
      if (seq !== moleculesSeq || docId !== viewerDocId.value) return;
      setMoleculesFromPayload(docId, payload);
    } catch {
      // 轮询失败保持上一态，下一轮继续（网络抖动不打断已渲染内容）
      if (seq === moleculesSeq && docId === viewerDocId.value && moleculesStatus.value === "running") {
        scheduleMoleculesPoll(docId);
      }
    }
  }

  async function openViewer(): Promise<void> {
    const docId = currentWorkspace.value?.document_id;
    if (!docId) return;
    if (viewerOpen.value && viewerDocId.value === docId) return; // 幂等
    viewerDocId.value = docId;
    viewerOpen.value = true;
    viewerLoading.value = true;
    viewerError.value = null;
    viewerStale.value = false;
    viewerManifest.value = null;
    viewerLayout.value = null;
    viewerVariant.value = "merged";
    viewerPageNum.value = 1;
    viewerNumPages.value = 0;
    viewerZoom.value = 0;
    selectedBlock.value = null;
    focusedBlockRef.value = null;
    initViewerWidth();
    // 分子数据并行拉取（Promise.allSettled：分子层失败不阻断 PDF 渲染，独立降级）
    void loadMolecules(docId);
    try {
      // 清单 + layout.json 并行拉取（blob 内容寻址 + immutable 缓存）
      const manifest = await api.getDocumentViewer(docId);
      if (viewerDocId.value !== docId) return; // 已切换文档，丢弃过期响应
      viewerManifest.value = manifest;
      const layoutUrl = manifest.layout_json?.url;
      viewerLayout.value = layoutUrl ? await fetchLayout(layoutUrl) : [];
      if (viewerDocId.value !== docId) return;
    } catch (e) {
      if (viewerDocId.value === docId) {
        viewerError.value = e instanceof Error ? e.message : "查看器加载失败";
      }
    } finally {
      if (viewerDocId.value === docId) viewerLoading.value = false;
    }
  }

  function closeViewer(): void {
    viewerOpen.value = false;
    viewerLoading.value = false;
    viewerError.value = null;
    viewerStale.value = false;
    viewerManifest.value = null;
    viewerLayout.value = null;
    viewerNumPages.value = 0;
    viewerZoom.value = 0;
    selectedBlock.value = null;
    focusedBlockRef.value = null;
    // 分子层清理：停轮询、使在途响应过期、清数据（不缓存——权威在后端，重开重拉）
    stopMoleculesPoll();
    moleculesSeq++;
    moleculesStatus.value = "idle";
    moleculesError.value = null;
    moleculesData.value = null;
    const docId = viewerDocId.value;
    viewerDocId.value = null;
    if (docId) releasePdf(docId); // layout 缓存保留（内容寻址，重开秒开）
  }

  function setViewerVariant(v: ViewerVariant): void {
    if (viewerVariant.value === v) return;
    viewerVariant.value = v;
    // 原稿视图无热区语义；切回版面恢复弹窗能力
    if (v !== "merged") selectedBlock.value = null;
  }

  function goToPage(n: number): void {
    const total = viewerNumPages.value;
    if (total <= 0) return;
    viewerPageNum.value = Math.min(Math.max(1, n), total);
  }

  function setZoom(z: number): void {
    viewerZoom.value = Math.min(3, Math.max(0.4, z));
  }

  /** 首次打开时初始化右栏宽度：localStorage 优先，否则按视口 38vw。 */
  function initViewerWidth(): void {
    if (viewerWidth.value !== null) {
      viewerWidth.value = clampViewerWidth(viewerWidth.value);
      return;
    }
    const saved = Number(localStorage.getItem(VIEWER_WIDTH_KEY));
    if (Number.isFinite(saved) && saved >= VIEWER_WIDTH_MIN) {
      viewerWidth.value = clampViewerWidth(saved);
      return;
    }
    viewerWidth.value = clampViewerWidth(Math.round(window.innerWidth * 0.38));
  }

  /** 拖拽分栏：写入并持久化（clamp 保证聊天区不被压没）。 */
  function setViewerWidth(w: number): void {
    viewerWidth.value = clampViewerWidth(w);
    localStorage.setItem(VIEWER_WIDTH_KEY, String(viewerWidth.value));
  }

  /** 双击分栏条：清除记忆，恢复 38vw 默认。 */
  function resetViewerWidth(): void {
    localStorage.removeItem(VIEWER_WIDTH_KEY);
    viewerWidth.value = clampViewerWidth(Math.round(window.innerWidth * 0.38));
  }

  function selectBlock(block: LayoutBlock, page: number): void {
    if (viewerVariant.value !== "merged") return; // 热区层仅版面视图生效
    selectedBlock.value = { block, page };
  }

  /** 用户点击来源定位到当前文档区域；不让用户输入或计算内部引用。 */
  async function revealReference(ref: string): Promise<void> {
    const location = parseBlockRef(ref);
    if (!location) throw new Error("该来源没有可定位的页面区域");
    const docId = currentWorkspace.value?.document_id;
    if (!docId) throw new Error("当前会话未绑定文档");
    if (viewerLoading.value) throw new Error("文档仍在加载，请稍后定位");
    await openViewer();
    if (currentWorkspace.value?.document_id !== docId || viewerDocId.value !== docId) return;
    if (viewerError.value) throw new Error(viewerError.value);
    if (viewerStale.value) throw new Error("文档已重新解析，请重新打开后定位");
    const page = viewerLayout.value?.find((p) => p.page_idx === location.pageIdx);
    const block = page?.para_blocks.find((b) => b.block_index === location.blockIndex);
    if (!block) throw new Error(`${formatRef(ref)} 不存在于当前文档版面`);
    viewerVariant.value = "merged";
    viewerPageNum.value = location.pageIdx + 1;
    focusedBlockRef.value = ref;
    selectedBlock.value = { block, page: location.pageIdx };
  }

  function closePopup(): void {
    selectedBlock.value = null;
    focusedBlockRef.value = null;
  }

  /** 弹窗面板把 pdf.js 加载错误转成 store 错误态（命令式 API 留在组件内）。 */
  function setViewerError(message: string | null): void {
    viewerError.value = message;
  }

  /** 复制的文本：文本块 = 原始 OCR text（含 LaTeX 原文）；图表块 = caption + footnote 拼接。 */
  function selectedBlockCopyText(): string {
    const sel = selectedBlock.value;
    if (!sel) return "";
    const b = sel.block;
    if (isFigureBlock(b)) {
      return [b.caption_text, b.footnote_text].filter(Boolean).join("\n");
    }
    return b.text ?? "";
  }

  async function copySelectedBlock(): Promise<boolean> {
    const text = selectedBlockCopyText();
    if (!text) return false;
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch {
      return false;
    }
  }

  /** 图表块 → 待发送上下文。返回 null = 成功（含去重幂等）；字符串 = 失败原因（调用方提示）。 */
  function addContextPick(block: LayoutBlock, page: number): string | null {
    if (!isFigureBlock(block)) return "只有图像/表格块可以添加到会话上下文";
    if (!viewerManifest.value || !viewerDocId.value) return "查看器尚未就绪";
    const path = figureImagePath(block);
    if (!path) return "该块没有关联图片";
    const file = viewerManifest.value.assets[path];
    if (!file) return `解析产物中没有该图片：${path}`;
    if (contextPicks.value.some((p) => p.blob_ref === file.blob_ref)) return null; // 去重
    if (contextPickTotal.value >= MAX_IMAGE_REFS) {
      return `图片上下文已达上限（${MAX_IMAGE_REFS} 个）`;
    }
    contextPicks.value.push({
      blob_ref: file.blob_ref,
      name: path.split("/").pop() ?? path,
      caption: block.caption_text ?? null,
      page,
      blockType: block.type,
      blockNumber: block.block_index,
      blockRef: `blk:${page}:${block.block_index}`,
      // 送检图反查 key：merged_img_path 优先回退 img_path（与后端 _collect_figures 的集合一致；
      // images/ 中间产物不在送检范围 → 查不到 molecules，摘自然不含分子，如实降级）
      imgPath: path,
    });
    return null;
  }

  function removeContextPick(blobRef: string): void {
    contextPicks.value = contextPicks.value.filter((p) => p.blob_ref !== blobRef);
  }

  function addTextContextPick(block: LayoutBlock, page: number, text: string, source: LayoutBlock): string | null {
    const docId = viewerDocId.value;
    const layoutRef = viewerManifest.value?.layout_json?.blob_ref;
    if (!docId || !layoutRef || currentWorkspace.value?.document_id !== docId) return "查看器文档与当前会话不一致";
    const item: TextContext = {
      document_id: docId, layout_blob_ref: layoutRef,
      page, block_number: block.block_index,
      source_page: source.page_idx, source_block_number: source.block_index, text,
    };
    if (textContextPicks.value.some((p) => textContextKey(p) === textContextKey(item))) return null;
    const error = textContextError([...textContextPicks.value, item]);
    if (error) return error;
    textContextPicks.value.push(item);
    return null;
  }

  function removeTextContextPick(key: string): void {
    textContextPicks.value = textContextPicks.value.filter((p) => textContextKey(p) !== key);
  }

  function clearContextPicks(): void {
    contextPicks.value = [];
    textContextPicks.value = [];
  }

  function markStale(): void {
    if (viewerOpen.value) viewerStale.value = true;
  }

  // ---------------- 分子重跑（DocumentCard 入口；查看器关闭时也可用）
  const molecularRerunning = ref(false);

  /** 手动重跑分子流水线：202 后轮询 GET /documents（to_dict 含 molecular_status）至终态。
   * 失败抛 ApiError（调用方 alert 透传：ALREADY_RUNNING / NOT_PARSED / 服务未配置）。 */
  async function rerunMolecules(docId: string): Promise<void> {
    if (molecularRerunning.value) return;
    molecularRerunning.value = true;
    try {
      await api.rerunMolecules(docId);
      // 查看器开着 → 分子层立即进轮询（局部树 + 进度）
      if (viewerOpen.value && viewerDocId.value === docId) {
        moleculesStatus.value = "running";
        scheduleMoleculesPoll(docId);
      }
      // 文档级轮询：molecular_status 至 done/failed 后刷新侧边栏快照（DocumentCard 徽标）
      for (let i = 0; i < 120; i++) {
        await new Promise((r) => setTimeout(r, 5000));
        try {
          const doc = await api.getDocument(docId);
          if (doc.molecular_status === "done" || doc.molecular_status === "failed") {
            await loadSidebar();
            return;
          }
        } catch {
          return; // 网络错误：放弃轮询（侧边栏下次自然刷新）
        }
      }
    } finally {
      molecularRerunning.value = false;
    }
  }

  // 联动：切换到不同任务（或普通会话）→ 收起查看器并清空上下文 chips（不串到别的会话）
  watch(
    currentWorkspace,
    (nw, old) => {
      if (nw?.id !== old?.id) {
        closeViewer();
        contextPicks.value = [];
        textContextPicks.value = [];
      }
    },
  );


  // ---------------- 升级：上传 PDF → 绑定任务
  const upgrading = ref(false);

  async function uploadAndUpgrade(file: File): Promise<void> {
    const convId = currentConversationId.value;
    if (!convId) return;
    upgrading.value = true;
    try {
      const doc = await api.uploadDocument(file);
      const ws = await api.createWorkspace(doc.id, convId);
      moveConversationToWorkspace(convId, ws.id);
      // 任务树里补上新任务
      if (!workspaces.value.some((w) => w.id === ws.id)) {
        const detail = await api.getWorkspace(ws.id);
        workspaces.value.unshift(detail);
        workspaceConversations.value.set(ws.id, detail.conversations ?? []);
      }
      expandedWorkspaces.value.add(ws.id);
      // 触发解析（不等待）；已在解析中（409）也继续轮询
      api
        .parseDocument(doc.id)
        .catch(() => undefined) // ALREADY_PARSING 等同样进入轮询
        .then(() => pollDocument(doc.id));
    } finally {
      upgrading.value = false;
    }
  }

  async function pollDocument(docId: string): Promise<void> {
    for (let i = 0; i < 120; i++) {
      await new Promise((r) => setTimeout(r, 5000));
      try {
        const doc: Document = await api.getDocument(docId);
        // 查看器打开的文档被重新解析 → 标记过期（内容可能已变化，重开取新清单）
        if (doc.status === "parsing" && docId === viewerDocId.value) markStale();
        if (doc.status === "parsed" || doc.status === "failed") {
          await loadSidebar();
          return;
        }
      } catch {
        return;
      }
    }
  }

  return {
    workspaces,
    plainConversations,
    workspaceConversations,
    expandedWorkspaces,
    sidebarLoading,
    sidebarError,
    streaming,
    busy,
    upgrading,
    messages,
    messagesLoading,
    currentConversationId,
    currentConversation,
    currentWorkspace,
    loadSidebar,
    addPlainConversation,
    removeConversation,
    updateConversationTitle,
    toggleWorkspace,
    openConversation,
    refreshMessages,
    send,
    stop,
    // 探索轨迹历史回看
    explorationTrails,
    loadRunChildren,
    uploadAndUpgrade,
    // 文档查看器
    viewerOpen,
    viewerLoading,
    viewerError,
    viewerStale,
    viewerDocId,
    viewerManifest,
    viewerLayout,
    viewerVariant,
    viewerPageNum,
    viewerNumPages,
    viewerZoom,
    viewerWidth,
    selectedBlock,
    focusedBlockRef,
    revealReference,
    contextPicks,
    textContextPicks,
    addTextContextPick,
    removeTextContextPick,
    contextPickTotal,
    composerAttachmentCount,
    openViewer,
    closeViewer,
    setViewerVariant,
    goToPage,
    setZoom,
    setViewerWidth,
    resetViewerWidth,
    selectBlock,
    closePopup,
    setViewerError,
    copySelectedBlock,
    addContextPick,
    removeContextPick,
    clearContextPicks,
    markStale,
    // 分子流水线（查看器分子层 + 摘要注入 + 重跑入口）
    moleculesStatus,
    moleculesError,
    moleculesData,
    moleculesByImgPath,
    pickMoleculeCount,
    rerunMolecules,
    molecularRerunning,
  };
});
