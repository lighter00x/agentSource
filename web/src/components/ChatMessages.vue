<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, watch } from "vue";

import ChatFigure from "@/components/ChatFigure.vue";
import { chatFigureFor } from "@/lib/molSummary";
import { getDocumentMolecules } from "@/api/client";
import { blobUrl } from "@/api/client";
import ReferenceLink from "@/components/ReferenceLink.vue";
import ExplorationBlock from "@/components/ExplorationBlock.vue";
import MarkdownContent from "@/components/MarkdownContent.vue";
import { parseToolArgs, toolLabel, resultImageRefs, type AgentFlowStep, type ExplorationState } from "@/lib/exploration";
import { formatRef, humanizeRefs } from "@/lib/layout";
import { useAppStore } from "@/stores/app";
import type { Message, MolecularFigure } from "@/types";

const store = useAppStore();
// 聊天图像独立于右侧查看器读取权威结果，关闭查看器/刷新不丢框。
const chatFigures = ref<MolecularFigure[]>([]);
const imageNotice = ref<string | null>(null);
let imageSequence = 0;
let imageTimer: ReturnType<typeof setTimeout> | null = null;
function stopImageTimer(): void { if (imageTimer) clearTimeout(imageTimer); imageTimer = null; }
async function loadChatFigures(documentId: string, sequence: number): Promise<void> {
  try {
    const payload = await getDocumentMolecules(documentId);
    if (sequence !== imageSequence) return;
    chatFigures.value = payload.result?.figures ?? [];
    imageNotice.value = payload.molecular_status === "failed" ? (payload.molecular_error ?? "分子识别失败") : payload.molecular_status === "running" ? "分子识别中…" : null;
    if (payload.molecular_status === "running") imageTimer = setTimeout(() => void loadChatFigures(documentId, sequence), 5000);
  } catch (e) {
    if (sequence === imageSequence) imageNotice.value = `分子框加载失败：${e instanceof Error ? e.message : String(e)}`;
  }
}
watch(() => [store.currentWorkspace?.document_id, store.molecularRerunning] as const, ([docId, rerunning]) => {
  const sequence = ++imageSequence;
  stopImageTimer(); chatFigures.value = []; imageNotice.value = null;
  if (docId && !rerunning) void loadChatFigures(docId, sequence);
}, { immediate: true });
onBeforeUnmount(() => { imageSequence++; stopImageTimer(); });
const scroller = ref<HTMLElement | null>(null);

function scrollToBottom() {
  nextTick(() => {
    if (scroller.value) scroller.value.scrollTop = scroller.value.scrollHeight;
  });
}

watch(
  // 探索开始（explorations 数组增长）时也滚动；区块内文本滚动由组件自理
  () => [store.messages.length, store.streaming.text, store.streaming.explorations.length],
  scrollToBottom,
  { immediate: true },
);

// ---------------- 流式：主 agent 时间线（工具徽标；explore_document 下嵌套探索区块）

/** 挂接在某次主级 explore_document 调用下的探索区块（hostCallId 在 explore.start 时关联）。 */
function hostedExplorations(callId: string): ExplorationState[] {
  return store.streaming.explorations.filter((e) => e.hostCallId === callId);
}

/** 未关联到宿主的探索（防御：宿主徽标缺失时尾部平铺，不丢内容）。 */
const orphanExplorations = computed(() =>
  store.streaming.explorations.filter(
    (e) => e.hostCallId === null || !store.streaming.toolCalls.some((t) => t.call_id === e.hostCallId),
  ),
);

// ---------------- 历史回看（探索轨迹）：按 run_id 懒加载 + 展开状态本地维护
const openTrails = ref<Set<string>>(new Set());
const trailsLoading = ref<Set<string>>(new Set());

function trailOpen(msg: Message): boolean {
  return msg.run_id !== null && openTrails.value.has(msg.run_id);
}

function trailLoading(msg: Message): boolean {
  return msg.run_id !== null && trailsLoading.value.has(msg.run_id);
}

function trailFlow(msg: Message): AgentFlowStep[] {
  return msg.run_id !== null ? store.explorationTrails.get(msg.run_id) ?? [] : [];
}

/** 主流程工具条目的参数（键值行渲染，与子 agent 轮次卡同一模式）。 */
function flowArgs(s: AgentFlowStep) {
  const parsed = parseToolArgs(s.args);
  parsed.blobRefs = [...new Set([...parsed.blobRefs, ...resultImageRefs(s.result)])];
  return parsed;
}

/** submit 答案摘录（完整内容即消息正文与引用）。 */
function excerpt(text: string, n: number): string {
  return text.length > n ? `${text.slice(0, n)}…` : text;
}

async function toggleTrail(msg: Message): Promise<void> {
  const runId = msg.run_id;
  if (!runId || trailsLoading.value.has(runId)) return;
  if (openTrails.value.has(runId)) {
    openTrails.value.delete(runId);
    return;
  }
  if (!store.explorationTrails.has(runId)) {
    trailsLoading.value.add(runId);
    try {
      await store.loadRunChildren(runId);
    } catch (e) {
      alert(e instanceof Error ? e.message : "探索轨迹加载失败"); // 显式失败，不静默
      return;
    } finally {
      trailsLoading.value.delete(runId);
    }
  }
  openTrails.value.add(runId);
}

// 切会话清展开状态（store.explorationTrails 缓存由 store 联动清空）
watch(
  () => store.currentConversationId,
  () => {
    openTrails.value.clear();
  },
);
</script>

<template>
  <div ref="scroller" class="chat-messages">
    <div v-if="!store.currentConversationId" class="empty">
      <div class="empty-mark">D</div>
      <strong>从一个好问题开始</strong>
      <p>选择已有会话，或新建对话来探索论文、整理研究思路。</p>
    </div>
    <template v-else-if="store.messagesLoading">
      <div class="empty">加载消息中…</div>
    </template>
    <template v-else>
      <div class="message-list">
        <div v-for="msg in store.messages" :key="msg.id" class="msg" :class="[msg.role, { error: msg.status === 'error', cancelled: msg.status === 'cancelled' }]">
          <div v-if="msg.role === 'assistant'" class="msg-meta">Drugpaper</div>
          <div :class="{ 'msg-body': msg.role === 'assistant' }">
            <div v-if="msg.image_blob_refs.length" class="images">
              <ChatFigure v-for="ref in msg.image_blob_refs" :key="ref" :blob-ref="ref" :figure="chatFigureFor(chatFigures, ref)" :notice="imageNotice" />
            </div>
            <details v-for="(context, i) in msg.text_contexts ?? []" :key="i" class="chat-text-context">
              <summary>文档文本 · 第 {{ context.page + 1 }} 页 · 区域 {{ context.block_number }}</summary>
              <p v-if="context.source_page !== context.page || context.source_block_number !== context.block_number">
                完整段落起始于第 {{ context.source_page + 1 }} 页 · 区域 {{ context.source_block_number }}
              </p>
              <pre style="white-space: pre-wrap; overflow-wrap: anywhere; max-height: 320px; overflow: auto">{{ context.text }}</pre>
            </details>
            <template v-if="msg.role === 'user'">{{ msg.content }}</template>
            <template v-else>
              <div v-if="msg.status === 'error'"><MarkdownContent :content="msg.content" /><div class="error-detail">⚠ {{ msg.error }}</div></div>
              <div v-else-if="msg.status === 'cancelled'">已取消：{{ msg.error }}</div>
              <MarkdownContent v-else :content="msg.content" />
              <div v-if="msg.citations.length" class="citations">
                <span class="citation-label">引用</span><ReferenceLink v-for="(c, ci) in msg.citations" :key="`${c.ref}-${ci}`" :reference="c.ref" style="margin-right: 8px" />
              </div>
              <!-- 历史回看：过程轨迹入口（懒加载 children 端点，权威在后端） -->
              <template v-if="msg.run_id">
                <button type="button" class="explore-trail-btn" :disabled="trailLoading(msg)" @click="toggleTrail(msg)">
                  {{ trailLoading(msg) ? "加载中…" : trailOpen(msg) ? "收起过程轨迹" : "🔍 过程轨迹" }}
                </button>
                <!-- 主 agent 流程：每一步参数与结果 → explore_document 下嵌套子 agent 全过程 → 提交答案与校验 -->
                <template v-if="trailOpen(msg)">
                  <template v-for="s in trailFlow(msg)" :key="s.id">
                    <!-- 提交最终答案（submit_answer）：内容即消息正文与引用 -->
                    <div v-if="s.kind === 'model' && s.isSubmit" class="trail-submit">
                      <div class="trail-submit-title">提交最终答案</div>
                      <div v-if="msg.content" class="trail-submit-text">{{ humanizeRefs(excerpt(msg.content, 400)) }}</div>
                      <div v-if="msg.citations.length" class="trail-submit-citations">
                        引用：{{ msg.citations.map((c) => formatRef(c.ref)).join("、") }}
                      </div>
                    </div>
                    <!-- 模型轮 -->
                    <div v-else-if="s.kind === 'model'" class="trail-model">
                      模型轮<template v-if="s.toolCalls.length"> → 发起 {{ s.toolCalls.map(toolLabel).join("、") }}</template>
                      <!-- LLM 判断（模型轮响应文本）：每轮三要素之一 -->
                      <div v-if="s.text" class="trail-think">
                        <span class="trail-think-label">LLM 判断</span>
                        <span class="trail-think-text">{{ humanizeRefs(s.text) }}</span>
                      </div>
                    </div>
                    <!-- 提交校验 -->
                    <div v-else-if="s.kind === 'validation'" class="trail-validation" :class="{ ok: s.ok === true, fail: s.ok === false }">
                      {{ s.ok === true ? "✓ 答案校验通过" : "✗ 答案校验未通过" }}
                    </div>
                    <!-- 工具调用：徽标 + 参数 + 结果 -->
                    <template v-else>
                      <div class="tool-badge" :class="{ ok: s.ok === true, fail: s.ok === false }">
                        <span class="dot"></span><span>{{ toolLabel(s.name) }}</span>
                        <span v-if="s.ok === null">…</span>
                        <span v-else>{{ s.ok ? "完成" : "失败" }}</span>
                      </div>
                      <div v-if="flowArgs(s).lines.length" class="explore-args trail-args">
                        <div v-for="a in flowArgs(s).lines" :key="a.key" class="explore-arg-line">
                          <span class="explore-arg-key">{{ a.key }}</span>: <ReferenceLink v-if="a.reference" :reference="a.reference" /><template v-else>{{ a.value }}</template>
                        </div>
                      </div>
                      <div v-else-if="flowArgs(s).raw" class="explore-args trail-args">{{ flowArgs(s).raw }}</div>
                      <div v-if="flowArgs(s).blobRefs.length" class="explore-thumbs">
                        <a v-for="r in flowArgs(s).blobRefs" :key="r" :href="blobUrl(r)" target="_blank" rel="noopener"><img :src="blobUrl(r)" title="点击放大 Agent 查看过的图像" alt="工具参数引用的图像" /></a>
                      </div>
                      <div v-if="!s.exploration && !s.exploreCached && s.result" class="explore-result trail-tool-result">{{ s.result }}</div>
                      <div v-if="s.error" class="explore-error">{{ humanizeRefs(s.error) }}</div>
                      <!-- explore_document：嵌套子 agent 探索全过程 -->
                      <ExplorationBlock v-if="s.exploration" :exploration="s.exploration" class="explore-nested" />
                      <div v-else-if="s.exploreCached" class="trail-cached">（缓存命中：复用相同查询的探索结果）</div>
                    </template>
                  </template>
                  <div v-if="trailFlow(msg).length === 0" class="explore-trail-empty">无过程记录或已清理（7 天）</div>
                </template>
              </template>
            </template>
          </div>
        </div>
        <div v-if="store.streaming.active" class="msg assistant">
          <div class="msg-meta">Drugpaper · 正在回复</div>
          <div class="msg-body">
            <!-- 主 agent 时间线：工具徽标；explore_document 徽标下嵌套探索区块 -->
            <template v-for="tc in store.streaming.toolCalls" :key="tc.call_id">
              <div class="tool-badge" :class="{ ok: tc.ok === true, fail: tc.ok === false }">
                <span class="dot"></span><span>{{ toolLabel(tc.name) }}</span>
                <span v-if="tc.ok === null" class="args">{{ humanizeRefs(tc.args_summary) }}</span>
                <span v-else>{{ tc.ok ? "完成" : "失败" }}</span>
              </div>
              <ExplorationBlock
                v-for="ex in hostedExplorations(tc.call_id)"
                :key="ex.explore_id"
                :exploration="ex"
                class="explore-nested"
              />
            </template>
            <!-- 防御：未关联宿主的探索区块（尾部平铺，不丢内容） -->
            <ExplorationBlock v-for="ex in orphanExplorations" :key="ex.explore_id" :exploration="ex" />
            <MarkdownContent v-if="store.streaming.text" :content="store.streaming.text" />
            <div v-else class="thinking"><span class="thinking-dots"><i></i><i></i><i></i></span>正在整理思路…</div>
          </div>
        </div>
      </div>
    </template>
  </div>
</template>
